"""Rephotograph Pages and the README in an isolated demo: python -m scripts.capture_site_shots [--only site|readme|hero].

`site` writes docs/site/shots; `readme` writes the README feature shots and the screenshot tour
to docs/showcase; `hero` writes the showcase's hero, desktop, mobile and the animated tour.webp.
Requires ffmpeg, cwebp, img2webp, Chrome, Playwright and the application's Python deps.
Every capture runs a fresh loopback app on a temporary directory with generated films; subtitle
search answers from the local OpenSubtitles fake, online videos from a fixture that never contacts
the page, and voice uses Chrome's fake microphone with a dummy TURN address.
"""
import argparse
import asyncio
import logging
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import tempfile
from unittest import mock

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from cinema.external_media import ExternalMedia, Source
from cinema.opensubtitles import moviehash
from cinema.server import create_app
from scripts.admin_smoke import Codes
from tests import fake_opensubtitles
from tests.fake_opensubtitles import FakeOpenSubtitles, result

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs/site/shots'
SHOWCASE = ROOT / 'docs/showcase'
NAV_HIDDEN = '#siteNav{visibility:hidden}'  # the floating navigation would cover a tall capture
DESKTOP = {'viewport': {'width': 1440, 'height': 900}}
SIDEBAR = {**DESKTOP, 'device_scale_factor': 2}  # the side panel alone is narrow: capture it sharp
PHONE = {'viewport': {'width': 390, 'height': 844}, 'device_scale_factor': 2, 'is_mobile': True, 'has_touch': True}


def webp(png, out):
    subprocess.run(['cwebp', '-quiet', '-q', '88', str(png), '-o', str(out)], check=True)


async def capture(browser, lang, root):
    media = root / 'data'
    app = create_app(media, 'local-shots-only', secure=False)
    for title, color in [('Cloud Atlas', 'skyblue'), ('After the Rain', 'teal')]:
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c={color}:s=320x180',
                        '-t', '2', '-c:v', 'libx264', str(media / 'media' / (title + '.mp4'))], check=True)
    demo = root / 'Sky study.mp4'
    demo.write_bytes((media / 'media/Cloud Atlas.mp4').read_bytes())
    with demo.open('ab') as fp:
        size = 12 * 1024**2
        fp.write(struct.pack('>I4s', size, b'free') + bytes(size - 8))
    async with TestServer(app) as server:
        ctx = await browser.new_context(locale=lang, viewport={'width':540, 'height':1050},
                                        device_scale_factor=1.6, reduced_motion='reduce')
        try:
            await ctx.add_init_script("if (!localStorage.getItem('together-cinema.appearance')) localStorage.setItem('together-cinema.appearance','day')")
            p = await ctx.new_page()
            async def snap(key, selector):
                png = root / (key + '.png')
                await p.locator(selector).screenshot(path=png, animations='disabled')
                webp(png, OUT / f'{lang}-{key}.webp')
            await p.goto(str(server.make_url('/?room=SKY01')))
            await expect(p.locator('#connection')).to_contain_text('Host' if lang=='en' else '房主')
            await p.locator('[data-tab=library]').click()
            await expect(p.locator('#library')).to_contain_text('After the Rain')
            await snap('library', '#tab-library')
            await p.locator('#librarySideNetwork').click()
            await p.locator('#networkUrl').fill('https://media.example.org/sky.mp4')
            for mode in ('direct', 'relay'):
                await p.locator('#networkMode').select_option(mode)
                await p.locator('#networkMode').blur()
                await snap(mode, '#libraryNetwork')
            await p.locator('#librarySideLocal').click()
            await p.locator('.library-upload summary').click()
            await p.locator('#file').set_input_files(demo)
            cdp = await ctx.new_cdp_session(p)
            await cdp.send('Network.enable')
            await cdp.send('Network.emulateNetworkConditions', {'offline':False, 'latency':20,
                           'downloadThroughput':10*1024**2, 'uploadThroughput':1024**2})
            await p.locator('#upload').click()
            await expect(p.locator('#uploadStatus')).to_have_text(re.compile(r'\d\d:\d\d:\d\d'), timeout=30000)
            await snap('upload', '.library-upload')
            await expect(p.locator('#uploadStatus')).to_contain_text('Upload complete' if lang=='en' else '并行上传完成',timeout=60000)
            await p.evaluate("localStorage.setItem('together-cinema.appearance','night')")
            await p.reload()
            await p.locator('.voice-settings summary').click()
            await expect(p.locator('html')).to_have_attribute('data-appearance','night')
            await snap('voice', '.voice-dock')  # Never joins the call or opens a microphone.
        finally:
            await ctx.close()


