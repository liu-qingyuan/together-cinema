"""Performance and space measurement of Spec #81; see docs/performance-baseline.md.

    python -m scripts.perf_baseline --output docs/evidence/perf-baseline.json
    # The same, through deploy/Caddyfile (compression, basic auth) run by a local Caddy binary:
    python -m scripts.perf_baseline --caddy ~/bin/caddy --output docs/evidence/perf-after-84-caddy.json
    # With the Rust entry service in front of the app (cargo build --release in gateway/ first):
    python -m scripts.perf_baseline --gateway gateway/target/release/gateway --output gw.json
    # On a Docker host, with or without the browser part:
    python3 scripts/perf_baseline.py --no-browser --space --image together-cinema-watch --data-dir /srv/cinema/data
    # Playback with the player scrolled off screen (the phone reading the chat):
    python -m scripts.perf_baseline --away --output away.json

Browser part (needs Playwright and local Chrome): a temporary loopback app with a generated
75 s film and 600 synthetic danmaku in room 01, opened by Chrome emulating a phone:
- `load`: first and repeat visit of `/?room=01` on DevTools' "Fast 4G" profile; bytes on the
  wire (CDP `Network.loadingFinished` encodedDataLength, headers included) and navigation timing.
- `playback_cpu`: CPU throttled 4x, danmaku on, 60 s of playback; main-thread CPU time
  (CDP `Performance.getMetrics` in thread ticks); with --away the page is scrolled to its footer
  first, so the player is off screen while the film plays.
Space part (stdlib only, so the file can be copied to a server): `docker history` layers per
image, `docker system df`, disk usage and the size of each entry of a data directory.
Never touches a personal deployment or real films.
"""
import argparse
import asyncio
import base64
import contextlib
import datetime
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILM = 'baseline-film.mp4'
FILM_SECONDS = 75
DANMAKU = 600
PLAY_SECONDS = 60
CPU_THROTTLE = 4
# Chrome DevTools' "Fast 4G" preset.
FAST_4G = {'offline': False, 'latency': 165, 'downloadThroughput': 9_000_000 * 0.9 / 8,
           'uploadThroughput': 1_500_000 * 0.9 / 8}
PHONE = {'viewport': {'width': 390, 'height': 844}, 'device_scale_factor': 3, 'is_mobile': True,
         'has_touch': True, 'locale': 'zh-CN',
         'user_agent': 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) '
                       'Chrome/131.0.0.0 Mobile Safari/537.36'}
METRICS = ['TaskDuration', 'ScriptDuration', 'LayoutDuration', 'RecalcStyleDuration', 'LayoutCount',
           'RecalcStyleCount']


def fixture(data_dir):
    """A generated film and synthetic danmaku spread over it, in room 01."""
    from cinema.danmaku import DanmakuStore
    media = data_dir / 'media'
    media.mkdir(parents=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=1280x720:r=24', '-f', 'lavfi',
                    '-i', 'sine=frequency=440', '-t', str(FILM_SECONDS), '-c:v', 'libx264', '-preset', 'veryfast',
                    '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart', str(media / FILM)], check=True)
    store = DanmakuStore(data_dir)
    for n in range(DANMAKU):
        store.add(FILM, '合成弹幕 %d 号，测试用的一句话' % n, n * (FILM_SECONDS - 3) / DANMAKU, name='测量')
    return {'film': {'name': FILM, 'seconds': FILM_SECONDS, 'video': '1280x720 24 fps H.264 veryfast + AAC',
                     'bytes': (media / FILM).stat().st_size},
            'danmaku_room_01': DANMAKU}


