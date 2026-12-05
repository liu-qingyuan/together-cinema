"""Opt-in: python -m scripts.source_replaced_smoke [--output evidence.json].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only
app with temporary generated VP9 films (playable in Chrome, not universal) and
two independent Chrome contexts in one room. Each film is converted to the
universal version by the real `cinema.conversion --once` subprocess and
committed by the app's own watch loop, while the room watches it:

- `film.mp4` is replaced under the same name while playing;
- `night.webm` becomes `night.mp4` while paused.

Both members must reload the video (a new `loadstart`), return to the room's
position and keep its play / pause state. Never reads a deployment or personal library.
"""
import argparse
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from cinema.server import create_app

SOURCE = ['-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '60']
SAMPLES = {
    'film.mp4': ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-c:a', 'aac'],
    'night.webm': ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-c:a', 'libopus'],
}
COUNT_LOADS = "v=>{window.loads=0;v.addEventListener('loadstart',()=>window.loads++)}"
PLAYBACK = "v=>({file:state.file,paused:v.paused,time:v.currentTime,loads:window.loads,src:v.currentSrc})"


async def open_room(browser, server, errors):
    context = await browser.new_context(locale='zh-CN')
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=RPL25')))
    await expect(page.locator('#connection')).to_contain_text('在线')
    await page.locator('#roomLabel').click()  # Real audio activation.
    await page.get_by_role('tab', name='片库', exact=True).click()
    return page


async def replace(root, page, name):
    """Submit `name` for the universal version, run the real converter once, return its job id."""
    job = await page.evaluate("""async name => {
      const response = await fetch('/api/library/' + encodeURIComponent(name) + '/universal',
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({quality: '720p'})});
      if (response.status !== 202) throw new Error(response.status + ' ' + await response.text());
      return (await response.json()).id}""", name)
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'cinema.conversion', '--once', '--data-dir', str(root),
        stderr=asyncio.subprocess.PIPE)
    _, stderr = await process.communicate()
    assert process.returncode == 0, stderr
    return job


async def reloaded(pages, file, paused):
    """Wait until every page reloaded `file` and settled in the expected play state."""
    for page in pages:
        await page.wait_for_function(
            """([file, paused]) => {const v = document.querySelector('#video');
              return window.loads > 0 && state?.file === file && v.readyState >= 2 && v.paused === paused}""",
            arg=[file, paused], timeout=30000)
    return [await page.locator('#video').evaluate(PLAYBACK) for page in pages]


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-replace-') as directory:
        root = Path(directory)
        app = create_app(root, 'replace-synthetic-secret', secure=False)
        for name, codec in SAMPLES.items():
            subprocess.run(['ffmpeg', '-v', 'error', *SOURCE, '-pix_fmt', 'yuv420p', *codec, str(root / 'media' / name)],
                           check=True, capture_output=True)
        async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='chrome')
            errors, evidence = [], {}
            try:
                host = await open_room(browser, server, errors)
                guest = await open_room(browser, server, errors)
                pages = [host, guest]
                videos = [page.locator('#video') for page in pages]

                # Playing: replaced in place under the same name.
                await host.locator('#library').get_by_role('button', name=re.compile('film')).click()
                await host.locator('#videoStage').hover()
                await host.get_by_label('播放', exact=True).click()
                for page in pages:
                    await page.wait_for_function(
                        "!document.querySelector('#video').paused && document.querySelector('#video').currentTime>4")
                    await page.locator('#video').evaluate(COUNT_LOADS)
                before = [await video.evaluate('v=>v.currentTime') for video in videos]
                started = time.monotonic()
                await replace(root, host, 'film.mp4')
                after = await reloaded(pages, 'film.mp4', paused=False)
                elapsed = time.monotonic() - started
                for was, now in zip(before, after):
                    assert was - 1 <= now['time'] <= was + elapsed + 2, (before, after, elapsed)
                codec = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v', '-show_entries',
                                                 'stream=codec_name', '-of', 'csv=p=0', str(root / 'media' / 'film.mp4')],
                                                text=True).strip()
                assert codec == 'h264', codec
                evidence['playing-mp4-same-name'] = {'before': before, 'after': after, 'elapsed': round(elapsed, 2),
                                                     'codec_after': codec}

                # Paused: renamed from .webm to .mp4.
                await host.locator('#library').get_by_role('button', name=re.compile('night')).click()
                for page in pages:
                    await page.wait_for_function(
                        "state?.file==='night.webm' && document.querySelector('#video').readyState>=1")
                await host.locator('#video').evaluate('v=>{v.currentTime=9}')
                for page in pages:
                    await page.wait_for_function(
                        "document.querySelector('#video').paused && Math.abs(document.querySelector('#video').currentTime-9)<.8")
                    await page.locator('#video').evaluate(COUNT_LOADS)
                before = [await video.evaluate('v=>v.currentTime') for video in videos]
                await replace(root, host, 'night.webm')
                after = await reloaded(pages, 'night.mp4', paused=True)
                for now in after:
                    assert abs(now['time'] - 9) < .8 and now['src'].endswith('/media/night.mp4'), after
                await expect(host.locator('#title')).to_contain_text('night')
                evidence['paused-webm-renamed'] = {'before': before, 'after': after}

                assert not errors, errors
                result = {'chrome': browser.version, 'cases': evidence, 'browser_errors': errors,
                          'not_verified': ['Safari / mobile browsers', 'real deployment and long films']}
                print(json.dumps(result, ensure_ascii=False, indent=2))
                if args.output:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
            finally:
                await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    asyncio.run(run(parser.parse_args()))
