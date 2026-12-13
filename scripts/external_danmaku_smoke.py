"""Opt-in: python -m scripts.external_danmaku_smoke [--output evidence.json] [--artifacts DIR].

Requires optional Playwright + local Chrome and ffmpeg. Starts a loopback-only app with
a temporary generated film and the local fake danmu_api of tests/fake_danmu_api.py; never
reads a deployment, a personal library or a real danmaku source. Checks in Chrome that
external danmaku is drawn with member danmaku with its colour and top / bottom position,
that the "external danmaku" switch hides only external danmaku, the Chinese and English
copy, and that nothing appears (and danmu_api sees no request) when it is not configured.
A member danmaku sent from the page shows as "nickname：text" with the sender's room nickname,
while member danmaku saved before nicknames (#51) shows its text alone.
Member danmaku (#52) is boxed in still rainbow text (#85: no animation) and drawn above external danmaku (#60: a
higher z-index), while external danmaku keeps its colour and outline and no z-index; checked with
the default settings and, in the four looks below, with large text over the full area and with the
default half area, where external scrolling danmaku also reaches the layer's first row (#60: no rows
are kept for members) and a phone spreads it over two or more rows. On a layer flooded with
external scrolling danmaku (#60) the ones that find no free row are dropped without a node, so none
overlap, while member danmaku still shows over them. With --artifacts it saves that flooded layer
in each look.
On a phone (#85), with the player scrolled off screen the danmaku engine draws no frames while the film
plays, and back on screen it draws every comment exactly where media time puts it, with no member
danmaku of that moment missing.
For manual matching (#42) it checks the "unmatched" mark of a film the fake cannot match,
that searching and choosing an episode in the library tool draws its external danmaku at
once for the member who chose and for another member of the room, and that clearing the
match in English brings the mark back.
For the shared look (#46) it opens a room at desktop 1440x900 and phone 390x844, each in
day and night, and checks that both danmaku switches share one round check style, that the
input and the send button share a line and the "external" label does not wrap, that the
comment-matching search matches the network video input, and that the matching section
shows platform names and work / episode titles without danmu_api's tags. With --artifacts
it saves the danmaku bar and the library tools of each look (8 images).
For the library's "local | network" switch (#66) it checks in the same four looks that both sides are
offered and each shows only its own content; that a room opens on the side it shows, else on this
device's last choice; that the network side shows the room's network source (resolved by a fixture that
never contacts the page) with its mode, site and "unmatched" mark; and that comment matching works for
it. With --artifacts it saves both sides of each look (8 images).
For subtitle matching (#70) it checks in the same four looks that "subtitle matching" sits below both
library sides (also without external danmaku), that an uploaded GBK subtitle joins the film's list
named with its language and source and is shown, and that its delete button needs "manage"; on a
computer in day, that another member sees a new subtitle at once and keeps their choice, and that a
network source takes uploads that members delete directly. With --artifacts it saves the library of
each look (4 images).
For OpenSubtitles (#73), against the local fake of tests/fake_opensubtitles.py, it checks in the same
four looks that "subtitle matching" searches the shown film by its file hash with its cleaned name and
Chinese + English prefilled, shows the remaining downloads, adds a chosen result to the list and shows it,
and does not download it twice; on a computer in day, a changed keyword and language, another member seeing
the download at once, and the used-up allowance; without the settings the search is hidden and the fake
sees no request. With --artifacts it saves the library with results in each look (4 images).
For the player's danmaku settings (#47) it checks in the same four looks that the player
settings menu has a "danmaku" item whose defaults keep today's look (22px, half screen, 100%,
speed 130), that its two switches and the danmaku bar's switches follow each other, that
choosing a font size, display area, opacity and speed changes the drawn danmaku, the layer
and the engine without pausing the film, that the choices survive a reload, and the English
copy; without external danmaku the menu has no external switch. With --artifacts it saves the
open menu of each look. In English (#61), on a computer and a phone, its "show external danmaku" item
keeps the whole switch inside the menu with an unclipped label; --artifacts saves both menus.
For the fullscreen button it checks that a computer uses element fullscreen by default and, with
the player menu's "webpage fullscreen" switch on, fills the window with danmaku drawn and leaves
on Escape; that an iPhone (simulated by an init script: no element fullscreen, a recording
webkitEnterFullscreen) opens the system player by default, keeps button state and scroll in step
with its begin / end events, and uses webpage fullscreen with the switch on or with image (PGS)
subtitles selected; that the switch survives a reload, and the Chinese and English copy. With
--artifacts it saves both webpage fullscreen pages.
For the Space key it checks on a computer that Space anywhere in the room plays / pauses the film for
the whole room without scrolling, also in element and webpage fullscreen, pauses a playing film that is
still seeking, and does nothing (and does not scroll) before a film is chosen; that a danmaku text box, a focused tab, Shift, a held key, an open
dialog and the lock keep Space; that for a member who is not the host it does what the player's pause
button does (their film pauses, the room does not, and the host's next sync plays it again); and that
Space still scrolls the entrance.
For the subtitle offset (#72) it gives the film two WebVTT subtitles and checks in the same four looks that
the player menu's "subtitle offset" moves the cues of this page by 0.5 s steps and shows the offset, that a
subtitle chosen or added later follows it, that "reset" brings back the file's times, that another member
of the room keeps them, and that a reload or another film starts from 0; and the English copy. With
--artifacts it saves the open offset panel of each look.
"""
import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing, nullcontext
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from aiohttp.test_utils import TestServer
from playwright.async_api import TimeoutError as PlaywrightTimeout, async_playwright, expect

from cinema.danmaku import DanmakuStore
from cinema.external_media import ExternalMedia, Source
from cinema.server import create_app
from cinema.opensubtitles import moviehash
from tests.fake_danmu_api import FakeDanmuApi, anime, comment, episode, match
from tests.fake_opensubtitles import FakeOpenSubtitles, result as subtitle_result

FILM = 'a1b2c3d4-三体 第1集.mp4'
UNMATCHED = 'b2c3d4e5-狂飙 第5集.mp4'  # the fake has no automatic match for it
QQ = 'https://v.qq.com/x/cover/mzc002007knmh3g/i0045u918s5.html'
IQIYI = 'https://www.iqiyi.com/v_27d5ltb7u58.html'
ROOM = 'EXT40'
NICKNAME = '放映员'
# Each kind repeats every half second, so some of each is always on screen while playing.
EXTERNAL = {'scroll': (1, 16711680, '外部滚动红', 'rgb(255, 0, 0)'),
            'top': (5, 65280, '外部顶部绿', 'rgb(0, 255, 0)'),
            'bottom': (4, 3381759, '外部底部蓝', 'rgb(51, 153, 255)')}
UI = {'zh-CN': {'online': '在线', 'library': '片库', 'play': '播放', 'toggle': '外部弹幕', 'label': '显示外部弹幕',
                'match': '弹幕匹配', 'search': '搜索', 'unmatched': '未匹配弹幕', 'clear': '清除'},
      'en-US': {'online': 'online', 'library': 'Library', 'play': 'Play', 'toggle': 'External',
                'label': 'Show external comments', 'match': 'Comment matching', 'search': 'Search',
                'unmatched': 'No comment match', 'clear': 'Clear', 'cleared': 'Cleared the iQIYI match.'}}
VISIBLE = """([layer, prefix]) => [...document.querySelectorAll('#danmakuLayer div:not(:has(div))')]
  .filter(node => node.textContent.startsWith(prefix)).map(node => {
    const box = node.getBoundingClientRect(), stage = document.querySelector('#danmakuLayer').getBoundingClientRect();
    return {text: node.textContent, color: getComputedStyle(node).color,
            top: (box.top - stage.top) / stage.height, bottom: (box.bottom - stage.top) / stage.height};
  })"""


# #52: the layer's height and every drawn danmaku with its rows (px from the layer's top) and look,
# or null until both a member danmaku and an external scrolling one are drawn.
ROWS = """() => {
  const layer = document.querySelector('#danmakuLayer'), stage = layer.getBoundingClientRect();
  const names = ['color', 'textShadow', 'fontSize', 'borderTopStyle', 'borderTopWidth', 'borderTopColor',
                 'borderLeftStyle', 'borderRadius', 'backgroundImage', 'backgroundClip', 'webkitBackgroundClip',
                 'animationName', 'animationIterationCount', 'zIndex'];
  const nodes = [...layer.querySelectorAll('div:not(:has(div))')].filter(node => node.textContent).map(node => {
    const box = node.getBoundingClientRect(), style = getComputedStyle(node);
    return {text: node.textContent, top: box.top - stage.top, bottom: box.bottom - stage.top, height: node.offsetHeight,
            running: node.getAnimations().some(animation => animation.playState === 'running'),
            style: Object.fromEntries(names.map(name => [name, style[name]]))};
  });
  const member = node => /^成员弹幕|：/.test(node.text);
  return nodes.some(member) && nodes.some(node => node.text.startsWith('外部滚动红')) ? {layer: stage.height, nodes} : null;
}"""
EXTERNAL_SHADOW = 'rgb(0, 0, 0) -1px -1px 2px, rgb(0, 0, 0) 1px 1px 2px'


async def member_layers(page, look):
    """#52: member danmaku is boxed in rainbow, still since #85; #60: it is drawn above external danmaku, which
    keeps its colour and outline."""
    drawn = await (await page.wait_for_function(ROWS)).json_value()
    nodes = drawn['nodes']
    members = [node for node in nodes if re.match(r'成员弹幕|.+：', node['text'])]
    external = [node for node in nodes if node['text'].startswith('外部')]
    row = members[0]['height']
    font = float(members[0]['style']['fontSize'][:-2])
    assert font * 1.1 < row < font * 2, (look, row, members[0])
    for node in members:
        style = node['style']
        assert node['height'] == row and style['zIndex'].isdigit() and int(style['zIndex']) > 0, (look, row, node)
        assert (style['borderTopStyle'], style['borderLeftStyle'], style['borderRadius']) == ('solid', 'solid', '0px'), \
            (look, node)
        assert float(style['borderTopWidth'][:-2]) >= 1, (look, node)
        assert 'text' in style['backgroundClip'] + style['webkitBackgroundClip'], (look, node)
        assert style['color'] == 'rgba(0, 0, 0, 0)', (look, node)
        assert 'linear-gradient' in style['backgroundImage'] and style['backgroundImage'].count('rgb') >= 6, (look, node)
        assert style['animationName'] == 'none' and not node['running'], (look, node)
    colours = {text: colour for _, _, text, colour in EXTERNAL.values()}
    for node in external:
        style = node['style']
        assert style['color'] == colours[node['text'].rstrip('0123456789')], (look, node)
        assert (style['textShadow'], style['borderTopStyle'], style['backgroundImage'], style['animationName'],
                style['zIndex']) == (EXTERNAL_SHADOW, 'none', 'none', 'none', 'auto'), (look, node)
    return {'layer': drawn['layer'], 'row': row, 'members': [[node['text'], round(node['top'], 1)] for node in members],
            'external_scroll_tops': sorted(round(node['top'], 1) for node in external
                                           if node['text'].startswith('外部滚动红')),
            'member_style': members[0]['style'], 'external_style': external[0]['style']}


# #85: the engine's frame request, the drawn comments' media times and positions (the page's last frame),
# and the position media time gives each of them in that same frame.
ENGINE_FRAME = """() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => {
  const engine = danmakuEngine, now = video.currentTime;
  done({frame: engine._.requestID, now, duration: engine._.duration,
        comments: engine._.runningList.map(cmt => ({text: cmt.text, time: cmt.time, mode: cmt.mode, x: cmt.x,
          expected: engine._.width - (engine._.width + cmt.width) * (now - cmt.time) / engine._.duration,
          transform: cmt.node.style.transform}))});
})))"""


