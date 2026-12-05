"""Opt-in: python -m scripts.universal_tool_smoke [--artifacts DIR].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only app
with temporary generated films written straight into its media directory, plus one
seeded finished 1080p job as speed history; never reads a deployment or personal
library. No converter runs, so a submitted job stays queued in the processing panel.
Desktop Chrome cannot decode MPEG-4 Part 2: with an AAC track it plays sound over a
black picture, which raises the playback notice. The online source is a generated
clip behind https://media.example, mapped to a local fixture as in guide_smoke.
"""
import argparse
import asyncio
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from yarl import URL

from cinema.conversion import write_job
from cinema.external_media import ExternalMedia, public_url
from cinema.server import create_app

SOURCE = ['-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '30']
SAMPLES = {
    'playable-h264.mp4': ['-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac'],
    'legacy-mpeg4.mp4': ['-c:v', 'mpeg4', '-c:a', 'aac'],
    'other-mpeg4.mp4': ['-c:v', 'mpeg4', '-c:a', 'aac'],
}
NOW = time.time()
# 10 s of film in 100 s: 1080p history speed 0.1x, so a 30 s film takes about 5 minutes; 720p has none.
HISTORY = {'id': 'history', 'name': 'old.webm', 'kind': 'universal', 'quality': '1080p', 'status': 'done',
           'progress': 100, 'mode': 'transcode', 'media_duration': 10, 'created_at': NOW - 900,
           'started_at': NOW - 800, 'finished_at': NOW - 700, 'speed': 0.1, 'output': None, 'error': None}
FIRST_RUN = 'MPEG-4 · 180p · AAC → H.264 · AAC，最高 720p。首次转换，开始后显示预计时间'
ESTIMATED = 'MPEG-4 · 180p · AAC → H.264 · AAC，最高 1080p。约 5 分钟'


async def play(page):
    await page.locator('#videoStage').hover()
    await page.get_by_label('播放', exact=True).click()


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-universal-') as directory:
        root = Path(directory)
        for name, codec in SAMPLES.items():
            subprocess.run(['ffmpeg', '-v', 'error', *SOURCE, *codec, str(root / name)], check=True, capture_output=True)

        async def origin_page(request):
            return web.Response(text='<video src="/online.mp4"></video>', content_type='text/html')

        async def origin_media(request):
            return web.FileResponse(root / 'legacy-mpeg4.mp4', headers={'Access-Control-Allow-Origin': '*'})

        origin_app = web.Application()
        origin_app.router.add_get('/clips', origin_page)
        origin_app.router.add_get('/online.mp4', origin_media)
        async with TestServer(origin_app, host='127.0.0.1') as origin:
            class FixtureTransport(ExternalMedia):
                async def request(self, url, method='GET', headers=None):
                    public_url(url)
                    assert urlsplit(url).hostname == 'media.example'
                    response = await self.session.request(method, origin.make_url(urlsplit(url).path),
                                                          headers=headers, allow_redirects=False)
                    response._url = URL(url)
                    return response

            with patch('cinema.server.ExternalMedia', return_value=FixtureTransport('http://127.0.0.1:9', 'universal-secret')):
                app = create_app(root / 'data', 'universal-synthetic-secret', secure=False)
            for name in SAMPLES:
                (root / 'data/media' / name).write_bytes((root / name).read_bytes())
            (root / 'data/media/broken.mp4').write_bytes(b'not a video' * 100)
            write_job(root / 'data', HISTORY)
            async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel='chrome')
                errors, evidence = [], {}
                try:
                    context = await browser.new_context(locale='zh-CN')

                    async def route_origin(route, request):
                        response = await route.fetch(url=str(origin.make_url(urlsplit(route.request.url).path)))
                        await route.fulfill(response=response)

                    await context.route('https://media.example/**', route_origin)
                    page = await context.new_page()
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    await page.goto(str(server.make_url('/?room=UNI27')))
                    await expect(page.locator('#connection')).to_contain_text('在线')
                    await page.locator('#roomLabel').click()  # Real audio activation.
                    library_tab = page.get_by_role('tab', name='片库', exact=True)
                    await library_tab.click()

                    # Format label and this-device mark on the film that needs converting.
                    legacy = page.locator('#library .movie[data-file="legacy-mpeg4.mp4"]')
                    await expect(legacy.locator('small').first).to_have_text(re.compile(r'MPEG-4 · 180p · AAC$'))
                    await expect(legacy.locator('small.playback-risk')).to_have_text('本设备可能无法播放')

                    # Collapsed by default; lists only films that are not universal versions.
                    tool = page.locator('details#universalTool')
                    await expect(tool).not_to_have_attribute('open', '')
                    await tool.locator('summary').click()
                    film, quality, info = page.locator('#universalFilm'), page.locator('#universalQuality'), page.locator('#universalInfo')
                    options = await film.locator('option').evaluate_all('options => options.map(o => o.value)')
                    assert options == ['legacy-mpeg4.mp4', 'other-mpeg4.mp4'], options
                    assert await quality.input_value() == '720p'
                    await film.select_option('legacy-mpeg4.mp4')
                    await expect(info).to_have_text(FIRST_RUN)
                    await quality.select_option('1080p')
                    await expect(info).to_have_text(ESTIMATED)
                    start = page.get_by_role('button', name='开始转换', exact=True)
                    height = await start.evaluate('button => button.getBoundingClientRect().height')
                    assert height >= 44, height
                    # Same look as the existing tools: dark primary button, rounded 44px selects, same summary row.
                    looks = await page.evaluate("""() => {
                      const css = (selector, ...names) => names.map(name => getComputedStyle(document.querySelector(selector))[name]);
                      return {
                        button: [css('#universalStart', 'backgroundColor', 'color', 'borderRadius', 'minHeight'),
                                 css('#upload', 'backgroundColor', 'color', 'borderRadius', 'minHeight')],
                        select: [css('#universalFilm', 'backgroundColor', 'borderRadius', 'minHeight'),
                                 css('#networkMode', 'backgroundColor', 'borderRadius', 'minHeight')],
                        summary: [css('#universalTool > summary', 'minHeight', 'borderRadius', 'font'),
                                  css('details.library-upload > summary', 'minHeight', 'borderRadius', 'font')],
                        glyph: [css('#universalTool .tool-glyph', 'width', 'borderRadius'),
                                css('details.library-upload .tool-glyph', 'width', 'borderRadius')]};
                    }""")
                    for name, (ours, existing) in looks.items():
                        assert ours == existing, (name, ours, existing)
                    evidence['tool'] = {'options': options, 'first_run': FIRST_RUN, 'estimated': ESTIMATED,
                                        'button_height': height, 'matches_existing_styles': looks}
                    if args.artifacts:
                        args.artifacts.mkdir(parents=True, exist_ok=True)
                        await page.locator('.library-tools').screenshot(path=args.artifacts / 'universal-tool.png')

                    # The notice on an undecodable local original jumps here with the film preselected.
                    await film.select_option('other-mpeg4.mp4')
                    await tool.locator('summary').click()
                    await expect(tool).not_to_have_attribute('open', '')
                    await legacy.click()
                    await expect(page.locator('#title')).to_contain_text('legacy-mpeg4')
                    await play(page)
                    notice = page.locator('#playbackNotice')
                    await expect(notice).to_be_visible()
                    convert = notice.get_by_role('button', name='转为通用版本', exact=True)
                    await expect(convert).to_be_visible()
                    if args.artifacts:
                        await page.locator('#videoStage').screenshot(path=args.artifacts / 'universal-notice.png')
                    await page.get_by_role('tab', name='聊天', exact=True).click()
                    await convert.click()
                    await expect(library_tab).to_have_attribute('aria-selected', 'true')
                    await expect(tool).to_have_attribute('open', '')
                    assert await film.input_value() == 'legacy-mpeg4.mp4'
                    await expect(info).to_have_text(ESTIMATED)
                    evidence['notice_jump'] = {'preselected': 'legacy-mpeg4.mp4'}

                    # Submitting queues the job in the processing panel; a repeat shows the server's reason.
                    await start.click()
                    job = page.locator('#conversions .conversion-job')
                    await expect(job).to_have_count(1)
                    await expect(job.locator('.conversion-name')).to_have_text('legacy-mpeg4.mp4')
                    await expect(job.locator('small').first).to_have_text('转为通用版本 · 1080p · 等待处理')
                    await expect(page.locator('#universalStatus')).to_have_text('已加入视频处理')
                    await start.click()
                    await expect(page.locator('#universalStatus')).to_have_text('无法开始转换：这部影片已在转换中')
                    evidence['submitted'] = await job.locator(':scope > :is(.conversion-name, small)').all_inner_texts()

                    # A universal version and an online source explain the failure without the button.
                    await page.locator('#library .movie[data-file="playable-h264.mp4"]').click()
                    await expect(notice).to_be_hidden()
                    await page.locator('details.network-video summary').click()
                    await page.locator('#networkUrl').fill('https://media.example/clips')
                    await page.locator('#networkMode').select_option('direct')
                    await page.locator('#networkResolve').click()
                    await page.locator('#networkResults button').first.click()
                    await expect(page.locator('#title')).to_contain_text('网页视频')
                    await expect(notice).to_be_visible()  # Metadata with no picture is enough.
                    await expect(convert).to_be_hidden()
                    evidence['online_notice'] = {'button': False}
                    await page.evaluate("CinemaLocale.setLanguage('en')")
                    await expect(info).to_have_text('MPEG-4 · 180p · AAC → H.264 · AAC, up to 1080p. About 5 min')
                    await expect(tool.locator('summary')).to_have_text('Convert to universal version')
                    evidence['english_info'] = await info.inner_text()
                    await context.close()
                    assert not errors, errors
                    print(json.dumps({'chrome': browser.version, 'evidence': evidence, 'browser_errors': errors,
                                      'not_verified': ['Safari / mobile browsers', 'a universal version the device cannot decode',
                                                       'a real conversion after submitting (see tests/test_universal.py)']},
                                     ensure_ascii=False, indent=2))
                finally:
                    await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path)
    asyncio.run(run(parser.parse_args()))