# README demo content per language: the film, its demo subtitles, the online page and the members.
DEMO = {
    'en': {'film': 'Starlight Inn S01E03.mp4', 'other': 'Harbor Lights.mp4', 'room': 'INN03', 'online': 'online',
           'releases': [('Starlight.Inn.S01E03.1080p.WEB.en', 'en', 'Room three is still free.'),
                        ('Starlight.Inn.S01E03.WEB.zh-CN', 'zh-cn', '三号房还空着。')],
           'upload': ('Starlight Inn S01E03.en.srt', 'The lights are on at the inn.'),
           'page': 'https://video.example.org/starlight-inn', 'candidates': ['Starlight Inn · Trailer', 'Starlight Inn · Behind the scenes'],
           'host': 'Mia', 'guest': 'Leo', 'chat': [('Mia', 'Voice is on, can you hear me?'), ('Leo', 'Loud and clear.')],
           'tested': 'Signed in'},
    'zh-CN': {'film': '星河旅店 第3集.mp4', 'other': '港湾灯火.mp4', 'room': 'INN03', 'online': '在线',
              'releases': [('Starlight.Inn.S01E03.WEB.zh-CN', 'zh-cn', '三号房还空着。'),
                           ('Starlight.Inn.S01E03.1080p.WEB.en', 'en', 'Room three is still free.')],
              'upload': ('星河旅店 第3集.chs.srt', '旅店的灯亮了。'),
              'page': 'https://video.example.org/starlight-inn', 'candidates': ['星河旅店 · 预告片', '星河旅店 · 幕后花絮'],
              'host': '小鹿', 'guest': '阿杰', 'chat': [('小鹿', '语音开了，听得到吗？'), ('阿杰', '很清楚。')],
              'tested': '登录成功'},
}
TURN = 'turn:127.0.0.1:9'  # Never contacted: one machine, loopback peers.


class OnlineFixture(ExternalMedia):
    """Resolves any page to the demo candidates, each playing a generated film at `media`, without
    contacting the page."""

    def __init__(self):
        super().__init__('http://unused', 'fixture')
        self.media, self.titles = None, []

    async def resolve(self, url, mode):
        found = []
        for title in self.titles:
            source_id = secrets.token_hex(12)
            self.sources[source_id] = Source(source_id, {'url': self.media, 'kind': 'mp4', 'title': title, 'height': 720},
                                             mode, url)
            found.append(self.describe(source_id))
        return found


def film(path, source, seconds=60):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *source, '-t', str(seconds), '-r', '10', '-c:v', 'libx264',
                    '-preset', 'veryfast', '-tune', 'stillimage', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
                    str(path)], check=True)


GRADIENT = ['-f', 'lavfi', '-i', 'gradients=s=1280x720:c0=0x1d2b64:c1=0xf8cdda:c2=0x6a5acd:speed=0.02:seed=7']


async def room_page(browser, server, lang, nickname, appearance='day', **options):
    context = await browser.new_context(locale=lang, reduced_motion='reduce', **options)
    await context.add_init_script(f"localStorage.setItem('watchLanguage','{lang}');"
                                  f"localStorage.setItem('watchNickname',{nickname!r});"
                                  f"localStorage.setItem('together-cinema.appearance','{appearance}')")
    page = await context.new_page()
    await page.goto(str(server.make_url('/?room=' + DEMO[lang]['room'])))
    await expect(page.locator('#connection')).to_contain_text(DEMO[lang]['online'])
    return page