async def offscreen_pause(browser, server, errors):
    """#85: a phone scrolled away from the player draws no danmaku frames; back on screen every comment
    is in step with the film and none of the members' comments of that moment is missing."""
    page = await open_room(browser, server, errors, room='AWAY', **VIEWPORTS['mobile'])
    await play(page, 'zh-CN')
    await wait_drawn(page, '成员弹幕')
    await page.evaluate("document.querySelector('footer').scrollIntoView()")
    await page.wait_for_function("danmakuEngine._.requestID === 0")
    before = await page.evaluate(ENGINE_FRAME)
    await page.wait_for_timeout(3000)  # longer than a comment takes to cross the phone's stage
    after = await page.evaluate(ENGINE_FRAME)
    assert after['frame'] == 0 and after['now'] - before['now'] > after['duration'], (before['now'], after)
    assert [cmt['transform'] for cmt in after['comments']] == [cmt['transform'] for cmt in before['comments']], \
        'danmaku moved off screen'
    await page.locator('#videoStage').scroll_into_view_if_needed()
    await page.wait_for_function("danmakuEngine._.requestID !== 0")
    back = await page.evaluate(ENGINE_FRAME)
    assert back['frame'] and not await page.evaluate("video.paused"), back
    scrolling = [cmt for cmt in back['comments'] if cmt['mode'] == 'rtl']
    # Within a pixel: media time moves on a little between the engine's frame and this reading.
    assert scrolling and all(abs(cmt['x'] - cmt['expected']) < 1 and
                             abs(float(re.match(r'translate\((-?[\d.]+)px', cmt['transform'])[1]) - cmt['x']) < .01
                             for cmt in scrolling), back
    shown = {cmt['text'] for cmt in back['comments']}
    due = [f'成员弹幕{step}' for step in range(60) if back['now'] - back['duration'] + .1 < step < back['now'] - .4]
    assert due and all(text in shown for text in due), (due, shown)
    await page.context.close()
    return {'paused_for': round(after['now'] - before['now'], 2), 'drawn_on_return': len(back['comments']),
            'members_on_return': due}


def fake_comments():
    rows = []
    for step in range(120):
        time = .3 + step * .5
        for kind, (mode, colour, text, _) in EXTERNAL.items():
            rows.append(comment(time, mode, colour, f'{text}{step}'))
        rows.append(comment(time, 7, 16777215, f'["0.05","0.1","1-1","4.07","定位弹幕{step}"]'))
    return rows


# Every look a room style must hold in; in_every_look runs a check once per look.
VIEWPORTS = {'desktop': {'viewport': {'width': 1440, 'height': 900}},
             'mobile': {'viewport': {'width': 390, 'height': 844}, 'device_scale_factor': 2,
                        'is_mobile': True, 'has_touch': True}}
APPEARANCES = ('day', 'night')
LOOK = """() => {
  const css = (selector, names) => {
    const style = getComputedStyle(document.querySelector(selector));
    return Object.fromEntries(names.map(name => [name, style[name]]));
  };
  const middle = id => { const box = document.getElementById(id).getBoundingClientRect(); return box.top + box.height / 2; };
  const lines = selector => {
    const range = document.createRange();
    range.selectNodeContents(document.querySelector(selector));
    return new Set([...range.getClientRects()].map(box => Math.round(box.top))).size;
  };
  const check = ['width', 'height', 'borderRadius', 'backgroundColor', 'borderTopColor', 'appearance'];
  const field = ['backgroundColor', 'borderTopColor', 'borderTopWidth', 'borderTopStyle', 'borderRadius', 'minHeight'];
  return {
    switches: [css('#danmakuVisible', check), css('#externalDanmakuVisible', check)],
    checked: [document.getElementById('danmakuVisible').checked, document.getElementById('externalDanmakuVisible').checked],
    send_offset: Math.abs(middle('danmakuText') - middle('danmakuSend')),
    label_lines: [lines('#danmakuVisible + span'), lines('#externalDanmakuToggle span')],
    search: [css('#matchKeyword', field), css('#networkUrl', field)],
    button: [css('#matchSearchButton', ['backgroundColor', 'color', 'borderRadius', 'minHeight']),
             css('#networkResolve', ['backgroundColor', 'color', 'borderRadius', 'minHeight'])],
    tile: getComputedStyle(document.querySelector('.glyph-match')).backgroundColor,
    text: document.getElementById('danmakuMatch').innerText
  };
}"""


async def in_every_look(browser, server, errors, check, room='LOOK'):
    """Run `await check(page, look)` on a fresh member page in its own room for each viewport and
    appearance; `look` is e.g. `mobile-night`. Returns {look: result}."""
    results = {}
    for viewport, options in VIEWPORTS.items():
        for appearance in APPEARANCES:
            look = f'{viewport}-{appearance}'
            page = await open_room(browser, server, errors, room=f'{room}{len(results)}', appearance=appearance,
                                   **options)
            results[look] = await check(page, look)
            await page.context.close()
    return results


async def open_room(browser, server, errors, locale='zh-CN', room=ROOM, appearance=None, init_script=None, **options):
    context = await browser.new_context(locale=locale, **options)
    if init_script:
        await context.add_init_script(init_script)
    if appearance:
        await context.add_init_script(f"localStorage.setItem('together-cinema.appearance', '{appearance}')")
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=' + room)))
    if appearance:
        assert await page.evaluate('document.documentElement.dataset.appearance') == appearance
    await expect(page.locator('#connection')).to_contain_text(UI[locale]['online'])
    await page.locator('#roomLabel').click()  # Real audio activation.
    await page.get_by_role('tab', name=UI[locale]['library'], exact=True).click()
    return page


async def play(page, locale, title='三体'):
    await page.locator('#library').get_by_role('button', name=re.compile(title)).click()
    await expect(page.locator('#title')).to_contain_text(title)
    # A play inside the page's post-switch quiet window is not sent, and the room's paused state wins.
    await page.wait_for_function("document.querySelector('#video').readyState >= 1 && Date.now() > suppressUntil")
    await page.mouse.move(0, 0)  # the player shows its controls again on the next hover
    await page.locator('#videoStage').hover()
    if await page.locator('.art-video-player.art-mobile').count():  # Artplayer leaves the phone button unlabelled
        await page.locator('.art-control-playAndPause').click()
    else:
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
            if dict(db.execute('SELECT key,status FROM external_status')) == {FILM: 'matched', UNMATCHED: 'unmatched'}:
                return
        await asyncio.sleep(.1)
    raise AssertionError('the films were not matched')


async def unified_look(page, look, artifacts):
    """#46: the danmaku bar and the comment-matching section match the controls around them."""
    await expect(page.locator('#externalDanmakuToggle')).to_be_visible()
    await page.locator('#library').get_by_role('button', name=re.compile('三体')).click()
    await expect(page.locator('#title')).to_contain_text('三体')
    if artifacts:
        await page.locator('#danmakuForm').screenshot(path=artifacts / f'{look}-form.png')
    await page.locator('#danmakuMatch summary').click()
    await expect(page.locator('#matchList')).to_contain_text('腾讯视频 · 三体(2023) · 三体 第1集')
    await page.locator('#matchSearch').get_by_role('button', name=UI['zh-CN']['search']).click()
    works = page.locator('#matchResults button')
    await expect(works).to_have_count(2)
    await expect(works.filter(has_text='renren')).to_have_text('三体(2023)renren · 30 集')  # unknown: as is
    await works.filter(has_text='腾讯视频').click()
    await expect(page.locator('#matchStatus')).to_have_text('选择《三体(2023)》的一集。')
    await page.locator('#matchResults button').filter(has_text='三体 第1集').click()
    await expect(page.locator('#matchStatus')).to_have_text('已设置腾讯视频的匹配：三体 第1集')
    await expect(page.locator('#matchResults button').first).to_have_text('三体 第1集腾讯视频')
    found = await page.evaluate(LOOK)
    if artifacts:
        await page.locator('#danmakuMatch').screenshot(path=artifacts / f'{look}-tools.png')
    assert found['checked'] == [True, True], found
    assert found['switches'][0] == found['switches'][1], (look, found['switches'])
    assert found['switches'][0]['appearance'] == 'none', (look, found['switches'])
    assert found['send_offset'] < 2, (look, found['send_offset'])
    assert found['label_lines'] == [1, 1], (look, found['label_lines'])
    assert found['search'][0] == found['search'][1], (look, found['search'])
    assert found['button'][0] == found['button'][1], (look, found['button'])
    assert found['tile'] != 'rgba(0, 0, 0, 0)', (look, found['tile'])
    for raw in ('【', 'from tencent', 'tencent'):
        assert raw not in found['text'], (look, raw, found['text'])
    return found


NETWORK_TITLE = '狂飙 第5集 - 示例站'  # the fake has no automatic match for it


class PageMedia(ExternalMedia):
    """#66: resolves any page to one direct MP4 candidate titled `NETWORK_TITLE` that plays the
    smoke's own film at `media`, without contacting the page."""

    def __init__(self):
        super().__init__('http://unused', 'fixture')
        self.media = None

    async def resolve(self, url, mode):
        source_id = secrets.token_hex(12)
        self.sources[source_id] = Source(source_id, {'url': self.media, 'kind': 'mp4', 'title': NETWORK_TITLE},
                                         mode, url)
        return [self.describe(source_id)]


SIDES = ('本地', '网络')
NAV_HIDDEN = '#siteNav{visibility:hidden}'  # the floating navigation would cover a tall capture


async def library_side(page, chosen):
    """#66: both library sides are offered; only the `chosen` one ('本地' or '网络') shows its content."""
    sides = page.get_by_role('tablist', name='片库来源', exact=True)
    for name in SIDES:
        tab = sides.get_by_role('tab', name=name, exact=True)
        await expect(tab).to_be_visible()
        await expect(tab).to_have_attribute('aria-selected', 'true' if name == chosen else 'false')
    content = {'本地': [page.locator('#library'), page.locator('#storage'), page.locator('label:has(#manageLibrary)'),
                      page.locator('details.library-upload summary')],
               '网络': [page.locator('#networkUrl'), page.locator('#networkMode'),
                      page.get_by_role('button', name='解析视频', exact=True)]}
    for name, locators in content.items():
        for locator in locators:
            if name == chosen:
                await expect(locator).to_be_visible()
            else:
                await expect(locator).to_be_hidden()


async def reopen(page):
    """Reload the room page and come back to its library as the host."""
    await page.reload()
    await expect(page.locator('#connection')).to_contain_text(UI['zh-CN']['online'])
    try:
        await page.wait_for_function('isHost()', timeout=3000)
    except PlaywrightTimeout:
        await page.get_by_role('tab', name='成员', exact=True).click()
        await page.locator('#claim').click()
        await page.wait_for_function('isHost()')
    await page.get_by_role('tab', name=UI['zh-CN']['library'], exact=True).click()


