"""Check room-local scenery with Chrome on the loopback preview; no library or cover writes."""
import argparse
import uuid
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

FILM = "document.querySelector('#openingFilm')"
# Chrome keeps currentSrc after an unload; NETWORK_EMPTY is the reliable "no resource" signal.
SOURCED = "[...document.querySelectorAll('video')].filter(v=>v.networkState!==HTMLMediaElement.NETWORK_EMPTY||v.srcObject).map(v=>v.id)"

def check_opening_film(browser, base):
    """The decorative opening clip is fully unloaded outside its chapter, so
    browsers that take over page videos only ever find the room player."""
    page = browser.new_page(viewport={'width':1280,'height':800})
    page.goto(base + '/?room=OF' + uuid.uuid4().hex[:6].upper())
    page.wait_for_selector('[data-scene-choice=anime][aria-pressed=true]')
    page.locator('#roomOpening').evaluate("e=>e.scrollIntoView({block:'start',behavior:'instant'})")
    page.wait_for_function(FILM + ".currentSrc.includes('/room-art/anime-opening-v1.mp4') && " + FILM + ".readyState>=2")
    page.locator('#advancedControls').evaluate("e=>e.scrollIntoView({block:'start',behavior:'instant'})")
    page.wait_for_function(f"!{FILM}.hasAttribute('src') && {FILM}.networkState===HTMLMediaElement.NETWORK_EMPTY && !{FILM}.hasAttribute('data-ready')", timeout=5000)
    page.evaluate("""async () => {const c=document.createElement('canvas'); c.width=80;c.height=60;
      const v=document.querySelector('#video'); v.muted=true; v.srcObject=c.captureStream(1); c.getContext('2d').fillRect(0,0,80,60); await v.play();}""")
    page.locator('#roomOpening').evaluate("e=>e.scrollIntoView({block:'start',behavior:'instant'})")
    page.wait_for_timeout(400)
    assert page.evaluate(SOURCED) == ['video'], page.evaluate(SOURCED)
    assert page.evaluate(FILM + ".networkState") == 0
    page.close()
    print('opening film: loads in its chapter, unloaded after leaving; only the room player holds a media source')

QUARK_UA = ('Mozilla/5.0 (Linux; U; Android 14; zh-CN; V2309A Build/UP1A.231005.007) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Version/4.0 Chrome/123.0.6312.80 Quark/7.4.0.660 Mobile Safari/537.36')

def check_takeover_browser(browser, base):
    """Browsers known to take over page videos never get the opening clip."""
    context = browser.new_context(user_agent=QUARK_UA, viewport={'width':390,'height':844})
    page = context.new_page()
    page.goto(base + '/?room=QK' + uuid.uuid4().hex[:6].upper())
    page.wait_for_selector('[data-scene-choice=anime][aria-pressed=true]')
    page.locator('#roomOpening').evaluate("e=>e.scrollIntoView({block:'start',behavior:'instant'})")
    page.wait_for_timeout(1500)
    expect(page.locator('body')).to_have_attribute('data-room-motion','')
    assert page.evaluate(f"!{FILM}.hasAttribute('src') && {FILM}.networkState===HTMLMediaElement.NETWORK_EMPTY")
    context.close()
    print('takeover browser (Quark UA): opening clip never loaded, other motion kept')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18880)
    parser.add_argument('--artifacts', type=Path)
    args = parser.parse_args()
    room = 'SC' + uuid.uuid4().hex[:6].upper()
    url = f'http://127.0.0.1:{args.port}/?room={room}#atmosphere'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', args=['--autoplay-policy=no-user-gesture-required'])
        check_opening_film(browser, f'http://127.0.0.1:{args.port}')
        check_takeover_browser(browser, f'http://127.0.0.1:{args.port}')
        for size in [(1360,870), (390,844)]:
            context = browser.new_context(locale='zh-CN', viewport=dict(zip(('width','height'),size)))
            page = context.new_page()
            errors, writes, media_events = [], [], []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.on('request', lambda r: writes.append(r.url) if '/covers' in r.url and r.method not in ('GET','HEAD') else None)
            page.on('websocket', lambda ws: ws.on('framesent', lambda f: media_events.append(f) if any(x in str(f) for x in ('"type":"control"','"type":"boost"')) else None))
            page.goto(url)
            expect(page.locator('.cover-manager,#coverUpload')).to_have_count(0)
            art = page.locator('.atlas-art')
            expect(page.locator('#atlasTitle')).to_be_visible()
            expect(page.locator('[data-scene-choice]')).to_have_count(8)
            expect(page.locator('.scene-choice[aria-pressed=true]')).to_have_count(1)
            initial = page.evaluate(r"performance.getEntriesByType('resource').map(r=>new URL(r.name).pathname).filter(n=>/\/room-art\/.*-(wide|compact)\.webp$/.test(n))")
            assert len(set(initial)) == 1, initial
            expect(page.locator('#atlasName')).to_have_text('盛夏晴空')
            expect(page.locator('#atlasCredit')).to_have_text('Unicorn Creates · 原作 ↗')
            for c in page.locator('[data-scene-choice]').all():
                c.click()
                expect(c).to_have_attribute('aria-pressed','true')
                expect(page.locator('#atlasName')).to_have_text(c.locator('b').inner_text())
                key = c.get_attribute('data-scene-choice')
                assert page.locator('#atlasCredit').get_attribute('href').startswith('https://')
                assert key in art.evaluate('(e)=>getComputedStyle(e).backgroundImage')
                assert key in page.locator('.comfort-photo').evaluate('(e)=>getComputedStyle(e).backgroundImage')
            assert not writes and not media_events
            page.reload()
            expect(page.locator('[data-scene-choice=tech]')).to_have_attribute('aria-pressed','true')
            page.locator('[data-scene-choice=anime]').click()
            page.wait_for_timeout(560)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            if args.artifacts:
                args.artifacts.mkdir(parents=True,exist_ok=True)
                page.locator('#atmosphere').screenshot(path=str(args.artifacts/f'room-{size[0]}.jpg'),type='jpeg',quality=87)
            page.locator('#sceneMotion').uncheck()
            expect(page.locator('body')).not_to_have_attribute('data-room-motion','')
            page.locator('#sceneMotion').check()
            page.emulate_media(reduced_motion='reduce')
            expect(page.locator('body')).not_to_have_attribute('data-room-motion','')
            page.emulate_media(reduced_motion='no-preference')
            page.evaluate("""async () => {const c=document.createElement('canvas'); c.width=80;c.height=60;
              const v=document.querySelector('#video'); v.muted=true; v.srcObject=c.captureStream(1); c.getContext('2d').fillRect(0,0,80,60); await v.play();}""")
            expect(page.locator('body')).not_to_have_attribute('data-room-motion','')
            page.locator('[data-scene-choice=tech]').click()
            expect(page.locator('#atlasName')).to_have_text('涩谷十字路口')
            assert page.evaluate('!document.querySelector("#video").paused && !!document.querySelector("#video").srcObject && !document.querySelector(".atlas-art").getAnimations().length')
            assert not errors, errors
            context.close()
            print(f'{size}: eight licensed image scenes, hero match, private persistence, no cover writes/control, motion fallback and uninterrupted local stream OK')
        browser.close()
if __name__=='__main__':
    main()