async def shot(locator, root, out, **options):
    png = root / (out.stem + '.png')
    await locator.screenshot(path=png, animations='disabled', **options)
    webp(png, out)


async def readme(browser, lang, root):
    """The README feature shots of one language: site settings, subtitles, online video and voice."""
    demo, data = DEMO[lang], root / 'data'
    (data / 'media').mkdir(parents=True)
    film(data / 'media' / demo['film'], GRADIENT)
    film(data / 'media' / demo['other'], ['-f', 'lavfi', '-i', 'color=c=0x2f4858:s=1280x720'], 10)
    fake = FakeOpenSubtitles()
    fake.by_hash = {moviehash(data / 'media' / demo['film']):
                    [result(9100 + n, release, language, text, hash_match=n == 0)
                     for n, (release, language, text) in enumerate(demo['releases'])]}
    online = OnlineFixture()
    online.titles = demo['candidates']
    codes = Codes()
    log = logging.getLogger('cinema')
    log.addHandler(codes)
    log.setLevel(logging.INFO)
    try:
        async with TestServer(fake.app, host='127.0.0.1') as fake_server:
            # `.env` names only the service's address: subtitle search and voice are set in the wizard.
            with mock.patch.dict(os.environ, {'OPENSUBTITLES_API_URL': fake.base_url(fake_server)}), \
                    mock.patch('cinema.server.ExternalMedia', return_value=online):
                app = create_app(data, 'readme-shots-only', secure=False)
            async with TestServer(app, host='127.0.0.1') as server:
                online.media = str(server.make_url('/media/' + demo['other']))
                await site_settings(browser, server, lang, root, codes)
                await subtitles(browser, server, lang, root)
                await online_video(browser, server, lang, root)
                await voice(browser, server, lang, root)
    finally:
        log.removeHandler(codes)


async def site_settings(browser, server, lang, root, codes):
    context = await browser.new_context(locale=lang, viewport={'width': 900, 'height': 700}, reduced_motion='reduce')
    await context.add_init_script(f"localStorage.setItem('watchLanguage','{lang}')")
    page = await context.new_page()
    await page.goto(str(server.make_url('/admin')))
    await page.fill('#setupCode', codes.codes[0])
    await page.fill('#setupPassword', 'readme-demo-password')
    await page.fill('#setupConfirm', 'readme-demo-password')
    await page.locator('#setupConfirm').blur()
    await shot(page, root, SHOWCASE / f'{lang}-admin-wizard.webp', full_page=True)
    await page.click('#setupSubmit')
    await page.fill('#subtitlesApiKey', fake_opensubtitles.API_KEY)
    await page.fill('#subtitlesUsername', fake_opensubtitles.USERNAME)
    await page.fill('#subtitlesPassword', fake_opensubtitles.PASSWORD)
    await page.click('#subtitlesForm [data-save]')
    await page.fill('#voiceUrls', TURN)
    await page.fill('#voiceSecret', 'readme-demo-turn-secret')
    await page.click('#voiceForm [data-save]')
    await expect(page.locator('#settingsView')).to_be_visible()
    await page.click('#subtitlesTest')
    await expect(page.locator('#subtitlesStatus')).to_contain_text(DEMO[lang]['tested'])
    await shot(page, root, SHOWCASE / f'{lang}-admin-settings.webp', full_page=True)
    await context.close()


