"""Opt-in: python -m scripts.external_danmaku_smoke [--output evidence.json] [--artifacts DIR].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only app with
a temporary generated film and the local fake danmu_api of tests/fake_danmu_api.py; never
reads a deployment, a personal library or a real danmaku source. Checks in Chrome that
external danmaku is drawn over member danmaku with its colour and top / bottom position,
that the "external danmaku" switch hides only external danmaku, the Chinese and English
copy, and that nothing appears (and danmu_api sees no request) when it is not configured.
"""
import argparse
import asyncio
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from cinema.danmaku import DanmakuStore
from cinema.server import create_app
from tests.fake_danmu_api import FakeDanmuApi, comment, match

FILM = 'a1b2c3d4-三体 第1集.mp4'
QQ = 'https://v.qq.com/x/cover/mzc002007knmh3g/i0045u918s5.html'
ROOM = 'EXT40'
# Each kind repeats every half second, so some of each is always on screen while playing.
EXTERNAL = {'scroll': (1, 16711680, '外部滚动红', 'rgb(255, 0, 0)'),
            'top': (5, 65280, '外部顶部绿', 'rgb(0, 255, 0)'),
            'bottom': (4, 3381759, '外部底部蓝', 'rgb(51, 153, 255)')}
UI = {'zh-CN': {'online': '在线', 'library': '片库', 'play': '播放', 'toggle': '外部弹幕', 'label': '显示外部弹幕'},
      'en-US': {'online': 'online', 'library': 'Library', 'play': 'Play', 'toggle': 'External',
                'label': 'Show external timed comments'}}
VISIBLE = """([layer, prefix]) => [...document.querySelectorAll('#danmakuLayer div:not(:has(div))')]
  .filter(node => node.textContent.startsWith(prefix)).map(node => {
    const box = node.getBoundingClientRect(), stage = document.querySelector('#danmakuLayer').getBoundingClientRect();
    return {text: node.textContent, color: getComputedStyle(node).color,
            top: (box.top - stage.top) / stage.height, bottom: (box.bottom - stage.top) / stage.height};
  })"""


def fake_comments():
    rows = []
    for step in range(120):
        time = .3 + step * .5
        for kind, (mode, colour, text, _) in EXTERNAL.items():
            rows.append(comment(time, mode, colour, f'{text}{step}'))
        rows.append(comment(time, 7, 16777215, f'["0.05","0.1","1-1","4.07","定位弹幕{step}"]'))
    return rows


async def open_room(browser, server, errors, locale='zh-CN'):
    context = await browser.new_context(locale=locale)
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=' + ROOM)))
    await expect(page.locator('#connection')).to_contain_text(UI[locale]['online'])
    await page.locator('#roomLabel').click()  # Real audio activation.
    await page.get_by_role('tab', name=UI[locale]['library'], exact=True).click()
    return page


async def play(page, locale):
    await page.locator('#library').get_by_role('button', name=re.compile('三体')).click()
    await expect(page.locator('#title')).to_contain_text('三体')
    await page.locator('#videoStage').hover()
    await page.get_by_label(UI[locale]['play'], exact=True).click()
    await page.wait_for_function("!document.querySelector('#video').paused && document.querySelector('#video').currentTime>2")


async def drawn(page, prefix):
    return await page.evaluate(VISIBLE, [None, prefix])


async def wait_drawn(page, prefix, present=True):
    await page.wait_for_function(
        "([prefix, present]) => [...document.querySelectorAll('#danmakuLayer div:not(:has(div))')].some(n => n.textContent.startsWith(prefix)) === present",
        arg=[prefix, present])


