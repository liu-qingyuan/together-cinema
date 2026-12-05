"""Opt-in: python -m scripts.library_format_smoke [--artifacts DIR].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only app
with temporary generated films written straight into its media directory; never
reads a deployment or personal library. Desktop Chrome decodes H.264/HEVC/VP9 but
not MPEG-4 Part 2, so that sample must carry the "may not play" mark. A second
context removes MediaCapabilities to exercise the canPlayType fallback.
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

SOURCE = ['-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '2']
SAMPLES = {
    'playable-h264.mp4': ['-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac'],
    'legacy-mpeg4.mp4': ['-c:v', 'mpeg4', '-c:a', 'aac'],
}
RISK = '本设备可能无法播放'
NO_MEDIA_CAPABILITIES = 'delete Navigator.prototype.mediaCapabilities'


async def open_library(browser, server, errors, init_script=None):
    context = await browser.new_context(locale='zh-CN')
    if init_script:
        await context.add_init_script(init_script)
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=FMT23')))
    await expect(page.locator('#connection')).to_contain_text('在线')
    await page.get_by_role('tab', name='片库', exact=True).click()
    return page


async def entry(page, name):
    button = page.locator(f'#library .movie[data-file="{name}"]')
    await expect(button).to_be_visible()
    return button


async def check(page, capabilities):
    evidence = {}
    playable = await entry(page, 'playable-h264.mp4')
    await expect(playable.locator('small').first).to_have_text(re.compile(r'^\d+\.\d MiB · H\.264 · 180p · AAC$'))
    legacy = await entry(page, 'legacy-mpeg4.mp4')
    await expect(legacy.locator('small').first).to_have_text(re.compile(r'^\d+\.\d MiB · MPEG-4 · 180p · AAC$'))
    await expect(legacy.locator('small.playback-risk')).to_have_text(RISK)
    broken = await entry(page, 'broken.mp4')
    await expect(broken.locator('small')).to_have_count(1)
    await expect(broken.locator('small')).to_have_text('0.0 MiB')
    await page.wait_for_timeout(500)  # Let any late capability answer render.
    await expect(playable.locator('small.playback-risk')).to_have_count(0)
    await expect(broken.locator('small')).to_have_count(1)
    for name, button in (('playable-h264.mp4', playable), ('legacy-mpeg4.mp4', legacy), ('broken.mp4', broken)):
        evidence[name] = await button.locator('small').all_inner_texts()
    evidence['media_capabilities'] = await page.evaluate("'mediaCapabilities' in navigator")
    assert evidence['media_capabilities'] is capabilities, evidence
    return evidence


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-format-') as directory:
        root = Path(directory)
        app = create_app(root, 'format-synthetic-secret', secure=False)
        for name, codec in SAMPLES.items():
            subprocess.run(['ffmpeg', '-v', 'error', *SOURCE, *codec, str(root / 'media' / name)],
                           check=True, capture_output=True)
        (root / 'media' / 'broken.mp4').write_bytes(b'not a video' * 100)
        async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='chrome')
            errors, evidence = [], {}
            try:
                page = await open_library(browser, server, errors)
                evidence['decodingInfo'] = await check(page, True)
                if args.artifacts:
                    args.artifacts.mkdir(parents=True, exist_ok=True)
                    await page.locator('#library').screenshot(path=args.artifacts / 'library-format.png')
                await page.context.close()

                page = await open_library(browser, server, errors, NO_MEDIA_CAPABILITIES)
                evidence['canPlayType'] = await check(page, False)
                await page.context.close()
                assert not errors, errors
                print(json.dumps({'chrome': browser.version, 'library': evidence, 'browser_errors': errors,
                                  'not_verified': ['Safari / mobile browsers', 'English copy in the browser']},
                                 ensure_ascii=False, indent=2))
            finally:
                await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path)
    asyncio.run(run(parser.parse_args()))
