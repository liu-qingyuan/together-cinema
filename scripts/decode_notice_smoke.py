"""Opt-in: python -m scripts.decode_notice_smoke [--output evidence.json] [--artifacts DIR].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only
app with temporary generated media; never reads a deployment or personal library.
Desktop Chrome decodes H.264/HEVC/AV1/VP9, so the undecodable samples use
MPEG-4 Part 2 video: with an AAC track Chrome drops the video and plays sound
over a black picture (videoWidth 0); without audio the element fires `error`.
"""
import argparse
import asyncio
import json
import re
import subprocess
import tempfile
from pathlib import Path

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from cinema.server import create_app

SOURCE = ['-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '30']
SAMPLES = {
    'decodable-h264.mp4': ['-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac'],
    'sound-only-mpeg4.mp4': ['-c:v', 'mpeg4', '-c:a', 'aac'],
    'error-mpeg4.mp4': ['-c:v', 'mpeg4', '-an'],
}
NO_FRAMES = """HTMLVideoElement.prototype.getVideoPlaybackQuality=function(){
  return {totalVideoFrames:0,droppedVideoFrames:0,creationTime:performance.now()}}"""


async def open_room(browser, server, errors, init_script=None):
    context = await browser.new_context(locale='zh-CN')
    if init_script:
        await context.add_init_script(init_script)
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=DEC21')))
    await expect(page.locator('#connection')).to_contain_text('在线')
    await page.locator('#roomLabel').click()  # Real audio activation.
    await page.get_by_role('tab', name='片库', exact=True).click()
    return page


async def choose(page, name):
    await page.locator('#library').get_by_role('button', name=re.compile(re.escape(name))).click()
    await expect(page.locator('#title')).to_contain_text(name.removesuffix('.mp4'))


async def play(page):
    await page.locator('#videoStage').hover()
    await page.get_by_label('播放', exact=True).click()
    await page.wait_for_function("!document.querySelector('#video').paused && document.querySelector('#video').currentTime>4")


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-decode-') as directory:
        root = Path(directory)
        app = create_app(root, 'decode-synthetic-secret', secure=False)
        for name, codec in SAMPLES.items():
            subprocess.run(['ffmpeg', '-v', 'error', *SOURCE, *codec, str(root / 'media' / name)],
                           check=True, capture_output=True)
        async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='chrome')
            errors, evidence = [], {}
            notice = '无法解码'
            try:
                page = await open_room(browser, server, errors)
                overlay = page.locator('#playbackNotice')
                await expect(overlay).to_be_hidden()

                await choose(page, 'decodable-h264.mp4')
                await play(page)
                await expect(overlay).to_be_hidden()
                evidence['decodable-h264'] = await page.locator('#video').evaluate(
                    "v=>({width:v.videoWidth,frames:v.getVideoPlaybackQuality().totalVideoFrames,notice:false})")
                assert evidence['decodable-h264']['frames'] > 0, evidence

                await choose(page, 'sound-only-mpeg4.mp4')
                await expect(overlay).to_be_visible()
                await expect(overlay).to_contain_text(notice)
                await expect(overlay.get_by_role('button')).to_have_count(0)
                await expect(page.locator('.library-tools')).not_to_contain_text('通用版本')
                evidence['sound-only-mpeg4'] = await page.locator('#video').evaluate(
                    "v=>({width:v.videoWidth,error:v.error?.code??null,notice:true})")
                if args.artifacts:
                    args.artifacts.mkdir(parents=True, exist_ok=True)
                    await page.locator('#videoStage').screenshot(path=args.artifacts / 'decode-notice.png')

                await choose(page, 'error-mpeg4.mp4')
                await expect(overlay).to_be_visible()
                await expect(overlay).to_contain_text(notice)
                evidence['error-mpeg4'] = await page.locator('#video').evaluate(
                    "v=>({width:v.videoWidth,error:v.error?.code??null,notice:true})")
                assert evidence['error-mpeg4']['error'] is not None, evidence

                await choose(page, 'decodable-h264.mp4')
                await expect(overlay).to_be_hidden()
                await page.context.close()

                # No synthetic file reaches Chrome with metadata but zero decoded
                # frames, so this case stubs the frame counter on a real H.264 play.
                page = await open_room(browser, server, errors, NO_FRAMES)
                await choose(page, 'decodable-h264.mp4')
                await play(page)
                await expect(page.locator('#playbackNotice')).to_contain_text(notice)
                evidence['zero-frames-stubbed-h264'] = {'notice': True}
                await page.context.close()
                assert not errors, errors
                result = {'chrome': browser.version, 'samples': evidence, 'browser_errors': errors,
                          'not_verified': ['real files that play with zero decoded frames',
                                           'Safari / mobile browsers', 'network sources']}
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
