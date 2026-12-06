"""Opt-in: python -m scripts.voice_dock_smoke [--output evidence.json] [--artifacts DIR].

Requires optional Playwright + local Chrome. Starts a loopback-only app on a temporary data
directory with a dummy TURN setting, so "join voice" works with Chrome's fake microphone; no
TURN server is contacted (one member, no peer). In desktop 1440x900 and phone 390x844, each in
day and night, it joins voice on the chat tab and checks that the room voice section shows only
on the chat tab: hidden on the members and library tabs with no empty space left under the tab
panel, back on chat with the same joined state (leave button, status text, own wave row, and
"in voice" in the member list). With --artifacts it saves the side panel on the chat and the
library tab of each look (8 images).
"""
import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from cinema.server import create_app
from scripts.external_danmaku_smoke import APPEARANCES, VIEWPORTS

TURN = {'WATCH_TURN_SECRET': 'voice-dock-smoke-turn', 'WATCH_TURN_URLS': 'turn:127.0.0.1:9'}
# The joined state, which switching tabs must keep.
STATE = """() => ({
  join_hidden: document.getElementById('voiceJoin').hidden,
  leave_hidden: document.getElementById('voiceLeave').hidden,
  mute: document.getElementById('voiceMute').textContent,
  status: document.getElementById('voiceStatus').textContent,
  rows: document.querySelectorAll('#voicePeople .voice-person').length,
  member: document.querySelector('#membersList .member-voice')?.textContent
})"""
# Voice section visibility and how the panel ends below the open tab panel.
LAYOUT = """() => {
  const dock = document.querySelector('.voice-dock'), panel = document.querySelector('.social-panel');
  const open = [...panel.querySelectorAll('[role=tabpanel]')].find(p => !p.hidden);
  const box = e => e.getBoundingClientRect(), style = getComputedStyle(panel);
  const edge = parseFloat(style.paddingBottom) + parseFloat(style.borderBottomWidth);
  return {open: open.id, dock: dock.checkVisibility(), dock_height: box(dock).height,
          gap: Math.round(box(panel).bottom - edge - box(open).bottom), tabs_top: Math.round(box(document.querySelector('.side-tabs')).top + scrollY)};
}"""


async def check(page, look, artifacts):
    await expect(page.locator('#voiceJoin')).to_be_visible()
    await page.locator('#voiceJoin').click()
    await expect(page.locator('#voiceLeave')).to_be_visible()
    await expect(page.locator('#voicePeople .voice-person')).to_have_count(1)
    await expect(page.locator('#membersList .member-voice')).to_have_text('语音中')
    joined = await page.evaluate(STATE)
    result = {'joined': joined}
    for name in ('成员', '片库', '聊天'):
        await page.get_by_role('tab', name=name, exact=True).click()
        layout = await page.evaluate(LAYOUT)
        result[name] = layout
        state = await page.evaluate(STATE)
        assert state == joined, (look, name, state, joined)
        if name == '聊天':
            assert layout['dock'] and layout['dock_height'] > 100, (look, layout)
        else:
            assert not layout['dock'], (look, name, layout)
            # The panel ends with the tab panel: no space kept for the hidden voice section.
            assert layout['gap'] <= 1, (look, name, layout)
        assert layout['tabs_top'] == result['成员']['tabs_top'], (look, name, layout)
        if artifacts and name in ('片库', '聊天'):
            panel = page.locator('.social-panel')
            await panel.scroll_into_view_if_needed()
            await page.wait_for_function("document.querySelector('.side-tabs').getAnimations({subtree: true})"
                                         ".every(a => a.playState !== 'running')")  # the sliding pill
            await panel.screenshot(path=str(artifacts / f'{look}-{"library" if name == "片库" else "chat"}.png'))
    return result


async def run(args):
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cinema-voice-') as directory, mock.patch.dict(os.environ, TURN):
        app = create_app(Path(directory) / 'data', 'voice-dock-smoke-secret', secure=False)
        errors, evidence = [], {}
        async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='chrome', args=[
                '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'])
            try:
                for viewport, options in VIEWPORTS.items():
                    for appearance in APPEARANCES:
                        look = f'{viewport}-{appearance}'
                        context = await browser.new_context(locale='zh-CN', permissions=['microphone'], **options)
                        await context.add_init_script(
                            f"localStorage.setItem('together-cinema.appearance', '{appearance}')")
                        page = await context.new_page()
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        await page.goto(str(server.make_url(f'/?room=VOICE{len(evidence)}')))
                        await expect(page.locator('#connection')).to_contain_text('在线')
                        await page.locator('#roomLabel').click()  # Real audio activation.
                        evidence[look] = await check(page, look, args.artifacts)
                        await context.close()
                assert not errors, errors
                result = {'chrome': browser.version, 'looks': evidence, 'browser_errors': errors,
                          'not_verified': ['a real TURN server or a second voice peer',
                                           'Safari / real phones']}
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
