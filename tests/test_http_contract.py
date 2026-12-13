"""HTTP contract of the paths an entry service in front of watch must keep (Spec #81).

Black-box: every case speaks plain HTTP to a base URL, so the same cases run against the
Python app now and against the Rust entry service later.

    # A temporary local Python app with generated media and a local relay upstream:
    python -m unittest tests.test_http_contract
    # The same with the Rust entry service in front of it (cargo build in gateway/ first):
    python -m tests.test_http_contract --gateway gateway/target/debug/gateway
    # Any deployment (log in to a test room only; a film must already be in its library):
    python -m tests.test_http_contract --base-url https://watch.example --basic-auth cinema:secret

Environment (the command-line options above set them): CONTRACT_BASE_URL, CONTRACT_BASIC_AUTH
(`user:password` for Caddy's basic_auth), CONTRACT_MEDIA (film name; default the library's first),
CONTRACT_RELAY_URL (public MP4 that honours Range), CONTRACT_RELAY_REJECTED_URL (public MP4
whose server refuses ranged requests), CONTRACT_PLAIN_APP=1 (the target is the app without a
compressing proxy). The local run sets all of them itself; CONTRACT_GATEWAY (a gateway binary)
puts the entry service in front of the local app, its relay fetching the same local upstream.

Compression cases are expected failures on a plain app: aiohttp serves static files and JSON
uncompressed; Caddy's `encode zstd gzip` in front of it (#84) makes them pass.
"""
import argparse
import asyncio
import base64
import gzip
import http.client
import json
import os
import secrets
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

BASE_URL = os.environ.get('CONTRACT_BASE_URL', '').rstrip('/')
LOCAL = not BASE_URL
PLAIN_APP = LOCAL or os.environ.get('CONTRACT_PLAIN_APP') == '1'
BASIC_AUTH = os.environ.get('CONTRACT_BASIC_AUTH', '')
MEDIA = os.environ.get('CONTRACT_MEDIA', '')
RELAY_URL = os.environ.get('CONTRACT_RELAY_URL', '')
RELAY_REJECTED_URL = os.environ.get('CONTRACT_RELAY_REJECTED_URL', '')
GATEWAY = os.environ.get('CONTRACT_GATEWAY', '')
ROOM = 'CONTRACT'
local = {}


def compression_case(test):
    """Expected to fail on a plain app; see the module docstring."""
    return unittest.expectedFailure(test) if PLAIN_APP else test


def start_local():
    """The Python app on a loopback port with a generated film, and a relay upstream on another,
    both on a background event loop. Returns the app's base URL."""
    from aiohttp import web
    from cinema.external_media import ExternalMedia, public_url
    from cinema.server import create_app
    from tests.media_fixture import mp4

    film = mp4()
    root = tempfile.TemporaryDirectory(prefix='cinema-contract-')
    media = Path(root.name) / 'media'
    media.mkdir()
    (media / 'contract.mp4').write_bytes(film)
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def upstream_file(request):
        if request.match_info['name'] == 'rejected.mp4' and 'Range' in request.headers:
            return web.Response(status=403, text='refused')
        return web.FileResponse(media / 'contract.mp4')

    async def serve(app):
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        return runner, 'http://127.0.0.1:%d' % runner.addresses[0][1]

    upstream_app = web.Application()
    upstream_app.router.add_get('/{name}', upstream_file)
    upstream_runner, upstream = asyncio.run_coroutine_threadsafe(serve(upstream_app), loop).result()

    class FixtureMedia(ExternalMedia):
        """Public addresses checked as usual, then fetched from the local upstream by path."""
        async def request(self, url, method='GET', headers=None):
            from yarl import URL
            public_url(url)
            response = await self.session.request(method, upstream + urlsplit(url).path, headers=headers,
                                                  allow_redirects=False)
            response._url = URL(url)
            return response

    with patch('cinema.server.ExternalMedia', FixtureMedia):
        app = create_app(Path(root.name), 'contract-synthetic-secret', secure=False)
    app_runner, base = asyncio.run_coroutine_threadsafe(serve(app), loop).result()
    local.update(loop=loop, root=root, runners=[app_runner, upstream_runner], film=film)
    if GATEWAY:
        from tests.gateway_fixture import start_gateway
        local['gateway'], base = start_gateway(GATEWAY, app_runner.addresses[0][1], root.name,
                                               'contract-synthetic-secret', upstream)
    os.environ.update(CONTRACT_RELAY_URL='https://relay.example/contract.mp4',
                      CONTRACT_RELAY_REJECTED_URL='https://relay.example/rejected.mp4')
    return base