async def subtitles(browser, server, lang, root):
    """Subtitle matching on a phone at night, then the player's subtitle offset on a computer."""
    demo = DEMO[lang]
    page = await room_page(browser, server, lang, demo['host'], 'night', **PHONE)
    await page.locator('[data-tab=library]').click()
    await page.locator('#subtitleMatch summary').click()
    await page.locator('#library').get_by_role('button', name=re.compile(re.escape(demo['film'][:8]))).click()
    await expect(page.locator('#subtitleSearchPanel')).to_be_visible()
    name, text = demo['upload']
    await page.locator('#subtitleFile').set_input_files(
        files={'name': name, 'mimeType': 'text/plain', 'buffer': f'1\n00:00:00,000 --> 00:01:00,000\n{text}\n'.encode()})
    await page.locator('#subtitleUploadButton').click()
    await expect(page.locator('#subtitleList li')).to_have_count(1)
    await page.locator('#subtitleSearchButton').click()
    await expect(page.locator('#subtitleResults button')).to_have_count(2)
    await page.locator('#subtitleResults button').first.click()
    await expect(page.locator('#subtitleList li')).to_have_count(2)
    await expect(page.locator('#subtitleQuota')).to_contain_text('19')
    await page.locator('#subtitleMatch').scroll_into_view_if_needed()
    await shot(page.locator('#subtitleMatch'), root, SHOWCASE / f'{lang}-subtitles-matching.webp')
    await page.context.close()

    page = await room_page(browser, server, lang, demo['guest'], **DESKTOP)
    await page.locator('[data-tab=library]').click()
    await page.locator('#library').get_by_role('button', name=re.compile(re.escape(demo['film'][:8]))).click()
    await page.wait_for_function("document.querySelector('#video').readyState >= 2")
    await page.evaluate("document.querySelector('#video').currentTime = 6")
    await page.wait_for_function("[...document.querySelector('#video').textTracks].some(t => t.mode === 'showing' && t.activeCues?.length)")
    await page.locator('#videoStage').scroll_into_view_if_needed()
    await page.mouse.move(0, 0)
    await page.locator('#videoStage').hover()
    await page.locator('.art-control-setting').click()
    panel = page.locator('.art-settings .art-setting-panel.art-current')
    await panel.locator('[data-name="subtitleOffset"]').click()
    await panel.locator('[data-name="subtitleOffsetLater"]').click()
    await page.wait_for_function("document.querySelector('.art-settings').getAnimations().length === 0")
    await shot(page.locator('#videoStage'), root, SHOWCASE / f'{lang}-subtitles-offset.webp', style=NAV_HIDDEN)
    await page.context.close()


async def online_video(browser, server, lang, root):
    """The Online side of the library: a resolved page's candidates and the room's online video."""
    demo = DEMO[lang]
    page = await room_page(browser, server, lang, demo['host'], **SIDEBAR)
    await page.locator('[data-tab=library]').click()
    await page.locator('#librarySideNetwork').click()
    await page.locator('#networkUrl').fill(demo['page'])
    await page.locator('#networkResolve').click()
    await expect(page.locator('#networkResults button')).to_have_count(2)
    await page.locator('#networkResults button').first.click()
    await expect(page.locator('#networkShelf')).to_be_visible()
    await expect(page.locator('#title')).to_contain_text(demo['candidates'][0])
    await shot(page.locator('#tab-library'), root, SHOWCASE / f'{lang}-online-video.webp', style=NAV_HIDDEN)
    # Leave the room on the local film for the next shots.
    await page.locator('#librarySideLocal').click()
    await page.locator('#library').get_by_role('button', name=re.compile(re.escape(demo['film'][:8]))).click()
    await expect(page.locator('#title')).to_contain_text(demo['film'][:8])
    await page.context.close()


async def voice(browser, server, lang, root):
    """Two members in room voice, with a short chat, on a computer."""
    demo = DEMO[lang]
    pages = [await room_page(browser, server, lang, demo[who], **SIDEBAR) for who in ('host', 'guest')]
    for page in pages:
        await page.locator('#voiceJoin').click()
        await expect(page.locator('#voiceLeave')).to_be_visible()
    for (who, text), page in zip(demo['chat'], pages):
        await page.fill('#chatText', text)
        await page.press('#chatText', 'Enter')
        await expect(page.locator('#chatMessages')).to_contain_text(text)
    await expect(pages[0].locator('#voicePeople .voice-person')).to_have_count(2)
    await expect(pages[0].locator('#chatMessages')).to_contain_text(demo['chat'][1][1])
    await pages[0].locator('#chatText').blur()
    await shot(pages[0].locator('.social-panel'), root, SHOWCASE / f'{lang}-voice.webp', style=NAV_HIDDEN)
    for page in pages:
        await page.context.close()