async def library_sides(page, look, artifacts):
    """#66: the library's \"local | network\" switch opens on the side the room shows, else on this
    device's last choice; the network side shows the room's network source with its mode, site and
    \"unmatched\" mark, and comment matching works for it."""
    side = "localStorage.getItem('watchLibrarySide')"
    sides = page.get_by_role('tablist', name='片库来源', exact=True)
    await library_side(page, '本地')  # nothing showing and no choice yet
    assert await page.evaluate(side) is None
    await sides.get_by_role('tab', name='网络', exact=True).click()
    await library_side(page, '网络')
    assert await page.evaluate(side) == 'network'
    await reopen(page)
    await library_side(page, '网络')  # nothing showing: this device's last choice

    await page.locator('#networkUrl').fill(f'https://video.example/{look}')
    await page.get_by_role('button', name='解析视频', exact=True).click()
    await page.locator('#networkResults button').first.click()
    await expect(page.locator('#title')).to_contain_text('狂飙')
    shelf = page.locator('#networkShelf')
    await expect(page.locator('#networkShelfTitle')).to_have_text(f'{NETWORK_TITLE} · 直连 · video.example')
    await expect(shelf.get_by_role('button', name='重新解析并播放本房间的网络片源', exact=True)).to_be_visible()
    unmatched = shelf.locator('.danmaku-unmatched')
    # Comment matching works for the network source; clearing its only match marks it unmatched.
    await page.locator('#danmakuMatch summary').click()
    await expect(page.locator('#matchFilm')).to_contain_text(NETWORK_TITLE)
    await page.locator('#matchKeyword').fill('狂飙')
    await page.locator('#matchSearch').get_by_role('button', name=UI['zh-CN']['search']).click()
    await page.locator('#matchResults').get_by_role('button', name=re.compile(r'^狂飙\(2023\)')).click()
    await page.locator('#matchResults button').filter(has_text='狂飙 第5集').click()
    await expect(page.locator('#matchList')).to_contain_text('爱奇艺 · 狂飙(2023) · 狂飙 第5集')
    await expect(unmatched).to_be_hidden()
    await page.locator('#matchList').get_by_role('button', name='清除爱奇艺的匹配', exact=True).click()
    await expect(page.locator('#matchFilm')).to_contain_text('未匹配')
    await expect(unmatched).to_have_text(UI['zh-CN']['unmatched'])
    await expect(page.locator('#danmakuMatch')).to_be_visible()
    found = {'shelf': await page.locator('#networkShelfTitle').inner_text(), 'mark': await unmatched.inner_text()}
    if artifacts:
        await page.locator('#tab-library').screenshot(path=artifacts / f'{look}-library-network.png', style=NAV_HIDDEN)

    # The side the room shows wins over this device's last choice. A second member stays in the room
    # while this page reloads: an empty room releases its network source (see the network library
    # record), and the room would then show nothing.
    viewer = await page.context.browser.new_context()
    await (await viewer.new_page()).goto(page.url)
    await page.wait_for_function('state.online === 2')
    await sides.get_by_role('tab', name='本地', exact=True).click()
    assert await page.evaluate(side) == 'local'
    await reopen(page)
    await library_side(page, '网络')
    await expect(unmatched).to_have_text(UI['zh-CN']['unmatched'])
    await sides.get_by_role('tab', name='本地', exact=True).click()
    await page.locator('#library').get_by_role('button', name=re.compile('三体')).click()
    await expect(page.locator('#title')).to_contain_text('三体')
    await sides.get_by_role('tab', name='网络', exact=True).click()
    await reopen(page)
    await library_side(page, '本地')
    await viewer.close()
    if artifacts:
        await page.locator('#tab-library').screenshot(path=artifacts / f'{look}-library-local.png', style=NAV_HIDDEN)
    return found


# #70: subtitle files a member uploads, GBK and plain UTF-8; each cue covers the film's first minute.
SUBTITLE_GBK = ('1\n00:00:00,000 --> 00:01:00,000\n字幕测试\n'.encode('gbk'))
SUBTITLE_EN = b'1\n00:00:00,000 --> 00:01:00,000\nSubtitle test\n'
# The text of the cues the video shows now.
SHOWN_CUES = """() => [...document.querySelector('#video').textTracks].filter(track => track.mode === 'showing')
  .flatMap(track => [...(track.activeCues || [])].map(cue => cue.text))"""


async def upload_subtitle(page, name, body):
    """Uploads through the picker, whose button and file name are the page's Chinese, not the browser's."""
    await expect(page.locator('#subtitleUpload .file-pick-button')).to_have_text('选择文件')
    await expect(page.locator('#subtitleFileName')).to_have_text('未选择文件')
    await page.locator('#subtitleFile').set_input_files(files={'name': name, 'mimeType': 'text/plain', 'buffer': body})
    await expect(page.locator('#subtitleFileName')).to_have_text(name)
    await page.get_by_role('button', name='上传字幕', exact=True).click()
    await expect(page.locator('#subtitleStatus')).to_have_text(f'已加入字幕列表：{name}')
    await expect(page.locator('#subtitleFileName')).to_have_text('未选择文件')


async def subtitle_matching(page, look, artifacts):
    """#70: "subtitle matching" sits below both library sides beside "comment matching", whatever the
    side; an uploaded GBK subtitle joins the film's list named with its language and source and is
    shown at once. A local film's uploaded subtitle is deleted only with "manage" on. On a computer in
    day it also checks that another member sees the new subtitle at once without losing their choice,
    and that a network source takes uploads and lets members delete them directly."""
    tool = page.locator('#subtitleMatch')
    sides = page.get_by_role('tablist', name='片库来源', exact=True)
    for side in ('网络', '本地'):
        await sides.get_by_role('tab', name=side, exact=True).click()
        await expect(tool.locator('summary')).to_have_text('字幕匹配')
        await expect(tool).to_be_visible()
    await tool.locator('summary').click()
    await expect(page.locator('#subtitleFilm')).to_have_text('先在放映室选一部影片或网络片源。')
    await page.locator('#library').get_by_role('button', name=re.compile('三体')).click()
    await expect(page.locator('#subtitleFilm')).to_have_text('《三体 第1集.mp4》· 0 条字幕')
    if artifacts:  # the picker with a file chosen
        await page.locator('#subtitleFile').set_input_files(
            files={'name': '三体.chs.srt', 'mimeType': 'text/plain', 'buffer': SUBTITLE_GBK})
        await tool.screenshot(path=artifacts / f'{look}-subtitle-picker.png')
        await page.locator('#subtitleUpload').evaluate('form => form.reset()')
    await upload_subtitle(page, '三体.chs.srt', SUBTITLE_GBK)
    entry = page.locator('#subtitleList li').filter(has_text='中文 · 上传 · 三体.chs.srt')
    await expect(entry).to_have_count(1)
    await expect(page.locator('#subtitleFilm')).to_have_text('《三体 第1集.mp4》· 1 条字幕')
    await page.wait_for_function(f'({SHOWN_CUES})().includes("字幕测试")')
    chosen = await page.locator('#subtitleSelect').input_value()
    await expect(entry.get_by_role('button')).to_have_count(0)  # "manage" is off
    await page.locator('#manageLibrary').check()
    await expect(entry.get_by_role('button', name='删除字幕 中文 · 上传 · 三体.chs.srt', exact=True)).to_be_visible()
    found = {'entry': await entry.inner_text(), 'cues': await page.evaluate(SHOWN_CUES),
             'tile': await page.evaluate("getComputedStyle(document.querySelector('.glyph-subtitle')).backgroundColor")}
    assert found['tile'] != 'rgba(0, 0, 0, 0)', (look, found)
    if artifacts:
        await page.locator('#tab-library').screenshot(path=artifacts / f'{look}-subtitle-match.png', style=NAV_HIDDEN)

    if look == 'desktop-day':
        guest = await page.context.browser.new_context()
        other = await guest.new_page()
        await other.goto(page.url)
        await other.wait_for_function(f'({SHOWN_CUES})().includes("字幕测试")')
        await upload_subtitle(page, 'movie.en.srt', SUBTITLE_EN)
        await expect(other.locator('#subtitleSelect option')).to_have_count(3)
        await expect(other.locator('#subtitleSelect')).to_have_value(chosen)  # their choice stays
        assert await other.evaluate(SHOWN_CUES) == ['字幕测试'], ('another member lost their subtitle choice', await other.evaluate(
            "[...document.querySelector('#video').textTracks].map(t => [t.label, t.mode, t.activeCues && [...t.activeCues].map(c => c.text)])"))
        found['other_member'] = await other.locator('#subtitleSelect option').all_inner_texts()
        await entry.get_by_role('button').click()
        await expect(other.locator('#subtitleSelect option')).to_have_count(2)  # the shown one went: the next
        await other.wait_for_function(f'({SHOWN_CUES})().includes("Subtitle test")')
        await guest.close()
    # The film's list is shared by every look: leave it empty for the next one.
    rows = page.locator('#subtitleList li')
    while left := await rows.count():
        await rows.first.get_by_role('button').click()
        await expect(rows).to_have_count(left - 1)

    if look == 'desktop-day':
        await page.locator('#manageLibrary').uncheck()  # a network source's subtitles need no "manage"
        await sides.get_by_role('tab', name='网络', exact=True).click()
        await page.locator('#networkUrl').fill('https://video.example/subtitles')
        await page.get_by_role('button', name='解析视频', exact=True).click()
        await page.locator('#networkResults button').first.click()
        await expect(page.locator('#subtitleFilm')).to_contain_text('0 条字幕')
        await upload_subtitle(page, '狂飙.chs.srt', SUBTITLE_GBK)
        await page.wait_for_function(f'({SHOWN_CUES})().includes("字幕测试")')
        network_entry = page.locator('#subtitleList li').filter(has_text='中文 · 上传 · 狂飙.chs.srt')
        await network_entry.get_by_role('button', name='删除字幕 中文 · 上传 · 狂飙.chs.srt', exact=True).click()
        await expect(page.locator('#subtitleStatus')).to_have_text('已删除字幕：中文 · 上传 · 狂飙.chs.srt')
        await expect(page.locator('#subtitleList li')).to_have_count(0)
        found['network'] = 'uploaded, shown and deleted without "manage"'
    return found


# #73: the fake OpenSubtitles' results for the smoke film, by its file hash and by name.
HASH_RELEASE, NAME_RELEASE, SPARE_RELEASE = 'Three.Body.S01E01.WEB.chs', 'Three.Body.S01E01.en', 'Three.Body.S01E01.cht'