def setUpModule():
    global BASE_URL, MEDIA, RELAY_URL, RELAY_REJECTED_URL
    if LOCAL:
        BASE_URL = start_local()
        MEDIA = 'contract.mp4'
        RELAY_URL = os.environ['CONTRACT_RELAY_URL']
        RELAY_REJECTED_URL = os.environ['CONTRACT_RELAY_REJECTED_URL']


def tearDownModule():
    if local:
        if 'gateway' in local:
            local['gateway'].terminate()
            local['gateway'].wait()
        loop = local['loop']
        for runner in local['runners']:
            asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result()
        loop.call_soon_threadsafe(loop.stop)
        local['root'].cleanup()
        for name in ('CONTRACT_RELAY_URL', 'CONTRACT_RELAY_REJECTED_URL'):
            os.environ.pop(name, None)
        local.clear()


class Response:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def header(self, name):
        return self.headers.get(name.lower(), '')


def request(method, path, headers=None, body=None, session=None):
    """One request without redirects or decompression; `session` is a watch_session value."""
    target = urlsplit(BASE_URL)
    connection = (http.client.HTTPSConnection if target.scheme == 'https' else http.client.HTTPConnection)(
        target.netloc, timeout=60)
    headers = dict(headers or {})
    if BASIC_AUTH:
        headers['Authorization'] = 'Basic ' + base64.b64encode(BASIC_AUTH.encode()).decode()
    if session:
        headers['Cookie'] = 'watch_session=' + session
    if body is not None:
        body = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    try:
        connection.request(method, target.path + path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        names = {}
        for name, value in response.getheaders():
            names[name.lower()] = names[name.lower()] + ', ' + value if name.lower() in names else value
        return Response(response.status, names, data)
    finally:
        connection.close()


def login():
    response = request('POST', '/api/login', body={'room': ROOM})
    assert response.status == 200, (response.status, response.body)
    cookie = next(part for part in response.header('Set-Cookie').split(';') if part.strip().startswith('watch_session='))
    return cookie.split('=', 1)[1]


class Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = login()

    def get(self, path, headers=None, session=True, method='GET'):
        return request(method, path, headers, session=self.session if session else None)

    def assertCacheable(self, response, max_age):
        control = response.header('Cache-Control')
        self.assertEqual(response.status, 200)
        self.assertIn('max-age=%d' % max_age, control)
        self.assertNotIn('no-store', control)
        self.assertNotIn('private', control)

    def assertError(self, response, status, identifier):
        self.assertEqual((response.status, response.header('X-Cinema-Error')), (status, identifier), response.body[:300])


class StaticCache(Contract):
    def test_versioned_assets_are_cached_for_a_year(self):
        for path in ['/assets/site-nav.js', '/assets/artplayer-5.4.0.js', '/assets/site-nav.css']:
            with self.subTest(path):
                response = self.get(path, session=False)
                self.assertCacheable(response, 31536000)
                self.assertIn('immutable', response.header('Cache-Control'))

    def test_room_art_and_scenes_are_cached_for_an_hour(self):
        for path in ['/room-art/anime-thumb.webp', '/scenes/v1-sky-mobile.webp']:
            with self.subTest(path):
                response = self.get(path, session=False)
                self.assertCacheable(response, 3600)
                self.assertEqual(response.header('X-Content-Type-Options'), 'nosniff')

    def test_pages_and_api_are_never_stored(self):
        for path, session in [('/', False), ('/admin', False), ('/help/en.html', False), ('/api/library', True)]:
            with self.subTest(path):
                response = self.get(path, session=session)
                self.assertEqual(response.status, 200)
                self.assertIn('no-store', response.header('Cache-Control'))

    def test_static_files_revalidate(self):
        first = self.get('/assets/site-nav.js', session=False)
        validator = {'If-None-Match': first.header('ETag')} if first.header('ETag') else \
            {'If-Modified-Since': first.header('Last-Modified')}
        self.assertTrue(any(validator.values()), first.headers)
        again = self.get('/assets/site-nav.js', validator, session=False)
        self.assertEqual((again.status, again.body), (304, b''))


class Compression(Contract):
    def assertGzip(self, path, session=False):
        plain = self.get(path, session=session)
        packed = self.get(path, {'Accept-Encoding': 'gzip'}, session=session)
        self.assertEqual(packed.status, 200)
        self.assertEqual(packed.header('Content-Encoding'), 'gzip', path)
        self.assertIn('accept-encoding', packed.header('Vary').lower())
        self.assertEqual(gzip.decompress(packed.body), plain.body)

    @compression_case
    def test_javascript_is_compressed(self):
        self.assertGzip('/assets/artplayer-5.4.0.js')

    @compression_case
    def test_css_is_compressed(self):
        self.assertGzip('/assets/room-atlas-v2.css')

    @compression_case
    def test_html_is_compressed(self):
        self.assertGzip('/')

    @compression_case
    def test_static_json_is_compressed(self):
        self.assertGzip('/scenes/sources.json')

    def test_media_is_never_compressed(self):
        response = self.get('/media/' + film_name(self), {'Accept-Encoding': 'gzip', 'Range': 'bytes=0-15'})
        self.assertEqual(response.status, 206)
        self.assertIn(response.header('Content-Encoding'), ('', 'identity'))


def film_name(case):
    if not MEDIA:
        files = json.loads(case.get('/api/library').body)['files']
        if not files:
            raise unittest.SkipTest('the target library has no film; upload a generated clip first')
        return files[0]['name']
    return MEDIA


class Media(Contract):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.name = None

    def setUp(self):
        type(self).name = type(self).name or film_name(self)
        self.path = '/media/' + self.name

    def full(self):
        response = self.get(self.path)
        self.assertEqual(response.status, 200)
        return response

    def test_requires_a_watch_session(self):
        self.assertError(self.get(self.path, session=False), 401, 'login_required')
        self.assertError(request('GET', self.path, session='1.forged'), 401, 'login_required')

    def test_whole_file(self):
        response = self.full()
        self.assertEqual(int(response.header('Content-Length')), len(response.body))
        self.assertEqual(response.header('Accept-Ranges'), 'bytes')
        self.assertEqual(response.header('Content-Type'), 'video/mp4')
        self.assertEqual(response.header('Cache-Control'), 'private, no-store')
        self.assertEqual(response.header('X-Content-Type-Options'), 'nosniff')
        if local:
            self.assertEqual(response.body, local['film'])

    def test_byte_ranges(self):
        body = self.full().body
        size = len(body)
        for asked, start, end in [('0-31', 0, 31), ('100-', 100, size - 1), ('-16', size - 16, size - 1),
                                  ('%d-%d' % (size - 4, size + 100), size - 4, size - 1)]:
            with self.subTest(asked):
                response = self.get(self.path, {'Range': 'bytes=' + asked})
                self.assertEqual(response.status, 206)
                self.assertEqual(response.header('Content-Range'), 'bytes %d-%d/%d' % (start, end, size))
                self.assertEqual(response.body, body[start:end + 1])
                self.assertEqual(response.header('Cache-Control'), 'private, no-store')

    def test_unsatisfiable_range(self):
        size = len(self.full().body)
        response = self.get(self.path, {'Range': 'bytes=%d-' % size})
        self.assertEqual(response.status, 416)
        self.assertEqual(response.header('Content-Range'), 'bytes */%d' % size)

    def test_head(self):
        size = len(self.full().body)
        response = self.get(self.path, method='HEAD')
        self.assertEqual((response.status, response.body), (200, b''))
        self.assertEqual(int(response.header('Content-Length')), size)

    def test_unknown_film(self):
        self.assertEqual(self.get('/media/no-such-film-%s.mp4' % secrets.token_hex(4)).status, 404)


class Unauthenticated(Contract):
    def test_member_paths_answer_401(self):
        for path in ['/api/library', '/api/conversions', '/api/network/stats', '/api/danmaku/x?room=01',
                     '/api/network/%s/play' % secrets.token_hex(12), '/ws?room=' + ROOM]:
            with self.subTest(path):
                self.assertError(self.get(path, session=False), 401, 'login_required')

    def test_admin_paths_answer_401(self):
        self.assertError(self.get('/api/admin/status', session=False), 401, 'admin_login_required')

    def test_public_paths_stay_open(self):
        for path in ['/', '/healthz', '/assets/site-nav.js', '/room-art/anime-thumb.webp', '/api/covers']:
            with self.subTest(path):
                self.assertEqual(self.get(path, session=False).status, 200)


class Relay(Contract):
    def resolve(self, url):
        response = request('POST', '/api/network/resolve', body={'url': url, 'mode': 'relay'}, session=self.session)
        self.assertEqual(response.status, 200, response.body[:300])
        choice = json.loads(response.body)['choices'][0]
        self.assertEqual(choice['mode'], 'relay')
        self.assertRegex(choice['url'], r'^/api/network/[0-9a-f]{24}/play$')
        return choice['url']

    def relay_source(self, name):
        if not name:
            self.skipTest('set CONTRACT_RELAY_URL / CONTRACT_RELAY_REJECTED_URL for a remote target')
        return name

    def test_unknown_source_is_gone(self):
        self.assertError(self.get('/api/network/%s/play' % secrets.token_hex(12)), 410, 'source_expired')

    def test_private_address_is_refused(self):
        response = request('POST', '/api/network/resolve', body={'url': 'https://127.0.0.1/v.mp4', 'mode': 'relay'},
                           session=self.session)
        self.assertError(response, 400, 'network_invalid')

    def test_ranged_relay(self):
        play = self.resolve(self.relay_source(RELAY_URL))
        response = self.get(play, {'Range': 'bytes=0-31'})
        self.assertEqual(response.status, 206)
        self.assertRegex(response.header('Content-Range'), r'^bytes 0-31/\d+$')
        self.assertEqual(len(response.body), 32)
        self.assertEqual(response.header('Cache-Control'), 'no-store')
        if local:
            self.assertEqual(response.body, local['film'][:32])

    def test_tampered_link_is_forbidden(self):
        play = self.resolve(self.relay_source(RELAY_URL))
        other = base64.urlsafe_b64encode(b'https://relay.example/other.mp4').decode().rstrip('=')
        self.assertError(self.get(play + '?u=%s&s=%s' % (other, '0' * 64)), 403, 'http_403')

    def test_upstream_refusal_is_bad_gateway(self):
        play = self.resolve(self.relay_source(RELAY_REJECTED_URL))
        self.assertError(self.get(play, {'Range': 'bytes=0-31'}), 502, 'http_502')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='HTTP contract against a base URL; no URL starts a local app.')
    parser.add_argument('--base-url')
    parser.add_argument('--basic-auth', help='user:password')
    parser.add_argument('--media', help='film name in the target library')
    parser.add_argument('--relay-url')
    parser.add_argument('--relay-rejected-url')
    parser.add_argument('--plain-app', action='store_true', help='target has no compressing proxy')
    parser.add_argument('--gateway', help='local run: gateway binary to put in front of the app')
    args, rest = parser.parse_known_args()
    for option, name in [('base_url', 'BASE_URL'), ('basic_auth', 'BASIC_AUTH'), ('media', 'MEDIA'),
                         ('relay_url', 'RELAY_URL'), ('relay_rejected_url', 'RELAY_REJECTED_URL'),
                         ('gateway', 'GATEWAY')]:
        if getattr(args, option):
            os.environ['CONTRACT_' + name] = getattr(args, option)
    if args.plain_app:
        os.environ['CONTRACT_PLAIN_APP'] = '1'
    unittest.main(module='tests.test_http_contract', argv=[sys.argv[0], *rest])