def screening_demo(root):
    """The Chinese tour's app: 《云间来信》 (the sky scene, a subtitle from 00:10 to 00:20) and two short films."""
    data = root / 'data'
    (data / 'media').mkdir(parents=True)
    film(data / 'media/云间来信.mp4', ['-loop', '1', '-i', str(ROOT / 'web/assets/scenes/v1-sky-desktop.webp')])
    film(data / 'media/盛夏的第一个镜头.mp4', ['-f', 'lavfi', '-i', 'color=c=0x87ceeb:s=1280x720'], 5)
    film(data / 'media/雪山之夜.mp4', ['-f', 'lavfi', '-i', 'color=c=0x1b2333:s=1280x720'], 5)
    folder = data / 'subtitles/云间来信.mp4'
    folder.mkdir(parents=True)
    (folder / 'tracks.json').write_text('{"tracks": [{"id": "1", "label": "中文", "lang": "zh", "default": true, '
                                        '"format": "vtt"}], "unsupported_count": 0}')
    (folder / '1.vtt').write_text('WEBVTT\n\n00:00:10.000 --> 00:00:20.000\n抬头看，我们窗外是同一片天。\n')
    return create_app(data, 'readme-shots-only', secure=False)


async def zh_page(browser, server, nickname, appearance, viewport, path='/?room=10', **options):
    context = await browser.new_context(locale='zh-CN', viewport=viewport, reduced_motion='reduce', **options)
    await context.add_init_script(f"localStorage.setItem('watchLanguage','zh-CN');localStorage.setItem('watchNickname','{nickname}');"
                                  f"localStorage.setItem('together-cinema.appearance','{appearance}')")
    page = await context.new_page()
    await page.goto(str(server.make_url(path)))
    return page


async def pick_film(page, name):
    await page.locator('[data-tab=library]').click()
    await page.locator('#library').get_by_role('button', name=re.compile(name)).click()
    await page.wait_for_function("document.querySelector('#video').readyState >= 2")


async def tour(browser, root):
    """The Chinese screenshot tour of docs/showcase/README.md, in a two-member demo room: entry, opening,
    library, members, journal, scenery and viewing settings. hero(), not this, makes hero, desktop,
    mobile and tour.webp."""
    app = screening_demo(root)

    async def open_page(nickname, appearance, viewport, path='/?room=10', **options):
        return await zh_page(browser, server, nickname, appearance, viewport, path, **options)

    async with TestServer(app, host='127.0.0.1') as server:
        page = await open_page('小云', 'night', {'width': 1360, 'height': 1030}, '/')
        await page.get_by_role('button', name='雪山银河').click()
        await page.locator('#entryRoomCode').fill('10')
        await page.locator('#entryRoomCode').blur()
        await page.mouse.move(0, 0)
        await page.wait_for_timeout(800)
        await shot(page, root, SHOWCASE / 'entry.webp')
        await page.context.close()

        page = await open_page('小云', 'day', {'width': 1360, 'height': 830})
        await expect(page.locator('#connection')).to_contain_text('房主')
        guest = await open_page('阿岚', 'night', {'width': 390, 'height': 844})
        await expect(page.locator('#connection')).to_contain_text('2 人在线')
        await page.mouse.move(0, 0)
        await page.wait_for_timeout(800)
        await shot(page, root, SHOWCASE / 'opening.webp')

        await page.locator('[data-tab=library]').click()
        await page.locator('#library').get_by_role('button', name=re.compile('云间来信')).click()
        await page.wait_for_function("document.querySelector('#video').readyState >= 2")
        await page.evaluate("document.querySelector('#video').currentTime = 13")
        await page.wait_for_function("[...document.querySelector('#video').textTracks].some(t => t.mode === 'showing' && t.activeCues?.length)")
        await page.evaluate("scrollTo(0, document.querySelector('#videoStage').getBoundingClientRect().top + scrollY - 82)")
        await page.mouse.move(500, 300)
        await page.wait_for_timeout(500)
        await shot(page, root, SHOWCASE / 'library.webp')

        await page.locator('[data-tab=members]').click()
        await expect(page.locator('#membersList')).to_contain_text('阿岚')
        await shot(page.locator('.social-panel'), root, SHOWCASE / 'members.webp')

        await page.evaluate("document.querySelector('#together').scrollIntoView({block: 'start'})")
        await page.wait_for_timeout(1000)
        await shot(page, root, SHOWCASE / 'journal.webp')

        await page.get_by_role('button', name=re.compile('樱花小径')).first.click()
        await page.evaluate("document.querySelector('#atmosphere').scrollIntoView({block: 'start'})")
        await page.mouse.move(0, 0)
        await page.wait_for_timeout(1000)
        await shot(page.locator('#atmosphere'), root, SHOWCASE / 'scenes.webp', style=NAV_HIDDEN)

        await guest.set_viewport_size({'width': 352, 'height': 780})
        await guest.evaluate("document.querySelector('#advancedControls').scrollIntoView({block: 'start'})")
        await guest.locator('#advancedControls summary, #advancedControls button').filter(has_text='画面与字幕').first.click()
        await guest.evaluate('document.activeElement.blur()')
        await guest.mouse.move(0, 0)
        await guest.wait_for_timeout(800)
        await shot(guest, root, SHOWCASE / 'settings.webp')
        await page.context.close()
        await guest.context.close()