async def subtitle_search(page, look, artifacts, fake):
    """#73: with OpenSubtitles set up, "subtitle matching" searches the shown film by its file hash
    first with its cleaned name and Chinese + English prefilled; a chosen result joins the list as
    `中文 · OpenSubtitles · <release>`, is shown, and the remaining downloads follow; choosing it
    again downloads nothing. On a computer in day it also checks a changed keyword and language, that
    another member sees the download at once, and the used-up allowance."""
    tool = page.locator('#subtitleMatch')
    await tool.locator('summary').click()
    await expect(page.locator('#subtitleSearchPanel')).to_be_hidden()  # no film yet
    await page.locator('#library').get_by_role('button', name=re.compile('三体')).click()
    await expect(page.locator('#subtitleSearchPanel')).to_be_visible()
    await expect(page.locator('#subtitleKeyword')).to_have_value('三体 S01E01')
    await expect(page.locator('#subtitleSearchLang')).to_have_value('en,zh-cn,zh-tw')
    left = fake.remaining
    await expect(page.locator('#subtitleQuota')).to_have_text(f'今日剩余下载次数：{left}')
    downloads = len([r for r in fake.requests if r[0] == '/download'])
    await page.locator('#subtitleSearchButton').click()
    await expect(page.locator('#subtitleSearchStatus')).to_have_text('按影片文件找到 2 条字幕，点选一条下载。')
    assert len([r for r in fake.requests if r[0] == '/download']) == downloads, 'a search downloaded'
    await expect(page.locator('#subtitleList li')).to_have_count(0)  # nothing is chosen for the members
    result = page.locator('#subtitleResults button').filter(has_text=HASH_RELEASE)
    await expect(result).to_contain_text('中文 · 下载 1200 次')
    if look == 'desktop-day':
        guest = await page.context.browser.new_context()
        other = await guest.new_page()
        await other.goto(page.url)
        await expect(other.locator('#subtitleSelect option')).to_have_count(1)  # only "off"
    await result.click()
    name = f'中文 · OpenSubtitles · {HASH_RELEASE}'
    await expect(page.locator('#subtitleSearchStatus')).to_have_text(f'已加入字幕列表：{name}')
    entry = page.locator('#subtitleList li').filter(has_text=name)
    await expect(entry).to_have_count(1)
    await page.wait_for_function(f'({SHOWN_CUES})().includes("哈希字幕")')
    await expect(page.locator('#subtitleQuota')).to_have_text(f'今日剩余下载次数：{left - 1}')
    await expect(result).to_contain_text('中文 · 已在字幕列表')
    found = {'entry': await entry.inner_text(), 'quota': await page.locator('#subtitleQuota').inner_text(),
             'cues': await page.evaluate(SHOWN_CUES)}
    if artifacts:
        await page.locator('#tab-library').screenshot(path=artifacts / f'{look}-subtitle-search.png', style=NAV_HIDDEN)
    await result.click()
    await expect(page.locator('#subtitleSearchStatus')).to_have_text(f'这条字幕已在列表中，没有重复下载：{name}')
    assert len([r for r in fake.requests if r[0] == '/download']) == downloads + 1, 'a result was downloaded twice'

    if look == 'desktop-day':
        await expect(other.locator('#subtitleSelect option')).to_have_count(2)  # live for the other member
        found['other_member'] = await other.locator('#subtitleSelect option').all_inner_texts()
        await guest.close()
        await page.locator('#subtitleKeyword').fill('Three Body')
        await page.locator('#subtitleSearchLang').select_option('en')
        await page.locator('#subtitleSearchButton').click()
        await expect(page.locator('#subtitleSearchStatus')).to_have_text('按名称找到 1 条字幕，点选一条下载。')
        await expect(page.locator('#subtitleResults button')).to_have_text([re.compile(NAME_RELEASE)])
        assert fake.requests[-1][1] == {'languages': 'en', 'query': 'three body'}, fake.requests[-1]
        await page.locator('#subtitleKeyword').fill('三体 S01E01')
        await page.locator('#subtitleSearchLang').select_option('zh-cn,zh-tw')
        await page.locator('#subtitleSearchButton').click()
        spare = page.locator('#subtitleResults button').filter(has_text=SPARE_RELEASE)
        fake.remaining = 0
        await spare.click()
        await expect(page.locator('#subtitleSearchStatus')).to_have_text('字幕未保存：今日额度已用完，可以改用下方的上传字幕。')
        await expect(page.locator('#subtitleQuota')).to_have_text('今日额度已用完，可以改用下方的上传字幕。')
        await expect(page.locator('#subtitleList li')).to_have_count(1)
        await expect(page.locator('#subtitleUpload')).to_be_visible()
        found['quota_out'] = await page.locator('#subtitleQuota').inner_text()
        if artifacts:
            await tool.screenshot(path=artifacts / f'{look}-subtitle-quota-out.png')
        fake.remaining = left - 1
    # The film's list is shared by every look: leave it empty for the next one.
    await page.locator('#manageLibrary').check()
    await entry.get_by_role('button').click()
    await expect(page.locator('#subtitleList li')).to_have_count(0)
    return found


# #47: the player menu's danmaku item; setting names and the copy of its panel.
MENU = {'zh-CN': {'menu': '弹幕', 'labels': ['显示弹幕', '显示外部弹幕', '字号', '显示区域', '不透明度', '滚动速度'],
                  'defaults': ['中', '半屏', '100%', '中'], 'chosen': ['大', '全屏', '50%', '快'],
                  'areas': ['1/4 屏', '半屏', '3/4 屏', '全屏']},
        'en-US': {'menu': 'Timed comments',
                  'labels': ['Show timed comments', 'Show external comments', 'Font size', 'Display area',
                             'Opacity', 'Scroll speed'],
                  'defaults': ['Medium', 'Half screen', '100%', 'Medium'],
                  'areas': ['Quarter screen', 'Half screen', 'Three-quarter screen', 'Full screen']}}
SWITCHES = ('danmakuShow', 'danmakuExternal')
CHOICES = (('danmakuSize', 'large'), ('danmakuArea', 'full'), ('danmakuOpacity', '50'), ('danmakuSpeed', 'fast'))
SETTINGS = """() => {
  const layer = document.querySelector('#danmakuLayer'), stage = document.querySelector('#videoStage');
  const drawn = [...layer.querySelectorAll('div:not(:has(div))')].filter(node => node.textContent).map(node => getComputedStyle(node).fontSize);
  const engine = danmakuEngine;
  return {area: Math.round(layer.offsetHeight / stage.clientHeight * 100) / 100, opacity: getComputedStyle(layer).opacity,
          speed: engine?.speed ?? null, engine_height: engine?._.height ?? null, layer_height: layer.offsetHeight,
          font: engine?.comments[0]?.style.fontSize ?? null, drawn: [...new Set(drawn)],
          menu: ['danmakuShow', 'danmakuExternal'].map(name => watchArt.setting.find(name)?.switch ?? null),
          bar: [document.getElementById('danmakuVisible').checked, document.getElementById('externalDanmakuVisible').checked],
          paused: document.getElementById('video').paused};
}"""
PANEL = '.art-settings .art-setting-panel.art-current'
# Row of the first comment of 20 new engines, each on an empty 400px stage: upstream always took the top row.
SPREAD = """async () => {
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;left:0;top:0;width:400px;height:400px;pointer-events:none';
  document.body.append(box);
  const rows = [];
  for (let step = 0; step < 20; step++) {
    const engine = new DanmakuEngine({container: box, comments: []});
    engine.emit({text: 'spread' + step, style: {fontSize: '20px'}});
    await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    rows.push(engine._.runningList[0]?.y ?? null);
    engine.destroy();
  }
  box.remove();
  return rows;
}"""
# Scrolling comments overflowing a small stage for 3 seconds: [comments emitted, longest record list].
# Upstream drops the records of comments that are gone; a 9aad923 regression kept one per comment.
DENSE = """async () => {
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;left:0;top:0;width:400px;height:100px;pointer-events:none';
  document.body.append(box);
  const engine = new DanmakuEngine({container: box, comments: [], speed: 2000});
  let emitted = 0, longest = 0;
  for (const end = performance.now() + 3000; performance.now() < end;) {
    for (let n = 0; n < 3; n++) engine.emit({text: 'dense' + emitted++, style: {fontSize: '20px'}});
    await new Promise(done => requestAnimationFrame(done));
    longest = Math.max(longest, engine._.space.rtl.length);
  }
  engine.destroy(); box.remove();
  return [emitted, longest];
}"""


# #60: the player's danmaku styles on a fresh engine over the hidden room engine, flooded with 40
# external scrolling comments and 2 member comments at once: every node drawn, with its box in px
# from the layer's top-left and its z-index, and the comments the engine runs. `FLOOD_END` restores.
FLOOD = """async () => {
  danmakuEngine.hide();
  const layer = document.querySelector('#danmakuLayer'), box = document.createElement('div');
  box.style.cssText = 'position:absolute;inset:0';
  layer.append(box);
  const engine = window.floodEngine = new DanmakuEngine({container: box, comments: [], speed: danmakuLook('danmakuSpeed')});
  const red = externalRows.find(row => row.mode === 'scroll');
  for (let n = 0; n < 40; n++) engine.emit(externalComment({...red, text: '外部滚动红' + (1000 + n)}));
  for (let n = 0; n < 2; n++) engine.emit(danmakuComment({name: '铺满', text: '成员弹幕' + n}));
  for (let n = 0; n < 3; n++) await new Promise(done => requestAnimationFrame(done));
  const stage = layer.getBoundingClientRect();
  return {running: engine._.runningList.length, nodes: [...engine._.stage.children].map(node => {
    const at = node.getBoundingClientRect();
    return {text: node.textContent, left: at.left - stage.left, right: at.right - stage.left, top: at.top - stage.top,
            bottom: at.bottom - stage.top, z: getComputedStyle(node).zIndex};
  })};
}"""
FLOOD_END = "() => { floodEngine.destroy(); document.querySelector('#danmakuLayer').lastChild.remove(); danmakuEngine.show(); }"


def crossing(one, other):
    """Whether two drawn boxes overlap by more than a pixel each way."""
    return min(one['right'], other['right']) - max(one['left'], other['left']) > 1 and \
        min(one['bottom'], other['bottom']) - max(one['top'], other['top']) > 1


async def flooded_layer(page, look, artifacts):
    """#60: with no free row, external scrolling danmaku is dropped without a node, so the ones drawn
    fill the layer from its first row and never overlap; member danmaku still shows, above them."""
    flood = await page.evaluate(FLOOD)
    nodes = flood['nodes']
    if artifacts:  # once the flood has scrolled into view
        await page.wait_for_timeout(1000)
        await page.locator('#videoStage').screenshot(path=artifacts / f'{look}-member-danmaku.png')
    await page.evaluate(FLOOD_END)
    external = [node for node in nodes if node['text'].startswith('外部滚动红')]
    members = [node for node in nodes if node['text'].startswith('铺满：')]
    assert len(nodes) == flood['running'] == len(external) + len(members), (look, 'a dropped danmaku kept its node', flood)
    assert 0 < len(external) < 40 and len(members) == 2, (look, len(external), members)
    assert min(node['top'] for node in external) < .5, (look, external)
    overlaps = [(one['text'], other['text']) for n, one in enumerate(external) for other in external[n + 1:]
                if crossing(one, other)]
    assert not overlaps, (look, overlaps)
    under = [(member['text'], node['text']) for member in members for node in external if crossing(member, node)]
    assert under, (look, members, external)
    assert all(member['z'].isdigit() and int(member['z']) > 0 for member in members) and all(node['z'] == 'auto' for node in external), \
        (look, members, external)
    return {'external_drawn': len(external), 'members_over': under}


async def danmaku_menu(page):
    """Opens the player settings at the danmaku panel and returns that panel."""
    panel = page.locator(PANEL)
    if not await page.locator('.art-settings').is_visible():
        await page.mouse.move(0, 0)
        await page.locator('#videoStage').hover()
        await page.locator('.art-control-setting').click()
    if not await panel.locator('[data-name="danmakuShow"]').count():
        await panel.locator('[data-name="roomDanmaku"]').click()
    await expect(panel.locator('[data-name="danmakuShow"]')).to_be_visible()
    return panel


async def item_texts(panel, names, side='left'):
    return [(await panel.locator(f'[data-name="{name}"] .art-setting-item-{side}').inner_text()).strip()
            for name in names]


async def option_texts(page, name):
    """Opens one choice of the danmaku panel, reads its options and goes back."""
    await page.locator(f'{PANEL} [data-name="{name}"]').click()
    texts = await page.locator(PANEL + ' .art-setting-item:not(.art-setting-item-back)').all_inner_texts()
    await page.locator(PANEL + ' .art-setting-item-back').click()
    return [text.strip() for text in texts]