async def visit(page, cdp, url):
    """Navigate to `url`; bytes on the wire and timing once the network is idle."""
    resources = {}

    def received(event):
        response = event['response']
        resources.setdefault(event['requestId'], {}).update(
            url=response['url'].split('/', 3)[-1], type=event['type'], status=response['status'],
            encoding=response['headers'].get('content-encoding') or response['headers'].get('Content-Encoding', ''),
            cache_control=response['headers'].get('cache-control') or response['headers'].get('Cache-Control', ''))

    def finished(event):
        resources.setdefault(event['requestId'], {})['bytes'] = event['encodedDataLength']

    def cached(event):
        resources.setdefault(event['requestId'], {})['memory_cache'] = True

    listeners = [('Network.responseReceived', received), ('Network.loadingFinished', finished),
                 ('Network.requestServedFromCache', cached)]
    for name, handler in listeners:
        cdp.on(name, handler)
    started = time.monotonic()
    await page.goto(url)
    await page.locator('#connection').filter(has_text='房主').wait_for()
    entered = time.monotonic() - started
    await page.wait_for_load_state('networkidle')
    for name, handler in listeners:
        cdp.remove_listener(name, handler)
    timing = await page.evaluate("""() => {const n=performance.getEntriesByType('navigation')[0];
      return {dom_content_loaded_ms:Math.round(n.domContentLoadedEventEnd), load_ms:Math.round(n.loadEventEnd)}}""")
    listed = sorted((r for r in resources.values() if 'url' in r), key=lambda r: -r.get('bytes', 0))
    by_type = {}
    for r in listed:
        by_type[r['type']] = by_type.get(r['type'], 0) + r.get('bytes', 0)
    return {'transfer_bytes': sum(r.get('bytes', 0) for r in listed), 'requests': len(listed),
            'requests_from_network': sum(1 for r in listed if r.get('bytes', 0) > 0 and not r.get('memory_cache')),
            **timing, 'room_entered_ms': round(entered * 1000), 'bytes_by_type': by_type, 'resources': listed}


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def caddy_proxy(binary, upstream_port, directory):
    """deploy/Caddyfile on a loopback port in front of the app; yields (base URL, basic-auth password)."""
    password = secrets.token_urlsafe(12)
    hashed = run(binary, 'hash-password', '--plaintext', password).strip()
    port = free_port()
    env = dict(os.environ, CADDY_SITE='http://127.0.0.1:%d' % port, BASIC_AUTH_HASH=hashed,
               WATCH_UPSTREAM='127.0.0.1:%d' % upstream_port, CADDY_ADMIN='127.0.0.1:%d' % free_port(),
               XDG_DATA_HOME=str(directory / 'caddy-data'), XDG_CONFIG_HOME=str(directory / 'caddy-config'))
    process = subprocess.Popen([binary, 'run', '--config', str(ROOT / 'deploy/Caddyfile'), '--adapter', 'caddyfile'],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                socket.create_connection(('127.0.0.1', port), timeout=1).close()
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('Caddy did not start')
                time.sleep(.1)
        yield 'http://127.0.0.1:%d' % port, password
    finally:
        process.terminate()
        process.wait()


async def load(browser, url, headers):
    context = await browser.new_context(**PHONE, extra_http_headers=headers)
    await context.add_init_script("localStorage.setItem('watchNickname','测量')")
    page = await context.new_page()
    cdp = await context.new_cdp_session(page)
    await cdp.send('Network.enable')
    await cdp.send('Network.emulateNetworkConditions', FAST_4G)
    first = await visit(page, cdp, url)
    repeat = await visit(page, cdp, url)
    await context.close()
    return {'url': '/?room=01', 'network': 'Chrome DevTools Fast 4G (165 ms, 8.1 Mbit/s down)',
            'first': first, 'repeat': repeat}


async def playback(browser, url, headers, away):
    context = await browser.new_context(**PHONE, extra_http_headers=headers)
    await context.add_init_script("localStorage.setItem('watchNickname','测量')")
    page = await context.new_page()
    await page.goto(url)
    await page.locator('#connection').filter(has_text='房主').wait_for()
    await page.locator('[data-tab=library]').click()
    await page.locator('#library').get_by_role('button', name=FILM).click()
    await page.wait_for_function("document.querySelector('#video').readyState >= 2")
    cdp = await context.new_cdp_session(page)
    await cdp.send('Emulation.setCPUThrottlingRate', {'rate': CPU_THROTTLE})
    await cdp.send('Performance.enable', {'timeDomain': 'threadTicks'})

    async def metrics():
        values = {m['name']: m['value'] for m in (await cdp.send('Performance.getMetrics'))['metrics']}
        return {name: values[name] for name in METRICS}

    await page.evaluate("document.querySelector('#video').play()")
    await page.wait_for_function("!document.querySelector('#video').paused")
    if away:
        await page.evaluate("document.querySelector('footer').scrollIntoView()")
    before, started_at = await metrics(), await page.evaluate("document.querySelector('#video').currentTime")
    danmaku = []
    for _ in range(PLAY_SECONDS // 5):
        await asyncio.sleep(5)
        danmaku.append(await page.evaluate("document.querySelectorAll('#danmakuLayer > div > *').length"))
    after = await metrics()
    video = await page.evaluate("""() => {const v=document.querySelector('#video'),q=v.getVideoPlaybackQuality();
      return {current_time:v.currentTime, paused:v.paused, dropped_frames:q.droppedVideoFrames, total_frames:q.totalVideoFrames}}""")
    await context.close()
    delta = {name: round(after[name] - before[name], 3) for name in METRICS}
    return {'cpu_throttle': CPU_THROTTLE, 'wall_seconds': PLAY_SECONDS, 'danmaku_visible': True,
            'player_on_screen': not away,
            'main_thread_cpu_seconds': delta['TaskDuration'],
            'breakdown_seconds': {k: delta[k] for k in ['ScriptDuration', 'LayoutDuration', 'RecalcStyleDuration']},
            'layouts': int(delta['LayoutCount']), 'style_recalcs': int(delta['RecalcStyleCount']),
            'danmaku_on_screen_every_5s': danmaku,
            'video_seconds_played': round(video['current_time'] - started_at, 1),
            'video_dropped_frames': video['dropped_frames'], 'video_total_frames': video['total_frames']}


@contextlib.contextmanager
def gateway_front(binary, app_port, data_dir, password):
    """The Rust entry service (gateway/) in front of the app; yields its port."""
    from tests.gateway_fixture import start_gateway
    # No relay in this measurement; the origin only has to be a well-formed URL.
    process, base = start_gateway(binary, app_port, data_dir, password, 'http://127.0.0.1:9')
    try:
        yield int(base.rsplit(':', 1)[1])
    finally:
        process.terminate()
        process.wait()


async def browser_part(caddy, away, gateway):
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright
    from cinema.server import create_app
    with tempfile.TemporaryDirectory(prefix='cinema-baseline-') as directory:
        made = fixture(Path(directory))
        app = create_app(Path(directory), 'baseline-synthetic-secret', secure=False)
        async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
            with (gateway_front(gateway, server.port, directory, 'baseline-synthetic-secret') if gateway else
                  contextlib.nullcontext(server.port)) as port, \
                    (caddy_proxy(caddy, port, Path(directory)) if caddy else
                     contextlib.nullcontext(('http://127.0.0.1:%d' % port, None))) as (base, password):
                app_text = 'local Python app behind the Rust entry service (gateway/)' if gateway else 'local Python app'
                target = '%s behind deploy/Caddyfile (Caddy %s)' % (app_text, run(caddy, 'version').split()[0]) \
                    if caddy else app_text + (' (no reverse proxy)' if gateway else ' (aiohttp, no reverse proxy)')
                # Sent up front, as a browser does after the site's first login prompt. Not Playwright's
                # http_credentials: it intercepts requests, which turns Chrome's HTTP cache off.
                headers = {'Authorization': 'Basic ' + base64.b64encode(b'cinema:' + password.encode()).decode()} \
                    if caddy else {}
                if caddy:
                    # The first login costs Caddy a bcrypt check (~0.7 s) that it then caches for the
                    # process; pay it here, off the event loop serving the app, not in the first visit.
                    await asyncio.to_thread(lambda: urllib.request.urlopen(
                        urllib.request.Request(base + '/healthz', headers=headers)).read())
                browser = await playwright.chromium.launch(channel='chrome', args=['--autoplay-policy=no-user-gesture-required'])
                url = base + '/?room=01'
                try:
                    return {'target': target, 'fixture': made, 'browser': {'chrome': browser.version, 'device': PHONE},
                            'load': await load(browser, url, headers),
                            'playback_cpu': await playback(browser, url, headers, away)}
                finally:
                    await browser.close()


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def space_part(images, data_dirs, disk_path):
    usage = shutil.disk_usage(disk_path)
    result = {'disk': {'path': disk_path, 'size_bytes': usage.total, 'used_bytes': usage.used,
                       'used_percent': round(usage.used / usage.total * 100, 1)}}
    if images:
        result['images'] = {}
        for image in images:
            layers = [line.split('\t', 1) for line in run('docker', 'history', '--human=false', '--no-trunc', '--format',
                                                          '{{.Size}}\t{{.CreatedBy}}', image).splitlines()]
            result['images'][image] = {
                'size_bytes': int(run('docker', 'image', 'inspect', '-f', '{{.Size}}', image)),
                'layers': [{'bytes': int(size), 'created_by': by[:300]} for size, by in layers if int(size)]}
        result['docker_system_df'] = [json.loads(line) for line in run('docker', 'system', 'df', '--format', '{{json .}}').splitlines()]
    for directory in data_dirs:
        result.setdefault('data_dirs', {})[directory] = {
            child.name: int(run('du', '-sk', str(child)).split()[0]) * 1024 for child in sorted(Path(directory).iterdir())}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, help='write JSON here instead of stdout')
    parser.add_argument('--no-browser', action='store_true', help='skip the browser part')
    parser.add_argument('--caddy', help='Caddy binary: measure through deploy/Caddyfile instead of the bare app')
    parser.add_argument('--gateway', help='gateway binary: put the Rust entry service in front of the app '
                                          '(behind Caddy when --caddy is also given)')
    parser.add_argument('--away', action='store_true', help='play with the player scrolled off screen')
    parser.add_argument('--space', action='store_true', help='measure disk, images and data directories')
    parser.add_argument('--image', action='append', default=[], help='Docker image to break into layers (repeatable)')
    parser.add_argument('--data-dir', action='append', default=[], help='directory whose entries are sized (repeatable)')
    parser.add_argument('--disk', default='/', help='filesystem to report usage of')
    args = parser.parse_args()
    commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    result = {'measured_at': datetime.datetime.now().astimezone().isoformat(timespec='seconds'), 'commit': commit}
    if not args.no_browser:
        sys.path.insert(0, str(ROOT))
        result.update(asyncio.run(browser_part(args.caddy and str(Path(args.caddy).expanduser()), args.away,
                                               args.gateway and Path(args.gateway).expanduser().resolve())))
    if args.space:
        result['space'] = space_part(args.image, args.data_dir, args.disk)
    text = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()