HERO_CHAT = [('阿岚', '我到了，今晚看这片云？'), ('小云', '好，我来按播放。'), ('阿岚', '看见了，是同一片天。')]
SYNCED = "(t) => { const v = document.querySelector('#video'); return v.paused && Math.abs(v.currentTime - t) < 0.3 }"


async def hero(browser, root):
    """The README's first pictures: a light desktop and a dark phone viewport, two sessions of room 10
    paused at 00:13 of 《云间来信》 (desktop.webp, mobile.webp and both side by side in hero.webp),
    then the 20-second tour.webp of a fresh room."""
    app = screening_demo(root)
    async with TestServer(app, host='127.0.0.1') as server:
        host = await zh_page(browser, server, '小云', 'day', {'width': 1360, 'height': 830})
        await expect(host.locator('#connection')).to_contain_text('房主')
        guest = await zh_page(browser, server, '阿岚', 'night', PHONE['viewport'],
                              **{k: v for k, v in PHONE.items() if k != 'viewport'})
        await expect(host.locator('#connection')).to_contain_text('2 人在线')
        for who, text in HERO_CHAT:
            page = host if who == '小云' else guest
            await page.wait_for_timeout(600)  # The server refuses a member's second message within 0.5 s.
            await page.fill('#chatText', text)
            await page.press('#chatText', 'Enter')
            await expect(host.locator('#chatMessages')).to_contain_text(text)
        await page.locator('#chatText').blur()
        await pick_film(host, '云间来信')
        await host.evaluate("document.querySelector('#video').currentTime = 13")
        await host.wait_for_function(SYNCED, arg=13)
        await guest.wait_for_function(SYNCED, arg=13)
        await host.locator('[data-tab=chat]').click()
        for page, top in ((host, 82), (guest, 64)):
            await page.wait_for_function("[...document.querySelector('#video').textTracks].some(t => t.mode === 'showing' && t.activeCues?.length)")
            await page.evaluate(f"scrollTo(0, document.querySelector('#videoStage').getBoundingClientRect().top + scrollY - {top})")
            await page.locator('#videoStage').hover()
            await page.wait_for_timeout(600)
        await shot(host, root, SHOWCASE / 'desktop.webp')
        await shot(guest, root, SHOWCASE / 'mobile.webp')
        await compose_hero(browser, root)
        await host.context.close()
        await guest.context.close()
        await record_tour(browser, server, root)