async def danmaku_settings(page, look, artifacts):
    """#47: the danmaku item of the player settings, from defaults through a reload."""
    ui = MENU['zh-CN']
    await play(page, 'zh-CN')
    await wait_drawn(page, '外部滚动红')
    before = await page.evaluate(SETTINGS)
    assert (before['area'], before['opacity'], before['speed'], before['drawn']) == (.52, '1', 130, ['22px']), \
        (look, before)
    # Default half area (a phone's layer is about 100px): external scrolling danmaku spreads over more
    # than one row, and here or over the full area below it reaches the first row.
    half = await member_layers(page, look)
    tops = set(half['external_scroll_tops'])
    for _ in range(20):  # until the first row and two or more rows have held external scrolling danmaku
        if min(tops) < .5 and len(tops) >= 2:
            break
        await page.wait_for_timeout(500)
        tops |= set((await member_layers(page, look))['external_scroll_tops'])
    assert len(tops) >= 2, (look, sorted(tops))
    half['external_scroll_tops'] = sorted(tops)
    flooded = await flooded_layer(page, look, artifacts)  # saves member danmaku over external danmaku
    panel = await danmaku_menu(page)
    await expect(panel.locator('.art-setting-item-back')).to_have_text(ui['menu'])
    assert await item_texts(panel, SWITCHES + tuple(name for name, _ in CHOICES)) == ui['labels'], look
    assert await item_texts(panel, [name for name, _ in CHOICES], 'right') == ui['defaults'], look
    if artifacts:  # after the menu's height transition
        await page.wait_for_function("document.querySelector('.art-settings').getAnimations().length === 0")
        await page.locator('#videoStage').screenshot(path=artifacts / f'{look}-danmaku-menu.png')
    assert await option_texts(page, 'danmakuArea') == ui['areas'], look
    # menu switches → danmaku bar and the shared preferences
    for index, (name, key) in enumerate(zip(SWITCHES, ('watchDanmakuVisible', 'watchExternalDanmakuVisible'))):
        await panel.locator(f'[data-name="{name}"]').click()
        state = await page.evaluate(SETTINGS)
        assert state['bar'][index] is False and state['menu'][index] is False, (look, name, state)
        assert await page.evaluate(f"localStorage.getItem('{key}')") == '0', (look, key)
        await panel.locator(f'[data-name="{name}"]').click()
        state = await page.evaluate(SETTINGS)
        assert state['bar'] == [True, True] and state['menu'] == [True, True], (look, name, state)
    # danmaku bar → menu switches
    for index, selector in enumerate(('#danmakuVisible', '#externalDanmakuVisible')):
        await page.locator(selector).uncheck()
        assert (await page.evaluate(SETTINGS))['menu'][index] is False, (look, selector)
        await page.locator(selector).check()
        assert (await page.evaluate(SETTINGS))['menu'] == [True, True], (look, selector)
    for name, value in CHOICES:
        panel = await danmaku_menu(page)
        await panel.locator(f'[data-name="{name}"]').click()
        await page.locator(f'{PANEL} [data-name="{name}-{value}"]').click()
    panel = await danmaku_menu(page)
    assert await item_texts(panel, [name for name, _ in CHOICES], 'right') == ui['chosen'], look
    await page.wait_for_function("""() => { const sizes = [...document.querySelectorAll('#danmakuLayer div:not(:has(div))')]
        .map(node => getComputedStyle(node).fontSize); return sizes.length && sizes.every(size => size === '28px'); }""")
    after = await page.evaluate(SETTINGS)
    assert (after['area'], after['opacity'], after['speed'], after['font']) == (1, '0.5', 180, '28px'), (look, after)
    assert after['engine_height'] == after['layer_height'], (look, after)
    assert not after['paused'], (look, 'a menu click paused the film')
    # Full area, once the comments placed on the smaller layer have scrolled off.
    await page.wait_for_function("start => document.querySelector('#video').currentTime > start + danmakuEngine._.duration",
                                 arg=await page.evaluate("document.querySelector('#video').currentTime"))
    full = await member_layers(page, look)
    assert full['member_style']['fontSize'] == '28px', (look, full)
    for _ in range(40):  # a full half layer puts member danmaku first, so the full area gets its turn
        if min(tops) < .5:
            break
        await page.wait_for_timeout(500)
        tops |= set((await member_layers(page, look))['external_scroll_tops'])
    assert min(tops) < .5, (look, 'external scrolling danmaku never reached the first row', sorted(tops))
    full['external_scroll_tops'] = sorted(tops)
    rows = await page.evaluate(SPREAD)  # comments spread over the whole display area, not only its top
    assert None not in rows and any(rows) and max(rows) >= 200, (look, rows)
    emitted, longest = await page.evaluate(DENSE)  # a crowded stage keeps reusing its records
    assert emitted > 300 and longest < 60, (look, emitted, longest)
    await page.reload()
    await expect(page.locator('#connection')).to_contain_text(UI['zh-CN']['online'])
    await page.wait_for_function("danmakuEngine?.comments.length > 0")
    reloaded = await page.evaluate(SETTINGS)
    assert (reloaded['area'], reloaded['opacity'], reloaded['speed'], reloaded['font']) == (1, '0.5', 180, '28px'), \
        (look, reloaded)
    assert reloaded['bar'] == [True, True] and reloaded['menu'] == [True, True], (look, reloaded)
    panel = await danmaku_menu(page)
    assert await item_texts(panel, [name for name, _ in CHOICES], 'right') == ui['chosen'], look
    return {'defaults': before, 'chosen': after, 'reloaded': reloaded, 'member_layers': {'half': half, 'full': full},
            'flooded': flooded}


# #61: where a danmaku panel item's label and switch sit, against the settings box that clips them.
ITEM_FIT = """name => {
  const settings = document.querySelector('.art-settings').getBoundingClientRect();
  const item = document.querySelector(`.art-settings .art-setting-panel.art-current [data-name="${name}"]`);
  const text = item.querySelector('.art-setting-item-left-text'), icon = item.querySelector('.art-setting-item-right-icon');
  const box = node => { const r = node.getBoundingClientRect(); return {left: r.left, right: r.right}; };
  return {settings: {left: settings.left, right: settings.right}, text: box(text), icon: box(icon),
          clipped: text.scrollWidth > text.clientWidth, label: text.textContent};
}"""


async def english_external_switch(browser, server, errors, artifacts):
    """#61: in English, on a computer and a phone, the danmaku panel's "show external danmaku" item
    keeps its whole switch inside the menu and its label unclipped beside it."""
    found = {}
    for viewport, options in VIEWPORTS.items():
        page = await open_room(browser, server, errors, 'en-US', room=f'ENSW{len(found)}', **options)
        await play(page, 'en-US')
        panel = await danmaku_menu(page)
        await page.wait_for_function("document.querySelector('.art-settings').getAnimations().length === 0")
        fit = await page.evaluate(ITEM_FIT, 'danmakuExternal')
        assert fit['label'] == MENU['en-US']['labels'][1], (viewport, fit)
        assert fit['settings']['left'] <= fit['icon']['left'] and fit['icon']['right'] <= fit['settings']['right'], \
            (viewport, 'switch cut off', fit)
        assert not fit['clipped'] and fit['text']['right'] <= fit['icon']['left'], (viewport, 'label clipped', fit)
        if artifacts:
            await page.locator('#videoStage').screenshot(path=artifacts / f'{viewport}-en-danmaku-menu.png')
        await expect(panel.locator('[data-name="danmakuExternal"]')).to_be_visible()
        found[viewport] = fit
        await page.context.close()
    return found


# The player menu's "webpage fullscreen" switch: off sends the fullscreen button to the device's own
# fullscreen, on keeps the player in the page with danmaku on every device.
FULLSCREEN = {'zh-CN': {'switch': '网页全屏', 'enter': '全屏', 'exit': '退出全屏'},
              'en-US': {'switch': 'Webpage fullscreen', 'enter': 'Fullscreen', 'exit': 'Exit fullscreen'}}
# Records element fullscreen requests on a computer, which still go through.
ELEMENT_SPY = """window.elementFullscreen = [];
const requestFullscreen = Element.prototype.requestFullscreen;
Element.prototype.requestFullscreen = function (...args) { elementFullscreen.push(this.id); return requestFullscreen.apply(this, args); };"""
# iPhone Safari: no element fullscreen, only the video's own system player.
IPHONE = """delete Element.prototype.requestFullscreen; delete Element.prototype.webkitRequestFullscreen;
for (const name of ['fullscreenEnabled', 'webkitFullscreenEnabled'])
  Object.defineProperty(Document.prototype, name, {configurable: true, get() { return false; }});
window.systemFullscreen = [];
HTMLVideoElement.prototype.webkitEnterFullscreen = function () {
  systemFullscreen.push(this.id); this.dispatchEvent(new Event('webkitbeginfullscreen')); };
HTMLVideoElement.prototype.webkitExitFullscreen = function () { this.dispatchEvent(new Event('webkitendfullscreen')); };"""
VIEWPORT_STATE = """() => {
  const stage = document.querySelector('#videoStage'), button = document.querySelector('#videoFullscreen');
  const box = stage.getBoundingClientRect(), layer = document.querySelector('#danmakuLayer').getBoundingClientRect();
  return {web: stage.classList.contains('web-fullscreen'), active: stage.classList.contains('is-fullscreen'),
          element: document.fullscreenElement?.id ?? null, pressed: button.getAttribute('aria-pressed'),
          label: button.textContent, fills: box.width === innerWidth && box.height === innerHeight,
          layer: layer.width > 0 && layer.height > 0, scroll: scrollY,
          requests: window.elementFullscreen ?? null, system: window.systemFullscreen ?? null,
          saved: localStorage.getItem('watchWebFullscreen'), menu: watchArt.setting.find('webFullscreen')?.switch ?? null};
}"""


async def fullscreen_button(page):
    await page.mouse.move(0, 0)
    await page.locator('#videoStage').hover()
    await page.locator('#videoFullscreen').click()


async def web_fullscreen_switch(page, locale):
    """Flips the player menu's webpage fullscreen switch and checks its copy."""
    await page.mouse.move(0, 0)
    await page.locator('#videoStage').hover()
    await page.locator('.art-control-setting').click()
    item = page.locator('.art-settings .art-setting-panel.art-current [data-name="webFullscreen"]')
    await expect(item.locator('.art-setting-item-left')).to_have_text(FULLSCREEN[locale]['switch'])
    await item.click()
    await page.locator('.art-control-setting').click()