async def matched(data):
    for _ in range(100):
        with closing(sqlite3.connect(data / 'danmaku.sqlite3')) as db:
            if db.execute("SELECT status FROM external_matches WHERE file=?", (FILM,)).fetchone() == ('matched',):
                return
        await asyncio.sleep(.1)
    raise AssertionError('the film was not matched')


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-external-danmaku-') as directory:
        root = Path(directory)
        danmu = FakeDanmuApi()
        danmu.matches = {'三体 S01E01': match('三体', QQ)}
        danmu.comments = {QQ: fake_comments()}
        evidence, errors = {}, []
        async with TestServer(danmu.app, host='127.0.0.1') as danmu_server, async_playwright() as playwright:
            apps = {}
            for name, url in (('enabled', danmu.base_url(danmu_server)), ('disabled', '')):
                data = root / name
                with mock.patch.dict(os.environ, {'WATCH_DANMU_API_URL': url}):
                    apps[name] = create_app(data, 'external-danmaku-smoke-secret', secure=False)
                subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=10',
                                '-t', '60', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                                str(data / 'media' / FILM)], check=True, capture_output=True)
                members = DanmakuStore(data)
                for step in range(60):
                    members.add(FILM, f'成员弹幕{step}', .2 + step, ROOM)
            browser = await playwright.chromium.launch(channel='chrome')
            try:
                async with TestServer(apps['enabled'], host='127.0.0.1') as server:
                    page = await open_room(browser, server, errors)
                    toggle = page.locator('#externalDanmakuToggle')
                    await expect(toggle).to_be_visible()
                    await expect(toggle).to_have_text(UI['zh-CN']['toggle'])
                    await expect(page.get_by_label(UI['zh-CN']['label'], exact=True)).to_be_checked()
                    await matched(root / 'enabled')
                    await play(page, 'zh-CN')
                    for prefix in ('成员弹幕', '外部滚动红', '外部顶部绿', '外部底部蓝'):
                        await wait_drawn(page, prefix)
                    samples = {kind: (await drawn(page, text))[0] for kind, (_, _, text, _) in EXTERNAL.items()}
                    for kind, (_, _, _, colour) in EXTERNAL.items():
                        assert samples[kind]['color'] == colour, samples
                    member = (await drawn(page, '成员弹幕'))[0]
                    assert member['color'] == 'rgb(255, 255, 255)', member
                    assert samples['top']['top'] < .25, samples
                    assert samples['bottom']['bottom'] > .75, samples
                    assert not await drawn(page, '["'), 'mode 7 danmaku was drawn'
                    evidence['overlay'] = {'member': member, **samples}
                    if args.artifacts:
                        args.artifacts.mkdir(parents=True, exist_ok=True)
                        await page.locator('#videoStage').screenshot(path=args.artifacts / 'external-danmaku.png')

                    await page.get_by_label(UI['zh-CN']['label'], exact=True).uncheck()
                    await wait_drawn(page, '外部', present=False)
                    await page.wait_for_timeout(1500)
                    assert not await drawn(page, '外部'), 'external danmaku still drawn when switched off'
                    await wait_drawn(page, '成员弹幕')
                    evidence['switched_off'] = {'external': 0, 'member': len(await drawn(page, '成员弹幕'))}
                    assert await page.evaluate("localStorage.getItem('watchExternalDanmakuVisible')") == '0'
                    await page.get_by_label(UI['zh-CN']['label'], exact=True).check()
                    await wait_drawn(page, '外部顶部绿')
                    await page.context.close()

                    page = await open_room(browser, server, errors, 'en-US')
                    toggle = page.locator('#externalDanmakuToggle')
                    await expect(toggle).to_have_text(UI['en-US']['toggle'])
                    await expect(page.get_by_label(UI['en-US']['label'], exact=True)).to_be_visible()
                    evidence['copy'] = {'zh-CN': UI['zh-CN']['toggle'], 'en': await toggle.inner_text()}
                    await page.context.close()

                requests = len(danmu.requests)
                async with TestServer(apps['disabled'], host='127.0.0.1') as server:
                    page = await open_room(browser, server, errors)
                    await expect(page.locator('#library').get_by_role('button', name=re.compile('三体'))).to_be_visible()
                    await play(page, 'zh-CN')
                    await wait_drawn(page, '成员弹幕')
                    await expect(page.locator('#externalDanmakuToggle')).to_be_hidden()
                    assert not await drawn(page, '外部')
                    await page.context.close()
                assert len(danmu.requests) == requests, danmu.requests[requests:]
                evidence['disabled'] = {'toggle_hidden': True, 'danmu_api_requests': 0}
                assert not errors, errors
                result = {'chrome': browser.version, 'evidence': evidence, 'browser_errors': errors,
                          'not_verified': ['a real danmu_api container or platform', 'Safari / mobile browsers',
                                           'films with tens of thousands of comments in the browser']}
                print(json.dumps(result, ensure_ascii=False, indent=2))
                if args.output:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
            finally:
                await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--artifacts', type=Path)
    asyncio.run(run(parser.parse_args()))