async def compose_hero(browser, root):
    """Lay desktop.png and mobile.png out side by side in a browser frame and a phone frame: hero.webp."""
    import base64
    url = lambda name: 'data:image/png;base64,' + base64.b64encode((root / name).read_bytes()).decode()
    context = await browser.new_context(viewport={'width': 1560, 'height': 906})
    page = await context.new_page()
    await page.set_content(f'''<!doctype html><html lang="zh-CN"><style>
      body{{margin:0;width:1560px;height:906px;overflow:hidden;font-family:system-ui,-apple-system,"PingFang SC",sans-serif;
        color:#17191f;background:linear-gradient(135deg,#f6f8fb,#e8ecf1)}}
      .kicker{{position:absolute;left:52px;top:44px;margin:0;font-size:13px;letter-spacing:3.5px;color:#4c5262}}
      h1{{position:absolute;left:50px;top:66px;margin:0;font-size:50px;font-weight:650;letter-spacing:1px}}
      .meta{{position:absolute;right:56px;top:102px;margin:0;font-size:19px;color:#4c5262}}
      .desk{{position:absolute;left:52px;top:166px;width:1080px;border-radius:14px;overflow:hidden;background:#fff;
        box-shadow:0 24px 60px #2a344a26,0 0 0 1px #d6dbe4}}
      .bar{{height:26px;background:#eef1f5;display:flex;gap:7px;align-items:center;padding-left:14px}}
      .bar i{{width:9px;height:9px;border-radius:50%;background:#c5cbd6}}
      .desk img{{display:block;width:1080px}}
      .phone{{position:absolute;left:1208px;top:186px;padding:11px;border-radius:44px;background:#16181d;
        box-shadow:0 24px 60px #10142540,0 0 0 2px #3a3f4b}}
      .phone img{{display:block;width:278px;border-radius:34px}}
      .cap{{position:absolute;margin:0;font-size:16px;color:#3c4150}} .cap b{{margin-right:12px}}
    </style><p class="kicker">TOGETHER CINEMA &nbsp;/&nbsp; SCREENING ROOM</p><h1>不同的地方，同一帧。</h1>
    <p class="meta">房间 10 · 2 人在线 &nbsp;/&nbsp; 实际界面 · 演示数据</p>
    <div class="desk"><div class="bar"><i></i><i></i><i></i></div><img src="{url('desktop.png')}"></div>
    <div class="phone"><img src="{url('mobile.png')}"></div>
    <p class="cap" style="left:52px;top:866px"><b>01</b>桌面 · 日间模式</p>
    <p class="cap" style="left:1212px;top:866px"><b>02</b>手机视口 · 夜间模式</p></html>''')
    await page.evaluate('Promise.all([...document.images].map(i => i.decode()))')
    await shot(page, root, SHOWCASE / 'hero.webp')
    await context.close()


TOUR_SCALE = 840 / 1360  # A 1360 × 830 desktop drawn at 840 × 513: README-sized frames without resampling.