async def fullscreen_choice(browser, server, errors, data, artifacts):
    evidence = {}
    # Computer: element fullscreen by default; the switch keeps the player in the page.
    page = await open_room(browser, server, errors, room='FULL1', init_script=ELEMENT_SPY,
                           viewport={'width': 1440, 'height': 900})
    await play(page, 'zh-CN')
    await wait_drawn(page, '外部滚动红')
    await fullscreen_button(page)
    await page.wait_for_function("document.fullscreenElement?.id === 'videoStage'")
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['requests'], state['web'], state['pressed'], state['label'], state['menu']) == \
        (['videoStage'], False, 'true', FULLSCREEN['zh-CN']['exit'], False), state
    await fullscreen_button(page)
    await page.wait_for_function("!document.fullscreenElement")
    await web_fullscreen_switch(page, 'zh-CN')
    await fullscreen_button(page)
    await wait_drawn(page, '外部滚动红')
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['requests'], state['web'], state['active'], state['element'], state['fills'], state['layer'],
            state['pressed'], state['saved'], state['menu']) == \
        (['videoStage'], True, True, None, True, True, 'true', '1', True), state
    evidence['desktop_web'] = state
    if artifacts:
        await page.screenshot(path=artifacts / 'desktop-web-fullscreen.png')
    await page.keyboard.press('Escape')
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['web'], state['active'], state['pressed'], state['label']) == \
        (False, False, 'false', FULLSCREEN['zh-CN']['enter']), state
    await page.reload()
    await expect(page.locator('#connection')).to_contain_text(UI['zh-CN']['online'])
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['saved'], state['menu']) == ('1', True), state
    await page.context.close()

    # iPhone: the system player by default, without danmaku; the switch brings back the page's.
    iphone = {'viewport': {'width': 844, 'height': 390}, 'device_scale_factor': 3, 'is_mobile': True,
              'has_touch': True, 'init_script': IPHONE}
    page = await open_room(browser, server, errors, room='FULL2', **iphone)
    await play(page, 'zh-CN')
    await wait_drawn(page, '外部滚动红')
    await page.mouse.move(0, 0)
    await page.locator('#videoStage').hover()  # scrolls the player into view before the scroll is read
    scroll = await page.evaluate('scrollY')
    assert scroll > 0, scroll
    await page.locator('#videoFullscreen').click()
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['system'], state['web'], state['active'], state['pressed'], state['label']) == \
        (['video'], False, True, 'true', FULLSCREEN['zh-CN']['exit']), state
    await page.evaluate('scrollTo(0, 0)')  # the page moves under the system player
    await page.evaluate("document.querySelector('#video').webkitExitFullscreen()")
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['active'], state['pressed'], state['label'], state['scroll']) == \
        (False, 'false', FULLSCREEN['zh-CN']['enter'], scroll), (state, scroll)
    assert not await page.evaluate("document.querySelector('#video').paused"), 'system fullscreen paused the film'
    await web_fullscreen_switch(page, 'zh-CN')
    await fullscreen_button(page)
    await wait_drawn(page, '外部滚动红')
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['system'], state['web'], state['fills'], state['layer'], state['pressed']) == \
        (['video'], True, True, True, 'true'), state
    evidence['iphone_web'] = state
    if artifacts:
        await page.screenshot(path=artifacts / 'iphone-web-fullscreen.png')
    await fullscreen_button(page)
    assert not (await page.evaluate(VIEWPORT_STATE))['web']
    await page.reload()
    await expect(page.locator('#connection')).to_contain_text(UI['zh-CN']['online'])
    assert (await page.evaluate(VIEWPORT_STATE))['menu'] is True
    await page.context.close()

    # iPhone with image (PGS) subtitles: the system player cannot draw them, so the page keeps the player.
    folder = data / 'subtitles' / FILM
    folder.mkdir(parents=True, exist_ok=True)  # subtitle_matching (#70) leaves the film an empty list
    (folder / 'tracks.json').write_text(json.dumps(
        {'tracks': [{'id': '2', 'format': 'pgs', 'label': '原简中', 'lang': 'zh', 'default': True}],
         'unsupported_count': 0}))
    shutil.copy(Path(__file__).parents[1] / 'tests' / 'fixtures' / 'test.sup', folder / '2.sup')
    page = await open_room(browser, server, errors, room='FULL3', **iphone)
    await play(page, 'zh-CN')
    await expect(page.locator('#subtitleSelect')).to_have_value('2')
    await page.wait_for_function("document.querySelector('#video').controlsList.contains('nofullscreen')")
    await fullscreen_button(page)
    state = await page.evaluate(VIEWPORT_STATE)
    assert (state['system'], state['web'], state['pressed'], state['menu']) == ([], True, 'true', False), state
    evidence['iphone_pgs'] = state
    shutil.rmtree(folder)
    await page.context.close()

    # English copy of the switch and the button.
    page = await open_room(browser, server, errors, 'en-US', room='FULL4', **iphone)
    await play(page, 'en-US')
    await web_fullscreen_switch(page, 'en-US')
    await fullscreen_button(page)
    await expect(page.locator('#videoFullscreen')).to_have_text(FULLSCREEN['en-US']['exit'])
    await page.context.close()
    return evidence


PAUSED = "document.querySelector('#video').paused"


async def space_toggles(page, expected_paused):
    """Presses Space once and checks the film's paused state and that the page did not scroll."""
    scroll = await page.evaluate('scrollY')
    await page.keyboard.press('Space')
    await page.wait_for_function(f'{PAUSED} === {json.dumps(expected_paused)}')
    assert await page.evaluate('scrollY') == scroll, 'Space scrolled the room'


async def space_key(browser, server, errors):
    """Space plays / pauses the film anywhere in the room, as the player's button does, without
    scrolling; typing, focused controls, modifiers, IME, an open dialog, a held key and the lock keep
    today's behaviour."""
    host = await open_room(browser, server, errors, room='SPACE', viewport={'width': 1440, 'height': 900})
    blur = "document.activeElement?.blur()"
    # No film chosen yet: nothing happens and the room does not scroll.
    assert await page_height(host) > 0, 'the room must be taller than the window to show scrolling'
    await host.evaluate(blur)
    await host.evaluate('scrollTo(0, 0)')
    await host.keyboard.press('Space')
    await host.wait_for_timeout(300)
    assert await host.evaluate('scrollY') == 0, 'Space scrolled the room before a film was chosen'
    assert await host.evaluate(PAUSED), 'Space played without a film'

    await play(host, 'zh-CN')
    guest = await open_room(browser, server, errors, room='SPACE', viewport={'width': 1440, 'height': 900})
    await guest.wait_for_function(f'!{PAUSED}')
    await host.evaluate(blur)
    await host.evaluate('scrollTo(0, 0)')
    await space_toggles(host, True)  # focus on the page
    await guest.wait_for_function(PAUSED)  # sent to the room like the player's pause button
    await space_toggles(host, False)
    await guest.wait_for_function(f'!{PAUSED}')
    await host.evaluate("document.querySelector('#videoStage').focus()")
    await space_toggles(host, True)  # focus on the picture
    await space_toggles(host, False)

    # A playing film that is still seeking or buffering (as after a guest's resync) pauses too.
    assert await host.evaluate("""() => { const v = document.querySelector('#video'); v.currentTime += 5;
      const seeking = !v.paused && v.readyState < 3;
      document.body.dispatchEvent(new KeyboardEvent('keydown', {key: ' ', bubbles: true, cancelable: true}));
      return seeking; }"""), 'the film was not seeking when Space was pressed'
    await host.wait_for_function(PAUSED)
    await host.wait_for_timeout(300)
    assert await host.evaluate(PAUSED), 'Space during a seek did not keep the film paused'
    await space_toggles(host, False)

    # A held Space toggles once; with a modifier it does nothing.
    await host.keyboard.down('Space')
    await host.keyboard.down('Space')
    await host.keyboard.down('Space')
    await host.keyboard.up('Space')
    await host.wait_for_timeout(300)
    assert await host.evaluate(PAUSED), 'a held Space toggled more than once'
    await space_toggles(host, False)
    await host.keyboard.press('Shift+Space')
    await host.wait_for_timeout(300)
    assert not await host.evaluate(PAUSED), 'Shift+Space toggled the film'

    # Typing a danmaku keeps the space; a focused button keeps its own Space.
    text = host.get_by_role('textbox', name='弹幕内容', exact=True)
    await text.fill('空格')
    await text.press('Space')
    await expect(text).to_have_value('空格 ')
    members = host.get_by_role('tab', name='成员', exact=True)
    await members.focus()
    await host.keyboard.press('Space')
    await expect(members).to_have_attribute('aria-selected', 'true')
    await host.wait_for_timeout(300)
    assert not await host.evaluate(PAUSED), 'Space in a text box or on a button toggled the film'

    # An open dialog keeps Space.
    await host.locator('#openRoom').click()
    await expect(host.locator('#roomDialog')).to_be_visible()
    await host.evaluate(blur)
    await host.keyboard.press('Space')
    await host.wait_for_timeout(300)
    assert not await host.evaluate(PAUSED), 'Space toggled the film under an open dialog'
    await host.keyboard.press('Escape')
    await expect(host.locator('#roomDialog')).to_be_hidden()

    # The lock keeps the film as it is.
    await host.evaluate('watchArt.isLock = true')
    await host.evaluate(blur)
    await host.keyboard.press('Space')
    await host.wait_for_timeout(300)
    assert not await host.evaluate(PAUSED), 'Space toggled the film while the player was locked'
    await host.evaluate('watchArt.isLock = false')

    # Fullscreen: the element and the webpage fullscreen.
    await fullscreen_button(host)
    await host.wait_for_function("document.fullscreenElement?.id === 'videoStage'")
    await space_toggles(host, True)
    await space_toggles(host, False)
    await fullscreen_button(host)
    await host.wait_for_function('!document.fullscreenElement')
    await web_fullscreen_switch(host, 'zh-CN')
    await fullscreen_button(host)
    await host.wait_for_function("document.querySelector('#videoStage').classList.contains('web-fullscreen')")
    await space_toggles(host, True)
    await space_toggles(host, False)
    await host.keyboard.press('Escape')

    # A member who is not the host: Space does what the player's button does for them. Their own film
    # pauses, nothing is sent, and the host's next sync (every 2 s) plays it again.
    async def guest_pause(press):
        await guest.bring_to_front()
        # The host's next sync can play the film again before a poll sees it paused, so wait for the
        # pause event rather than for a paused film.
        await guest.evaluate("""() => { window.guestPaused = false;
          document.querySelector('#video').addEventListener('pause', () => { guestPaused = true; }, {once: true}); }""")
        await press()
        await guest.wait_for_function('guestPaused')
        await host.wait_for_timeout(300)
        assert not await host.evaluate(PAUSED), 'a member who is not the host paused the room'
        await guest.wait_for_function(f'!{PAUSED}', timeout=5000)

    async def click_pause():
        await guest.mouse.move(0, 0)
        await guest.locator('#videoStage').hover()
        await guest.get_by_label('暂停', exact=True).click()

    async def space_pause():
        await guest.evaluate(blur)
        await guest.keyboard.press('Space')

    await guest_pause(click_pause)
    await guest_pause(space_pause)
    await guest.context.close()
    await host.context.close()

    # Outside the room (the entrance) Space still scrolls the page.
    context = await browser.new_context(locale='zh-CN', viewport={'width': 1440, 'height': 900})
    page = await context.new_page()
    await page.goto(str(server.make_url('/')))
    await page.evaluate(blur)
    await page.keyboard.press('Space')
    await page.wait_for_function('scrollY > 0')
    await context.close()
    return {'host': 'toggles without scrolling', 'guest': 'same as the pause button: local pause, resynced by the host'}


# #72: a film's two text subtitles, written for the subtitle offset check only.
SUBTITLED = {'tracks': [{'id': '1', 'label': '中文', 'lang': 'zh', 'default': True, 'format': 'vtt'},
                        {'id': '2', 'label': 'English', 'lang': 'en', 'format': 'vtt'}], 'unsupported_count': 0}
SUBTITLE_FILES = {'1.vtt': 'WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n第一句\n\n00:00:05.000 --> 00:00:08.000\n第二句\n',
                  '2.vtt': 'WEBVTT\n\n00:00:02.000 --> 00:00:04.000\nfirst line\n'}
# Their names, as the list (#70) gives them with their source, and a subtitle a member uploads later.
ZH, EN, ADDED = '内嵌 · 中文', '内嵌 · English', '中文 · 上传 · 补充.chs.srt'
SUBTITLE_ADDED = '1\n00:00:02,000 --> 00:00:04,000\n补充一句\n'.encode('gbk')
OFFSET_MENU = {'zh-CN': {'item': '字幕偏移', 'steps': ['提前 0.5 秒', '推后 0.5 秒', '归零'], 'unit': '秒'},
               'en-US': {'item': 'Subtitle offset', 'steps': ['Earlier by 0.5 s', 'Later by 0.5 s', 'Reset'], 'unit': 's'}}
OFFSET_STEPS = ('subtitleOffsetEarlier', 'subtitleOffsetLater', 'subtitleOffsetReset')
# Every text track of the film: its label, mode, cue times and the text of its cues on screen.
CUES = """() => [...document.querySelector('#video').textTracks].map(track => ({label: track.label, mode: track.mode,
  cues: track.cues && [...track.cues].map(cue => [Math.round(cue.startTime * 100) / 100, Math.round(cue.endTime * 100) / 100]),
  active: track.activeCues && [...track.activeCues].map(cue => cue.text)}))"""


def write_subtitles(data):
    folder = data / 'subtitles' / FILM
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'tracks.json').write_text(json.dumps(SUBTITLED))
    for name, text in SUBTITLE_FILES.items():
        (folder / name).write_text(text)
    return folder


