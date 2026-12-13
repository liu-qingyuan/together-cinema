"""Opt-in: python -m scripts.decode_notice_smoke [--output evidence.json] [--artifacts DIR].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only
app with temporary generated media; never reads a deployment or personal library.
Desktop Chrome decodes H.264/HEVC/AV1/VP9, so the undecodable samples use
MPEG-4 Part 2 video: with an AAC track Chrome drops the video and plays sound
over a black picture (videoWidth 0); without audio the element fires `error`.
The HLS sample is fMP4 MPEG-4 Part 2 relayed from https://media.example, whose
transport alone is mapped to a local fixture; hls.js cannot buffer it and fails
fatally. A background tab is simulated with an init script that reports
`document.hidden` and zero decoded frames while "hidden", as Chrome does when it
suspends video decoding in a hidden tab, and fires `visibilitychange`.
"""
import argparse
import asyncio
import json
import re
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from yarl import URL

from cinema.external_media import ExternalMedia, public_url
from cinema.server import create_app

SOURCE = ['-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '30']
SAMPLES = {
    'decodable-h264.mp4': ['-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac'],
    'sound-only-mpeg4.mp4': ['-c:v', 'mpeg4', '-c:a', 'aac'],
    'error-mpeg4.mp4': ['-c:v', 'mpeg4', '-an'],
}
HLS = ['-c:v', 'mpeg4', '-an', '-f', 'hls', '-hls_time', '4', '-hls_segment_type', 'fmp4', '-hls_playlist_type', 'vod']
NO_FRAMES = """HTMLVideoElement.prototype.getVideoPlaybackQuality=function(){
  return {totalVideoFrames:0,droppedVideoFrames:0,creationTime:performance.now()}}"""
# Nothing is presented either: no frame callback ever fires.
UNDECODED = NO_FRAMES + "\nHTMLVideoElement.prototype.requestVideoFrameCallback=function(){return 0};"
# iPhone Safari can report no size at first and no decoded frames while it shows the picture.
NO_COUNTERS = NO_FRAMES + """
Object.defineProperty(HTMLVideoElement.prototype,'videoWidth',{configurable:true,get(){return 0}});"""
BACKGROUND = """window.pageHidden=false;
Object.defineProperty(Document.prototype,'hidden',{configurable:true,get(){return window.pageHidden}});
Object.defineProperty(Document.prototype,'visibilityState',{configurable:true,get(){return window.pageHidden?'hidden':'visible'}});
const quality=HTMLVideoElement.prototype.getVideoPlaybackQuality;
HTMLVideoElement.prototype.getVideoPlaybackQuality=function(){
  const real=quality.call(this);return window.pageHidden?{totalVideoFrames:0,droppedVideoFrames:0,creationTime:real.creationTime}:real};
window.setPageHidden=hidden=>{window.pageHidden=hidden;document.dispatchEvent(new Event('visibilitychange'))};"""
UI = {
    'zh-CN': {'online': '在线', 'library': '片库', 'play': '播放', 'members': '成员',
              'local': ['无法解码', '在电脑上', 'H.264 MP4', '重新上传'],
              'network': ['无法解码', '网络片源'], 'not_network': '重新上传'},
    'en-US': {'online': 'online', 'library': 'Library', 'play': 'Play', 'members': 'Members',
              'local': ['cannot decode', 'on a computer', 'H.264 MP4', 'upload it again'],
              'network': ['cannot decode', 'online video'], 'not_network': 'upload'},
}


async def open_room(browser, server, errors, init_script=None, locale='zh-CN', room='DEC21', hold=None):
    context = await browser.new_context(locale=locale)
    if init_script:
        await context.add_init_script(init_script)
    if hold:
        await context.route(*hold)
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=' + room)))
    await expect(page.locator('#connection')).to_contain_text(UI[locale]['online'])
    await page.locator('#roomLabel').click()  # Real audio activation.
    await page.wait_for_function('state')
    if await page.evaluate('state.host_away'):  # The last viewer's hold on the host role (60 s).
        await page.get_by_role('tab', name=UI[locale]['members'], exact=True).click()
        await page.locator('#claim').click()
        await page.wait_for_function('isHost()')
    await page.get_by_role('tab', name=UI[locale]['library'], exact=True).click()
    return page


async def choose(page, name):
    await page.locator('#library').get_by_role('button', name=re.compile(re.escape(name))).click()
    await expect(page.locator('#title')).to_contain_text(name.removesuffix('.mp4'))


async def play(page, locale='zh-CN'):
    await page.locator('#videoStage').hover()
    await page.get_by_label(UI[locale]['play'], exact=True).click()
    await page.wait_for_function("!document.querySelector('#video').paused && document.querySelector('#video').currentTime>4")


async def expect_notice(overlay, locale, kind):
    await expect(overlay).to_be_visible()
    for text in UI[locale][kind]:
        await expect(overlay).to_contain_text(text)
    if kind == 'network':
        await expect(overlay).not_to_contain_text(UI[locale]['not_network'])
    await expect(overlay.get_by_role('button')).to_have_count(0)


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-decode-') as directory:
        root = Path(directory)
        (root / 'origin').mkdir()
        subprocess.run(['ffmpeg', '-v', 'error', *SOURCE[:4], '-t', '12', *HLS, str(root / 'origin' / 'bad.m3u8')],
                       check=True, capture_output=True)

        async def origin_file(request):
            return web.FileResponse(root / 'origin' / request.match_info['name'])

        origin_app = web.Application()
        origin_app.router.add_get('/{name}', origin_file)
        async with TestServer(origin_app, host='127.0.0.1') as origin:
            class FixtureTransport(ExternalMedia):
                async def request(self, url, method='GET', headers=None):
                    public_url(url)
                    assert urlsplit(url).hostname == 'media.example'
                    response = await self.session.request(method, origin.make_url(urlsplit(url).path),
                                                          headers=headers, allow_redirects=False)
                    response._url = URL(url)
                    return response

            # Keyed by the app's password, as in production, so a gateway in front can open relays.
            with patch('cinema.server.ExternalMedia',
                       return_value=FixtureTransport('http://127.0.0.1:9', 'decode-synthetic-secret')):
                app = create_app(root / 'data', 'decode-synthetic-secret', secure=False)
            for name, codec in SAMPLES.items():
                subprocess.run(['ffmpeg', '-v', 'error', *SOURCE, *codec, str(root / 'data' / 'media' / name)],
                               check=True, capture_output=True)
            async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel='chrome')
                errors, evidence = [], {}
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
                    await expect_notice(overlay, 'zh-CN', 'local')
                    await expect(page.locator('#tab-library')).not_to_contain_text('通用版本')
                    evidence['sound-only-mpeg4'] = await page.locator('#video').evaluate(
                        "v=>({width:v.videoWidth,error:v.error?.code??null,notice:true})")
                    evidence['notice-zh-CN'] = await overlay.inner_text()
                    if args.artifacts:
                        args.artifacts.mkdir(parents=True, exist_ok=True)
                        await page.locator('#videoStage').screenshot(path=args.artifacts / 'decode-notice.png')

                    await choose(page, 'error-mpeg4.mp4')
                    await expect_notice(overlay, 'zh-CN', 'local')
                    evidence['error-mpeg4'] = await page.locator('#video').evaluate(
                        "v=>({width:v.videoWidth,error:v.error?.code??null,notice:true})")
                    assert evidence['error-mpeg4']['error'] is not None, evidence

                    await choose(page, 'decodable-h264.mp4')
                    await expect(overlay).to_be_hidden()

                    # HLS network source: hls.js reports a fatal error instead of a media element error.
                    await page.get_by_role('tab', name='网络', exact=True).click()
                    await page.locator('#networkUrl').fill('https://media.example/bad.m3u8')
                    await page.locator('#networkMode').select_option('relay')
                    await page.locator('#networkResolve').click()
                    await page.locator('#networkResults button').first.click()
                    await expect(page.locator('#title')).to_contain_text('bad.m3u8')
                    await expect_notice(overlay, 'zh-CN', 'network')
                    evidence['hls-mpeg4'] = {'notice': await overlay.inner_text()}
                    await page.context.close()

                    page = await open_room(browser, server, errors, locale='en-US')
                    # The room may still show the HLS source (the server releases it on a later sweep),
                    # and a room showing a network source opens on the network side of the library.
                    await page.locator('#librarySideLocal').click()
                    await choose(page, 'sound-only-mpeg4.mp4')
                    await expect_notice(page.locator('#playbackNotice'), 'en-US', 'local')
                    evidence['notice-en'] = await page.locator('#playbackNotice').inner_text()
                    await page.context.close()

                    # No synthetic file reaches Chrome with metadata but zero decoded
                    # frames, so this case stubs the frame counter on a real H.264 play.
                    page = await open_room(browser, server, errors, UNDECODED)
                    await choose(page, 'decodable-h264.mp4')
                    await play(page)
                    await expect_notice(page.locator('#playbackNotice'), 'zh-CN', 'local')
                    evidence['zero-frames-stubbed-h264'] = {'notice': True}
                    await page.context.close()

                    # The picture is shown although size and frame counter say otherwise: a notice
                    # raised at load clears once a frame is presented (Chrome presents the first one
                    # before playback, so it may never appear) and playback does not raise it again.
                    page = await open_room(browser, server, errors, NO_COUNTERS)
                    overlay = page.locator('#playbackNotice')
                    await choose(page, 'decodable-h264.mp4')
                    await play(page)
                    await expect(overlay).to_be_hidden()
                    before = await page.locator('#video').evaluate('v=>v.currentTime')
                    await page.wait_for_function("t=>document.querySelector('#video').currentTime>t+4", arg=before)
                    await expect(overlay).to_be_hidden()
                    evidence['counters-zero-picture-shown-h264'] = {'notice_cleared': True}
                    await page.context.close()

                    # Background tab: zero frames while hidden is not a decode failure, and
                    # playback is checked again once the tab is visible.
                    page = await open_room(browser, server, errors, BACKGROUND)
                    overlay = page.locator('#playbackNotice')
                    await choose(page, 'decodable-h264.mp4')
                    played_for_4s = "t=>document.querySelector('#video').currentTime>t+4"
                    await page.evaluate('setPageHidden(true)')
                    await play(page)  # The room may resume past 4 s, so wait past the 3 s check explicitly.
                    before = await page.locator('#video').evaluate('v=>v.currentTime')
                    await page.wait_for_function(played_for_4s, arg=before)
                    await expect(overlay).to_be_hidden()
                    await page.evaluate('setPageHidden(false)')
                    before = await page.locator('#video').evaluate('v=>v.currentTime')
                    await page.wait_for_function(played_for_4s, arg=before)
                    await expect(overlay).to_be_hidden()
                    evidence['background-tab-h264'] = await page.locator('#video').evaluate(
                        "v=>({paused:v.paused,frames:v.getVideoPlaybackQuality().totalVideoFrames,notice:false})")
                    await page.context.close()

                    # A member back from a background tab while the playing film still buffers:
                    # no frames yet is not a decode failure. The member's film bytes are held.
                    host = await open_room(browser, server, errors, room='DEC22')
                    await choose(host, 'decodable-h264.mp4')
                    await play(host)
                    held = asyncio.Event()

                    async def hold(route):
                        await held.wait()
                        await route.continue_()
                    page = await open_room(browser, server, errors, BACKGROUND + 'window.pageHidden=true;',
                                           room='DEC22', hold=('**/media/decodable-h264.mp4', hold))
                    overlay = page.locator('#playbackNotice')
                    await page.wait_for_function("!document.querySelector('#video').paused")
                    await page.evaluate('setPageHidden(false)')
                    await page.wait_for_timeout(4500)
                    await expect(overlay).to_be_hidden()
                    held.set()
                    before = await page.locator('#video').evaluate('v=>v.currentTime')
                    await page.wait_for_function("t=>document.querySelector('#video').currentTime>t+2", arg=before)
                    await expect(overlay).to_be_hidden()
                    evidence['buffering-after-background-h264'] = {'notice': False}
                    await page.context.close()
                    await host.context.close()
                    assert not errors, errors
                    result = {'chrome': browser.version, 'samples': evidence, 'browser_errors': errors,
                              'not_verified': ['real files that play with zero decoded frames',
                                               'a real hidden tab (visibility is simulated)',
                                               'Safari / mobile browsers', 'real online HLS providers']}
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