async def record_tour(browser, server, root):
    """tour.webp: about 20 seconds of a fresh room from the gallery to viewing settings, as timed screenshots
    joined by img2webp (this ffmpeg has no WebP encoder)."""
    frames, folder = [], root / 'tour'
    folder.mkdir()
    page = await zh_page(browser, server, '小云', 'day', {'width': 1360, 'height': 830}, '/',
                         device_scale_factor=TOUR_SCALE)

    async def frame(hold=None, wait=0):
        """Screenshot now; show it `hold` ms, or until the next frame when None."""
        if wait:
            await page.wait_for_timeout(wait)
        png = folder / f'{len(frames):03d}.png'
        await page.screenshot(path=png, animations='disabled')
        frames.append([png, hold, asyncio.get_running_loop().time()])

    async def scroll_to(selector, top=0, steps=5):
        start = await page.evaluate('scrollY')
        end = await page.evaluate(f"document.querySelector('{selector}').getBoundingClientRect().top + scrollY - {top}")
        for n in range(1, steps + 1):
            await page.evaluate(f'scrollTo(0, {start + (end - start) * n / steps})')
            await frame(120)

    await page.mouse.move(0, 0)
    await frame(1400, 800)
    for n in range(1, 3):
        await page.locator('#entryRoomCode').fill('TOUR'[:n * 2])
        await frame(350)
    await page.locator('#entryRoomCode').press('Enter')
    await expect(page.locator('#connection')).to_contain_text('房主')
    await frame(1500, 900)
    guest = await zh_page(browser, server, '阿岚', 'night', PHONE['viewport'], '/?room=TOUR',
                          **{k: v for k, v in PHONE.items() if k != 'viewport'})
    await expect(page.locator('#connection')).to_contain_text('2 人在线')
    await scroll_to('#videoStage', 82)
    await frame(900)
    await page.locator('[data-tab=library]').click()
    await frame(1300, 300)
    await page.locator('#librarySideNetwork').click()
    await page.locator('#networkUrl').fill('https://video.example.org/starlight-inn')
    await page.locator('#networkUrl').blur()
    await frame(1300, 300)
    await page.locator('#librarySideLocal').click()
    await frame(500, 200)
    await pick_film(page, '云间来信')
    await page.evaluate("document.querySelector('#video').currentTime = 8")
    await page.wait_for_function("document.querySelector('#video').seeking === false")
    await page.locator('[data-tab=chat]').click()
    await page.locator('#videoStage').click()
    await page.wait_for_function("!document.querySelector('#video').paused")
    await guest.wait_for_function("!document.querySelector('#video').paused")
    for n, (who, text) in enumerate([('阿岚', '同一片天！'), ('小云', '开始啦'), ('阿岚', '这朵云像鲸鱼')]):
        sender = guest if who == '阿岚' else page
        await sender.fill('#danmakuText', text)
        await sender.press('#danmakuText', 'Enter')
        if n == 0:
            await guest.fill('#chatText', '我到了，声音也同步。')
            await guest.press('#chatText', 'Enter')
        for _ in range(5):
            await frame(wait=150)
    await page.mouse.move(600, 400)
    for _ in range(6):
        await frame(wait=150)
    await page.locator('.art-control-setting').click()
    await frame(1200, 400)
    await page.locator('.art-settings .art-setting-panel.art-current [data-name="roomDanmaku"]').click()
    await frame(1500, 400)
    await page.keyboard.press('Escape')
    await page.mouse.click(5, 5)
    await scroll_to('#atmosphere', 0, 6)
    await page.get_by_role('button', name=re.compile('樱花小径')).first.click()
    await frame(1500, 900)
    await scroll_to('#advancedControls', 0, 4)
    await page.locator('#advancedControls summary, #advancedControls button').filter(has_text='画面与字幕').first.click()
    await page.evaluate('document.activeElement.blur()')
    await frame(2200, 500)
    await guest.context.close()
    await page.context.close()

    args = ['img2webp', '-loop', '0', '-lossy', '-q', '70', '-m', '6']
    for n, (png, hold, at) in enumerate(frames):
        if hold is None:  # Motion: shown for as long as it took to the next screenshot.
            hold = round((frames[n + 1][2] - at) * 1000)
        args += ['-d', str(hold), str(png)]
    subprocess.run([*args, '-o', str(SHOWCASE / 'tour.webp')], check=True, stdout=subprocess.DEVNULL)


async def main(only):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel='chrome', args=[
            '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'])
        try:
            for lang in ('en', 'zh-CN'):
                for kind, run in (('site', capture), ('readme', readme)):
                    if only in (None, kind):
                        with tempfile.TemporaryDirectory() as tmp:
                            await run(browser, lang, Path(tmp))
            if only in (None, 'readme'):
                with tempfile.TemporaryDirectory() as tmp:
                    await tour(browser, Path(tmp))
            if only in (None, 'hero'):
                with tempfile.TemporaryDirectory() as tmp:
                    await hero(browser, Path(tmp))
        finally:
            await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only', choices=('site', 'readme', 'hero'))
    asyncio.run(main(parser.parse_args().only))