async def cues_become(page, label, expected):
    """Waits until the text track `label` has loaded with the cue times `expected`: a track that loads
    or is chosen later moves on its load event, just after its cues appear."""
    try:
        await page.wait_for_function("""([label, expected]) => {
          const track = [...document.querySelector('#video').textTracks].find(t => t.label === label);
          return JSON.stringify(track?.cues && [...track.cues].map(cue => [Math.round(cue.startTime * 100) / 100,
            Math.round(cue.endTime * 100) / 100])) === JSON.stringify(expected); }""", arg=[label, expected], timeout=5000)
    except PlaywrightTimeout:
        raise AssertionError((label, expected, await page.evaluate(CUES))) from None


async def subtitle_offset_menu(page):
    """Opens the player settings at the subtitle offset panel and returns that panel."""
    panel = page.locator(PANEL)
    if not await page.locator('.art-settings').is_visible():
        await page.mouse.move(0, 0)
        await page.locator('#videoStage').hover()
        await page.locator('.art-control-setting').click()
    if not await panel.locator('[data-name="subtitleOffsetReset"]').count():
        if await panel.locator('.art-setting-item-back').count():
            await panel.locator('.art-setting-item-back').click()
        await panel.locator('[data-name="subtitleOffset"]').click()
    await expect(panel.locator('[data-name="subtitleOffsetReset"]')).to_be_visible()
    return panel


async def offset_menu_stays(page, look):
    """The open subtitle offset panel stays open when the player re-applies its aspect ratio (a window
    resize, a phone turning, a film's metadata loading) and when the subtitle list is rebuilt."""
    reset = page.locator(PANEL).locator('[data-name="subtitleOffsetReset"]')
    reapplied = await page.evaluate_handle("({done: new Promise(resolve => watchArt.once('aspectRatio', resolve))})")
    size = page.viewport_size
    await page.set_viewport_size({**size, 'height': size['height'] - 40})
    await page.evaluate('waiting => waiting.done', reapplied)
    await page.set_viewport_size(size)
    await expect(reset, look).to_be_visible()
    await pick_subtitle(page, await page.evaluate("document.querySelector('#subtitleSelect').selectedOptions[0].text"))
    await expect(reset, look).to_be_visible()


async def offset_shown(page):
    """The offset the open panel shows, and the one its menu item shows."""
    panel = await subtitle_offset_menu(page)
    shown = (await panel.locator('[data-name="subtitleOffsetReset"] .art-setting-item-right').inner_text()).strip()
    item = await page.evaluate("watchArt.setting.find('subtitleOffset').$tooltip.textContent")
    return shown, item


async def choose_film(page, title):
    await page.get_by_role('tab', name=UI['zh-CN']['library'], exact=True).click()
    await page.locator('#library').get_by_role('button', name=re.compile(title)).click()
    await expect(page.locator('#title')).to_contain_text(title)


async def pick_subtitle(page, label):
    """Chooses the subtitle `label` the way the player menu's subtitle item does."""
    await page.evaluate("""label => { const select = document.querySelector('#subtitleSelect');
      select.value = [...select.options].find(option => option.text === label).value; select.dispatchEvent(new Event('change')); }""",
                        label)


async def subtitle_offset(page, look, browser, server, errors, artifacts):
    """#72: the player menu's subtitle offset moves every text subtitle of this page by 0.5 s steps,
    also subtitles that load or a member uploads later, resets to the file's times, leaves another member
    alone, and is back to 0 after a reload or another film."""
    ui = OFFSET_MENU['zh-CN']
    zero = f'0.0 {ui["unit"]}'
    await choose_film(page, '三体')
    base = {ZH: [[1, 3], [5, 8]], EN: [[2, 4]], ADDED: [[2, 4]]}
    await cues_become(page, ZH, base[ZH])
    panel = await subtitle_offset_menu(page)
    await expect(panel.locator('.art-setting-item-back')).to_have_text(ui['item'])
    assert [(await panel.locator(f'[data-name="{name}"] .art-setting-item-left').inner_text()).strip()
            for name in OFFSET_STEPS] == ui['steps'], look
    await offset_menu_stays(page, look)
    assert await offset_shown(page) == (zero, zero), look
    for _ in range(3):
        await panel.locator('[data-name="subtitleOffsetLater"]').click()
    later = f'+1.5 {ui["unit"]}'
    assert await offset_shown(page) == (later, later), look
    await cues_become(page, ZH, [[2.5, 4.5], [6.5, 9.5]])
    # Shown later: at 4.2 s the first line is on screen, which the file ends at 3 s.
    await page.evaluate("document.querySelector('#video').currentTime = 4.2")
    await page.wait_for_function("[...document.querySelector('#video').textTracks].find(t => t.label === '内嵌 · 中文').activeCues?.[0]?.text === '第一句'")
    if artifacts:  # after the menu's height transition
        await page.wait_for_function("document.querySelector('.art-settings').getAnimations().length === 0")
        await page.locator('#videoStage').screenshot(path=artifacts / f'{look}-subtitle-offset.png', style=NAV_HIDDEN)
    for _ in range(5):
        await panel.locator('[data-name="subtitleOffsetEarlier"]').click()
    earlier = f'−1.0 {ui["unit"]}'
    assert await offset_shown(page) == (earlier, earlier), look
    await cues_become(page, ZH, [[0, 2], [4, 7]])
    await page.wait_for_function("[...document.querySelector('#video').textTracks].find(t => t.label === '内嵌 · 中文').activeCues?.[0]?.text === '第二句'")
    # Another track, loaded only once chosen, and a subtitle uploaded after that follow the offset too:
    # the upload joins in Chinese, which Chrome shows by itself until this page restores the choice.
    await pick_subtitle(page, EN)
    await cues_become(page, EN, [[1, 3]])
    english = await page.locator('#subtitleSelect').input_value()
    await page.locator('#subtitleMatch').evaluate('details => { details.open = true }')
    await upload_subtitle(page, '补充.chs.srt', SUBTITLE_ADDED)
    await expect(page.locator('#subtitleSelect option')).to_have_count(4)
    await expect(page.locator('#subtitleSelect')).to_have_value(english)
    await page.wait_for_function(f"""({CUES})().filter(track => track.mode === 'showing')
      .map(track => track.label).join() === {json.dumps(EN)}""")
    await pick_subtitle(page, ADDED)
    await cues_become(page, ADDED, [[1, 3]])
    panel = await subtitle_offset_menu(page)
    await panel.locator('[data-name="subtitleOffsetReset"]').click()
    assert await offset_shown(page) == (zero, zero), look
    await cues_become(page, ADDED, base[ADDED])
    # The English track, moved while shown and switched off since, has the file's times when shown again.
    await pick_subtitle(page, EN)
    await cues_become(page, EN, base[EN])
    await page.evaluate("""label => fetch('/api/subtitles/' + encodeURIComponent(selected) + '/' +
      [...document.querySelectorAll('#video track')].find(t => t.label === label).dataset.id, {method: 'DELETE'})""", ADDED)
    await expect(page.locator('#subtitleSelect option')).to_have_count(3)
    await pick_subtitle(page, ZH)
    await cues_become(page, ZH, base[ZH])

    # Another member of the room keeps the file's times.
    await (await subtitle_offset_menu(page)).locator('[data-name="subtitleOffsetLater"]').click()
    await cues_become(page, ZH, [[1.5, 3.5], [5.5, 8.5]])
    guest = await open_room(browser, server, errors, room=re.search(r'room=(\w+)', page.url)[1])
    await expect(guest.locator('#title')).to_contain_text('三体')
    await cues_become(guest, ZH, base[ZH])
    assert await offset_shown(guest) == (zero, zero), look
    await cues_become(page, ZH, [[1.5, 3.5], [5.5, 8.5]])
    await guest.context.close()

    # A reload and another film start from 0.
    await reopen(page)
    await cues_become(page, ZH, base[ZH])
    assert await offset_shown(page) == (zero, zero), look
    await (await subtitle_offset_menu(page)).locator('[data-name="subtitleOffsetLater"]').click()
    await choose_film(page, '狂飙')
    assert await offset_shown(page) == (zero, zero), look
    await (await subtitle_offset_menu(page)).locator('[data-name="subtitleOffsetLater"]').click()
    await choose_film(page, '三体')
    await cues_become(page, ZH, base[ZH])
    assert await offset_shown(page) == (zero, zero), look
    return {'base': base, 'later_1_5': [[2.5, 4.5], [6.5, 9.5]], 'earlier_1_0': [[0, 2], [4, 7]],
            'english_earlier_1_0': [[1, 3]], 'other_member': base[ZH], 'after_reload_and_film': base[ZH]}


async def subtitle_offset_english(browser, server, errors):
    """#72: the subtitle offset's English copy."""
    ui = OFFSET_MENU['en-US']
    page = await open_room(browser, server, errors, 'en-US', room='SUBEN')
    await page.locator('#library').get_by_role('button', name=re.compile('三体')).click()
    panel = await subtitle_offset_menu(page)
    await expect(panel.locator('.art-setting-item-back')).to_have_text(ui['item'])
    steps = [(await panel.locator(f'[data-name="{name}"] .art-setting-item-left').inner_text()).strip()
             for name in OFFSET_STEPS]
    assert steps == ui['steps'], steps
    await panel.locator('[data-name="subtitleOffsetEarlier"]').click()
    shown = await offset_shown(page)
    assert shown == (f'−0.5 {ui["unit"]}',) * 2, shown
    await page.context.close()
    return {'item': ui['item'], 'steps': steps, 'shown': shown[0]}


async def page_height(page):
    return await page.evaluate('document.scrollingElement.scrollHeight - innerHeight')


def unmatched_mark(page, title):
    return page.locator('#library .movie-row').filter(has_text=title).locator('.danmaku-unmatched')


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-external-danmaku-') as directory:
        root = Path(directory)
        danmu = FakeDanmuApi()
        danmu.matches = {'三体 S01E01': match('三体', QQ)}
        danmu.comments = {QQ: fake_comments(), IQIYI: [comment(.3 + step * .5, 1, 16776960, f'手动匹配{step}')
                                                        for step in range(120)]}
        danmu.animes = {'狂飙': [anime(7001, '狂飙', 'iqiyi', count=39)],
                        '三体': [anime(7002, '三体', 'tencent', count=30), anime(7003, '三体', 'renren', count=30)]}
        danmu.episodes = {7001: [episode(10005, '【qiyi】 狂飙 第5集', 5, IQIYI),
                                 episode(10006, '【renren】 狂飙 第6集', 6, '41837-296930')],
                          7002: [episode(10011, '【qq】 三体 第1集', 1, QQ), episode(10012, '【qq】 三体 第2集', 2, QQ + '?x=2')]}
        evidence, errors = {}, []
        subtitle_site = FakeOpenSubtitles()
        subtitle_site.by_query = {'three body': [subtitle_result(7302, NAME_RELEASE, 'en', text='Name subtitle')]}
        async with TestServer(danmu.app, host='127.0.0.1') as danmu_server, async_playwright() as playwright, \
                TestServer(subtitle_site.app, host='127.0.0.1') as subtitle_server:
            apps, network = {}, PageMedia()
            for name, url in (('enabled', danmu.base_url(danmu_server)), ('disabled', '')):
                data = root / name
                # #73: OpenSubtitles only with external danmaku, so the disabled app shows neither.
                settings = subtitle_site.environ(subtitle_server) if url else {}
                with mock.patch.dict(os.environ, {'WATCH_DANMU_API_URL': url, **settings}), \
                        (mock.patch('cinema.server.ExternalMedia', return_value=network) if url else nullcontext()):
                    apps[name] = create_app(data, 'external-danmaku-smoke-secret', secure=False)
                subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=10',
                                '-t', '60', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                                str(data / 'media' / FILM)], check=True, capture_output=True)
                if name == 'enabled':
                    shutil.copy(data / 'media' / FILM, data / 'media' / UNMATCHED)
                    subtitle_site.by_hash = {moviehash(data / 'media' / FILM): [
                        subtitle_result(7301, HASH_RELEASE, 'zh-cn', text='哈希字幕', hash_match=True),
                        subtitle_result(7303, SPARE_RELEASE, 'zh-tw', text='繁体字幕', hash_match=True)]}
                members = DanmakuStore(data)
                for step in range(60):
                    members.add(FILM, f'成员弹幕{step}', .2 + step, ROOM)
                    members.add(FILM, f'成员弹幕{step}', .2 + step, 'AWAY')
                    for look in range(len(VIEWPORTS) * len(APPEARANCES)):  # the rooms of danmaku_settings
                        members.add(FILM, f'成员弹幕{step}', .2 + step, f'DMSET{look}')
            browser = await playwright.chromium.launch(channel='chrome')
            try:
                async with TestServer(apps['enabled'], host='127.0.0.1') as server:
                    page = await open_room(browser, server, errors,
                                           init_script=f"localStorage.setItem('watchNickname', '{NICKNAME}')")
                    toggle = page.locator('#externalDanmakuToggle')
                    await expect(toggle).to_be_visible()
                    await expect(toggle).to_have_text(UI['zh-CN']['toggle'])
                    await expect(page.get_by_label(UI['zh-CN']['label'], exact=True)).to_be_checked()
                    await matched(root / 'enabled')

                    if args.artifacts:
                        args.artifacts.mkdir(parents=True, exist_ok=True)
                    network.media = str(server.make_url('/media/' + quote(FILM)))
                    evidence['library_sides'] = await in_every_look(
                        browser, server, errors, lambda look_page, look: library_sides(look_page, look, args.artifacts),
                        room='SIDE')
                    evidence['subtitle_matching'] = await in_every_look(
                        browser, server, errors, lambda look_page, look: subtitle_matching(look_page, look, args.artifacts),
                        room='SUBM')
                    evidence['subtitle_search'] = await in_every_look(
                        browser, server, errors,
                        lambda look_page, look: subtitle_search(look_page, look, args.artifacts, subtitle_site),
                        room='SUBS')
                    evidence['english_external_switch'] = await english_external_switch(browser, server, errors,
                                                                                        args.artifacts)
                    evidence['space_key'] = await space_key(browser, server, errors)
                    evidence['offscreen_pause'] = await offscreen_pause(browser, server, errors)
                    evidence['fullscreen'] = await fullscreen_choice(browser, server, errors, root / 'enabled',
                                                                     args.artifacts)
                    looks = await in_every_look(browser, server, errors,
                                                lambda look_page, look: unified_look(look_page, look, args.artifacts))
                    for viewport in VIEWPORTS:  # the matching glyph has its own tile in day and in night
                        assert looks[f'{viewport}-day']['tile'] != looks[f'{viewport}-night']['tile'], looks
                    evidence['look'] = {look: {key: value for key, value in found.items() if key != 'text'}
                                        for look, found in looks.items()}
                    evidence['danmaku_settings'] = await in_every_look(
                        browser, server, errors,
                        lambda look_page, look: danmaku_settings(look_page, look, args.artifacts), room='DMSET')
                    subtitles = write_subtitles(root / 'enabled')
                    evidence['subtitle_offset'] = await in_every_look(
                        browser, server, errors,
                        lambda look_page, look: subtitle_offset(look_page, look, browser, server, errors, args.artifacts),
                        room='SUBOFF')
                    evidence['subtitle_offset_english'] = await subtitle_offset_english(browser, server, errors)
                    shutil.rmtree(subtitles)

                    await play(page, 'zh-CN')
                    for prefix in ('成员弹幕', '外部滚动红', '外部顶部绿', '外部底部蓝'):
                        await wait_drawn(page, prefix)
                    samples = {kind: (await drawn(page, text))[0] for kind, (_, _, text, _) in EXTERNAL.items()}
                    for kind, (_, _, _, colour) in EXTERNAL.items():
                        assert samples[kind]['color'] == colour, samples
                    member = await member_layers(page, 'default')
                    assert member['member_style']['fontSize'] == '22px', member
                    assert samples['top']['top'] < .25, samples
                    assert samples['bottom']['bottom'] > .75, samples
                    assert not await drawn(page, '["'), 'mode 7 danmaku was drawn'
                    evidence['overlay'] = {'member': member, **samples}

                    # #51: a newly sent member danmaku shows its sender's room nickname; the saved
                    # ones from before nicknames show only their text.
                    await page.get_by_role('textbox', name='弹幕内容', exact=True).fill('新成员弹幕')
                    await page.get_by_role('button', name='发送弹幕', exact=True).click()
                    await wait_drawn(page, f'{NICKNAME}：新成员弹幕')
                    sent = (await drawn(page, f'{NICKNAME}：'))[0]
                    assert sent['text'] == f'{NICKNAME}：新成员弹幕', sent
                    legacy = await drawn(page, '成员弹幕')
                    assert legacy and all(re.fullmatch(r'成员弹幕\d+', row['text']) for row in legacy), legacy
                    evidence['member_nickname'] = {'sent': sent['text'], 'legacy': legacy[0]['text']}
                    if args.artifacts:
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

                    # #42: the film the fake cannot match is marked; choosing an episode by hand
                    # draws its danmaku at once here and for another member of the room.
                    await expect(unmatched_mark(page, '狂飙')).to_have_text(UI['zh-CN']['unmatched'])
                    await expect(unmatched_mark(page, '三体')).to_have_count(0)
                    guest = await open_room(browser, server, errors)
                    await page.mouse.move(0, 0)
                    await page.locator('#videoStage').hover()
                    await page.get_by_label('暂停', exact=True).click()  # the player's play button shows again
                    await play(page, 'zh-CN', '狂飙')
                    await expect(guest.locator('#title')).to_contain_text('狂飙')
                    await page.locator('#danmakuMatch summary').click()
                    await expect(page.locator('#danmakuMatch summary')).to_have_text(UI['zh-CN']['match'])
                    await expect(page.locator('#matchFilm')).to_have_text('《狂飙 第5集.mp4》· 未匹配')
                    await expect(page.locator('#matchKeyword')).to_have_value('狂飙')
                    await page.locator('#matchSearch').get_by_role('button', name=UI['zh-CN']['search']).click()
                    await page.locator('#matchResults').get_by_role('button', name=re.compile(r'^狂飙\(2023\)\s*爱奇艺 · 39 集$')).click()
                    episodes = page.locator('#matchResults button')
                    await expect(episodes).to_have_count(1)  # the renren episode has no platform link
                    await episodes.filter(has_text='狂飙 第5集').click()
                    await expect(page.locator('#matchList')).to_contain_text('爱奇艺 · 狂飙(2023) · 狂飙 第5集')
                    await expect(page.locator('#matchStatus')).to_have_text('已设置爱奇艺的匹配：狂飙 第5集')
                    with closing(sqlite3.connect(root / 'enabled' / 'danmaku.sqlite3')) as db:
                        # only the page tidies names; the server keeps danmu_api's own
                        assert db.execute('SELECT anime_title, episode_title FROM external_sources WHERE key=?',
                                          (UNMATCHED,)).fetchall() == \
                            [('狂飙(2023)【国产剧】from iqiyi', '【qiyi】 狂飙 第5集')]
                    await page.locator('#videoStage').scroll_into_view_if_needed()  # #85: drawn only on screen
                    await wait_drawn(page, '手动匹配')
                    await wait_drawn(guest, '手动匹配')
                    await expect(unmatched_mark(page, '狂飙')).to_have_count(0)
                    await expect(unmatched_mark(guest, '狂飙')).to_have_count(0)
                    manual = (await drawn(guest, '手动匹配'))[0]
                    assert manual['color'] == 'rgb(255, 255, 0)', manual
                    evidence['manual_match'] = {'chooser': (await drawn(page, '手动匹配'))[0], 'other_member': manual,
                                                'episodes_listed': 1}
                    await guest.context.close()
                    await page.context.close()

                    page = await open_room(browser, server, errors, 'en-US')
                    toggle = page.locator('#externalDanmakuToggle')
                    await expect(toggle).to_have_text(UI['en-US']['toggle'])
                    await expect(page.get_by_label(UI['en-US']['label'], exact=True)).to_be_visible()
                    await expect(page.locator('#title')).to_contain_text('狂飙')
                    await page.locator('#danmakuMatch summary').click()
                    await expect(page.locator('#danmakuMatch summary')).to_have_text(UI['en-US']['match'])
                    await expect(page.locator('#matchFilm')).to_have_text('“狂飙 第5集.mp4” · Matched')
                    await expect(page.locator('#matchSearch').get_by_role('button', name=UI['en-US']['search'])).to_be_visible()
                    await expect(page.locator('#matchList')).to_contain_text('iQIYI · 狂飙(2023) · 狂飙 第5集')
                    await page.locator('#matchList').get_by_role('button', name='Clear the iQIYI match').click()
                    await expect(page.locator('#matchStatus')).to_have_text(UI['en-US']['cleared'])
                    await expect(page.locator('#matchFilm')).to_have_text('“狂飙 第5集.mp4” · No match')
                    await expect(unmatched_mark(page, '狂飙')).to_have_text(UI['en-US']['unmatched'])
                    panel = await danmaku_menu(page)
                    await expect(panel.locator('.art-setting-item-back')).to_have_text(MENU['en-US']['menu'])
                    english = {'labels': await item_texts(panel, SWITCHES + tuple(name for name, _ in CHOICES)),
                               'defaults': await item_texts(panel, [name for name, _ in CHOICES], 'right'),
                               'areas': await option_texts(page, 'danmakuArea')}
                    assert english == {key: MENU['en-US'][key] for key in english}, english
                    evidence['copy'] = {'zh-CN': [UI['zh-CN'][key] for key in ('toggle', 'match', 'unmatched')],
                                        'en': [await toggle.inner_text(), await page.locator('#danmakuMatch summary').inner_text(),
                                               await unmatched_mark(page, '狂飙').inner_text()]}
                    await page.context.close()

                requests, subtitle_requests = len(danmu.requests), len(subtitle_site.requests)
                async with TestServer(apps['disabled'], host='127.0.0.1') as server:
                    page = await open_room(browser, server, errors)
                    await expect(page.locator('#library').get_by_role('button', name=re.compile('三体'))).to_be_visible()
                    await play(page, 'zh-CN')
                    await wait_drawn(page, '成员弹幕')
                    await expect(page.locator('#externalDanmakuToggle')).to_be_hidden()
                    await expect(page.locator('#danmakuMatch')).to_be_hidden()
                    await expect(page.locator('#subtitleMatch')).to_be_visible()  # #70: not tied to external danmaku
                    await page.locator('#subtitleMatch summary').click()  # #73: no OpenSubtitles, only uploads
                    await expect(page.locator('#subtitleUpload')).to_be_visible()
                    await expect(page.locator('#subtitleSearchPanel')).to_be_hidden()
                    assert not await drawn(page, '外部')
                    panel = await danmaku_menu(page)
                    await expect(panel.locator('[data-name="danmakuExternal"]')).to_have_count(0)
                    await page.context.close()
                assert len(danmu.requests) == requests, danmu.requests[requests:]
                assert len(subtitle_site.requests) == subtitle_requests, subtitle_site.requests[subtitle_requests:]
                evidence['disabled'] = {'toggle_hidden': True, 'danmu_api_requests': 0, 'opensubtitles_requests': 0,
                                        'subtitle_search_hidden': True}
                assert not errors, errors
                result = {'chrome': browser.version, 'evidence': evidence, 'browser_errors': errors,
                          'not_verified': ['a real danmu_api container or platform', 'Safari / mobile browsers',
                                           'a danmu_api restart between search and choice in the browser',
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
