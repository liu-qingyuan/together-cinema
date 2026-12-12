"""Site settings (`/admin`): claiming the one administrator with the setup code, signing in,
forgetting the password. Driven through the public HTTP seam, like tests/test_server.py."""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer
from cinema.conversion import enqueue, list_jobs, work_once
from cinema.server import create_app
from tests import fake_opensubtitles
from tests.fake_opensubtitles import FakeOpenSubtitles

ROOT = Path(__file__).resolve().parents[1]
SECRET = 'admin-test-secret-123456'
FILM = 'film.mp4'
ENV_TURN, ENV_TURN_SECRET = 'turn:env.example.org:3478?transport=udp', 'env-turn-secret-value'
WEB_TURN, WEB_TURN_SECRET = 'turns:web.example.org:5349?transport=tcp', 'web-turn-secret-value'
WEB_PASSWORD = 'web-password-value'
GiB = 1024**3
ENV_RESERVE = 3 * GiB


@contextmanager
def setup_codes():
    """Collects the setup codes the app writes to its log (what `docker compose logs watch` shows)."""
    codes, logger = [], logging.getLogger('cinema')
    handler, level = logging.Handler(), logger.level
    handler.emit = lambda record: codes.extend(re.findall(r'setup code: (\S+)', record.getMessage()))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield codes
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


class AdminCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clients = []
        self.client, self.code = await self.start()

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        self.tmp.cleanup()

    async def start(self):
        """A fresh app on the same data directory, and the setup code it logged (None if none)."""
        with setup_codes() as codes:
            app = create_app(self.tmp.name, SECRET, secure=False)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.clients.append(client)
        return client, codes[0] if codes else None

    async def post(self, path, body=None, client=None, **kwargs):
        return await (client or self.client).post(path, json=body or {}, **kwargs)

    async def status(self, path, client=None):
        return (await (client or self.client).get(path)).status

    async def claim(self, password='first-password', code=None):
        r = await self.post('/api/admin/setup', {'code': code or self.code, 'password': password})
        self.assertEqual(r.status, 200, await r.text())
        return r

    def forget_session(self, client=None):
        (client or self.client).session.cookie_jar.clear()


class AdminTests(AdminCase):
    async def test_unclaimed_site_shows_the_wizard_and_no_admin_session(self):
        page = await self.client.get('/admin')
        self.assertEqual(page.status, 200)
        self.assertIn('text/html', page.headers['Content-Type'])
        self.assertEqual(page.headers['Cache-Control'], 'no-store')
        self.assertEqual(await (await self.client.get('/api/admin/setup')).json(), {'claimed': False})
        r = await self.client.get('/api/admin/session')
        self.assertEqual(r.status, 401)
        self.assertEqual(r.headers['X-Cinema-Error'], 'admin_login_required')
        self.assertRegex(self.code, r'^[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$')

    async def test_setup_code_claims_once_with_a_long_enough_password(self):
        r = await self.post('/api/admin/setup', {'code': 'WRONG-CODE-0000', 'password': 'first-password'})
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (400, 'setup_code_invalid'))
        r = await self.post('/api/admin/setup', {'code': self.code, 'password': 'short'})
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (400, 'admin_password_short'))
        self.assertEqual(await (await self.client.get('/api/admin/setup')).json(), {'claimed': False})
        # Typed in lower case and without dashes still matches; the rejected tries did not use it up.
        r = await self.claim(code=self.code.lower().replace('-', ''))
        cookie = r.cookies['admin_session']
        self.assertTrue(cookie['httponly'])
        self.assertEqual((cookie['samesite'], cookie['max-age']), ('Strict', str(7 * 86400)))
        self.assertEqual(await self.status('/api/admin/session'), 200)
        self.assertEqual(await (await self.client.get('/api/admin/setup')).json(), {'claimed': True})
        r = await self.post('/api/admin/setup', {'code': self.code, 'password': 'another-password'})
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (400, 'setup_code_invalid'))
        stored = (Path(self.tmp.name) / 'site-settings.json').read_text()
        self.assertNotIn('first-password', stored)
        self.assertNotIn(self.code, stored)

    async def test_claimed_site_needs_the_password_and_sign_out_ends_the_session(self):
        await self.claim()
        self.forget_session()
        self.assertEqual(await self.status('/api/admin/session'), 401)
        self.assertEqual((await self.post('/api/admin/logout')).status, 401)
        r = await self.post('/api/admin/login', {'password': 'wrong-password'})
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (401, 'admin_password_invalid'))
        self.assertEqual((await self.post('/api/admin/login', {'password': 'first-password'})).status, 200)
        self.assertEqual(await self.status('/api/admin/session'), 200)
        self.assertEqual((await self.post('/api/admin/logout')).status, 200)
        self.assertEqual(await self.status('/api/admin/session'), 401)

    async def test_forgotten_password_keeps_the_old_one_until_the_new_code_is_used(self):
        await self.claim()
        before = self.client.session.cookie_jar.filter_cookies(self.client.make_url('/'))['admin_session'].value
        self.forget_session()
        with setup_codes() as codes:
            self.assertEqual((await self.post('/api/admin/forgot')).status, 200)
        code, = codes
        self.assertNotEqual(code, self.code)
        self.assertEqual(await (await self.client.get('/api/admin/setup')).json(), {'claimed': True})
        self.assertEqual((await self.post('/api/admin/login', {'password': 'first-password'})).status, 200)
        self.forget_session()
        await self.claim('second-password', code)
        self.forget_session()
        self.assertEqual((await self.post('/api/admin/login', {'password': 'first-password'})).status, 401)
        self.assertEqual((await self.post('/api/admin/login', {'password': 'second-password'})).status, 200)
        # A session signed before the password changed no longer counts.
        self.forget_session()
        r = await self.client.get('/api/admin/session', cookies={'admin_session': before})
        self.assertEqual(r.status, 401)
        r = await self.post('/api/admin/setup', {'code': code, 'password': 'third-password'})
        self.assertEqual(r.status, 400)

    async def test_admin_and_room_sessions_are_independent(self):
        await self.claim()
        self.assertEqual(await self.status('/api/library'), 401)
        self.forget_session()
        self.assertEqual((await self.post('/api/login', {'room': '01'})).status, 200)
        self.assertEqual(await self.status('/api/library'), 200)
        self.assertEqual(await self.status('/api/admin/session'), 401)
        r = await self.post('/api/admin/login', {'password': 'first-password'},
                            headers={'Origin': 'https://evil.example'})
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (403, 'origin_mismatch'))
        index = (ROOT / 'web/index.html').read_text()
        self.assertNotIn('/admin', index)

    async def test_restart_logs_the_pending_code_again_and_keeps_the_administrator(self):
        _, again = await self.start()
        self.assertEqual(again, self.code)
        await self.claim()
        client, code = await self.start()
        self.assertIsNone(code)
        self.assertEqual(await (await client.get('/api/admin/setup')).json(), {'claimed': True})
        self.assertEqual((await self.post('/api/admin/login', {'password': 'first-password'}, client)).status, 200)

    async def test_command_prints_the_code_only_while_unclaimed(self):
        def command():
            env = {**os.environ, 'DATA_DIR': self.tmp.name}
            run = subprocess.run([sys.executable, '-m', 'cinema.site_settings'], cwd=ROOT, env=env,
                                 capture_output=True, text=True, check=True)
            return run.stdout.strip()
        self.assertEqual(command(), self.code)
        await self.claim()
        self.assertEqual(command(), '')
        await self.post('/api/admin/forgot')
        self.assertEqual(command(), '')

    async def test_bad_bodies_are_rejected(self):
        for body in ['[]', 'not json']:
            r = await self.client.post('/api/admin/setup', data=body, headers={'Content-Type': 'application/json'})
            self.assertEqual(r.status, 400)
        r = await self.post('/api/admin/login', {'password': 'x' * 5000})
        self.assertEqual(r.status, 413)


class SettingsTests(AdminCase):
    """#78: subtitle search (OpenSubtitles) and voice (TURN) set at /admin take effect at once; a value
    saved on the page wins over the environment (`.env`) until it is reset. OpenSubtitles is the local
    fake of tests/fake_opensubtitles.py."""

    async def asyncSetUp(self):
        self.fake = FakeOpenSubtitles()
        self.fake_server = TestServer(self.fake.app, host='127.0.0.1')
        await self.fake_server.start_server()
        self.addAsyncCleanup(self.fake_server.close)
        # The site's `.env`: an API key and username for OpenSubtitles but no password yet, and a TURN server.
        environment = mock.patch.dict(os.environ, {
            'OPENSUBTITLES_API_KEY': fake_opensubtitles.API_KEY, 'OPENSUBTITLES_USERNAME': fake_opensubtitles.USERNAME,
            'OPENSUBTITLES_PASSWORD': '', 'OPENSUBTITLES_API_URL': self.fake.base_url(self.fake_server),
            'WATCH_TURN_URLS': ENV_TURN, 'WATCH_TURN_SECRET': ENV_TURN_SECRET, 'RESERVE_BYTES': str(ENV_RESERVE)})
        environment.start()
        self.addCleanup(environment.stop)
        await super().asyncSetUp()
        self.responses = []  # every /api/admin/settings answer, to look for secrets in
        await self.claim()
        self.assertEqual((await self.post('/api/login', {'room': '01'})).status, 200)
        (Path(self.tmp.name) / 'media' / FILM).write_bytes(b'\0' * 1024)

    async def settings(self, method='GET', path='', body=None, status=200):
        r = await self.client.request(method, '/api/admin/settings' + path,
                                      **({} if body is None else {'json': body}))
        text = await r.text()
        self.responses.append(text)
        self.assertEqual(r.status, status, text)
        return json.loads(text) if status == 200 else r

    async def save(self, values, status=200):
        return await self.settings('POST', '', values, status)

    async def reset(self, name):
        return await self.settings('DELETE', '/' + name)

    async def voice(self):
        config = await (await self.client.get('/api/voice-config')).json()
        if not config['enabled']:
            return None
        ice, = config['iceServers']
        for secret in (ENV_TURN_SECRET, WEB_TURN_SECRET):
            if ice['credential'] == base64.b64encode(
                    hmac.new(secret.encode(), ice['username'].encode(), hashlib.sha1).digest()).decode():
                return ice['urls'], secret
        self.fail('credential signed with an unknown secret')

    async def subtitle_search(self, path='', status=200):
        r = await self.client.get(f'/api/subtitles/{FILM}/opensubtitles' + path)
        self.assertEqual(r.status, status, await r.text())
        return r

    async def test_env_values_show_as_defaults_and_saved_values_win_until_reset(self):
        self.assertEqual(await self.settings(), {
            'opensubtitles_api_key': {'set': True, 'source': 'env'},
            'opensubtitles_username': {'value': fake_opensubtitles.USERNAME, 'source': 'env'},
            'opensubtitles_password': {'set': False, 'source': 'env'},
            'turn_urls': {'value': ENV_TURN, 'source': 'env'},
            'turn_secret': {'set': True, 'source': 'env'},
            'reserve_bytes': {'value': str(ENV_RESERVE), 'source': 'env'}})
        shown = await self.save({'opensubtitles_username': 'web-user', 'turn_urls': WEB_TURN})
        self.assertEqual(shown['opensubtitles_username'], {'value': 'web-user', 'source': 'web'})
        self.assertEqual(shown['turn_urls'], {'value': WEB_TURN, 'source': 'web'})
        # Sending the form back unchanged keeps each value where it comes from.
        shown = await self.save({'opensubtitles_username': 'web-user', 'opensubtitles_api_key': '',
                                 'opensubtitles_password': ''})
        self.assertEqual(shown['opensubtitles_api_key'], {'set': True, 'source': 'env'})
        self.assertEqual(shown['opensubtitles_password'], {'set': False, 'source': 'env'})
        shown = await self.reset('opensubtitles_username')
        self.assertEqual(shown['opensubtitles_username'], {'value': fake_opensubtitles.USERNAME, 'source': 'env'})
        self.assertEqual(shown['turn_urls']['source'], 'web')
        # Saved values outlive a restart.
        self.client, _ = await self.start()
        await self.post('/api/admin/login', {'password': 'first-password'})
        self.assertEqual((await self.settings())['turn_urls'], {'value': WEB_TURN, 'source': 'web'})
        await self.settings('DELETE', '/no_such_setting', status=404)

    async def test_secrets_are_never_answered_and_a_blank_one_is_kept(self):
        await self.save({'opensubtitles_api_key': 'web-api-key-value', 'opensubtitles_password': WEB_PASSWORD,
                         'turn_secret': WEB_TURN_SECRET})
        shown = await self.save({'opensubtitles_api_key': '', 'opensubtitles_password': '', 'turn_secret': ''})
        for name in ('opensubtitles_api_key', 'opensubtitles_password', 'turn_secret'):
            self.assertEqual(shown[name], {'set': True, 'source': 'web'})
        self.assertEqual(await self.voice(), ([ENV_TURN], WEB_TURN_SECRET))
        await self.reset('turn_secret')
        r = await self.post('/api/admin/settings/opensubtitles/test', {})
        self.responses.append(await r.text())
        for path in ('/api/admin/session', '/api/admin/setup'):
            self.responses.append(await (await self.client.get(path)).text())
        for secret in ('web-api-key-value', WEB_PASSWORD, WEB_TURN_SECRET, ENV_TURN_SECRET,
                       fake_opensubtitles.API_KEY):
            for text in self.responses:
                self.assertNotIn(secret, text)

    async def test_saved_turn_settings_reach_voice_config_at_once(self):
        self.assertEqual(await self.voice(), ([ENV_TURN], ENV_TURN_SECRET))
        await self.save({'turn_urls': WEB_TURN + ', stun:stun.example.org', 'turn_secret': WEB_TURN_SECRET})
        self.assertEqual(await self.voice(), ([WEB_TURN, 'stun:stun.example.org'], WEB_TURN_SECRET))
        await self.save({'turn_urls': ''})  # voice off, though `.env` has a TURN server
        self.assertIsNone(await self.voice())
        await self.reset('turn_urls')
        await self.reset('turn_secret')
        self.assertEqual(await self.voice(), ([ENV_TURN], ENV_TURN_SECRET))

    async def test_malformed_turn_addresses_and_unknown_settings_are_refused(self):
        for urls in ('https://turn.example.org', 'turn:', 'turn:turn.example.org:99999', 'turn:a b:3478'):
            r = await self.save({'turn_urls': urls, 'opensubtitles_username': 'web-user'}, status=400)
            self.assertEqual(r.headers['X-Cinema-Error'], 'turn_urls_invalid')
            self.assertIn(urls.strip(), await r.text())
        for body in ({'site_name': 'x'}, {'turn_urls': 3}, {'turn_secret': 'x' * 600}):
            self.assertEqual((await self.save(body, status=400)).status, 400)
        shown = await self.settings()
        self.assertEqual((shown['turn_urls']['source'], shown['opensubtitles_username']['source']), ('env', 'env'))

    async def test_saved_opensubtitles_credentials_apply_at_once_and_drop_the_old_login(self):
        self.assertEqual(await (await self.subtitle_search()).json(), {'enabled': False})
        await self.save({'opensubtitles_password': fake_opensubtitles.PASSWORD})
        self.assertTrue((await (await self.subtitle_search()).json())['enabled'])
        self.assertEqual(await (await self.subtitle_search('/quota')).json(), {'remaining': 20})
        await self.subtitle_search('/search?keyword=film')
        await self.save({'opensubtitles_password': WEB_PASSWORD})  # not the account's: the old login must go
        r = await self.subtitle_search('/quota', status=502)
        self.assertEqual(r.headers['X-Cinema-Error'], 'opensubtitles_auth')
        await self.reset('opensubtitles_password')
        self.assertEqual(await (await self.subtitle_search()).json(), {'enabled': False})

    async def test_opensubtitles_test_signs_in_with_the_form_without_downloading_or_saving(self):
        self.fake.remaining = 7
        test = '/api/admin/settings/opensubtitles/test'
        r = await self.post(test, {'api_key': '', 'username': '', 'password': fake_opensubtitles.PASSWORD})
        self.assertEqual((r.status, await r.json()), (200, {'remaining': 7}))
        r = await self.post(test, {'password': WEB_PASSWORD})
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (502, 'opensubtitles_auth'))
        self.assertIn('invalid username/password', await r.text())
        r = await self.post(test, {})  # nothing in the form, and no password in effect
        self.assertEqual((r.status, r.headers['X-Cinema-Error']), (400, 'opensubtitles_incomplete'))
        self.assertNotIn('/download', [path for path, _, _ in self.fake.requests])
        self.assertEqual((await self.settings())['opensubtitles_password'], {'set': False, 'source': 'env'})
        self.assertEqual(self.fake.remaining, 7)

    async def test_saved_disk_reserve_applies_to_uploads_library_and_converter_at_once(self):
        """The disk reserve saved at /admin wins over RESERVE_BYTES in this app and in the converter,
        a separate process that only reads site-settings.json; neither restarts."""
        root = Path(self.tmp.name)

        async def start_upload():
            return await self.post('/api/uploads', {'filename': 'new.mp4', 'size': GiB})

        def convert():
            source = root / 'upload.mkv'
            source.write_bytes(b'not a film')
            enqueue(root, source, 'upload.mkv')
            self.assertTrue(work_once(root))
            return list_jobs(root)[0]['error']

        with mock.patch('cinema.storage.free_bytes', return_value=10 * GiB):
            shown = await self.save({'reserve_bytes': str(int(9.5 * GiB))})
            self.assertEqual(shown['reserve_bytes'], {'value': str(int(9.5 * GiB)), 'source': 'web'})
            r = await start_upload()  # 10 GiB free less 1 GiB would leave less than 9.5 GiB
            self.assertEqual(r.status, 507, await r.text())
            self.assertEqual((await (await self.client.get('/api/library')).json())['reserve_bytes'], int(9.5 * GiB))
            await self.save({'reserve_bytes': str(11 * GiB)})
            self.assertIn('可用空间不足', convert())
            shown = await self.reset('reserve_bytes')
            self.assertEqual(shown['reserve_bytes'], {'value': str(ENV_RESERVE), 'source': 'env'})
            self.assertNotIn('空间不足', convert())  # past the space check: the bytes are no film
            self.assertEqual((await (await self.client.get('/api/library')).json())['reserve_bytes'], ENV_RESERVE)
            r = await start_upload()
            self.assertEqual(r.status, 201, await r.text())

    async def test_disk_reserve_must_be_whole_bytes_up_to_a_limit(self):
        for value in ('-1', 'abc', '1.5', '', ' ', str(1024 * GiB + 1)):
            r = await self.save({'reserve_bytes': value, 'turn_urls': WEB_TURN}, status=400)
            self.assertEqual(r.headers['X-Cinema-Error'], 'reserve_invalid', value)
        shown = await self.save({'reserve_bytes': '0'})
        self.assertEqual(shown['reserve_bytes'], {'value': '0', 'source': 'web'})
        shown = await self.save({'reserve_bytes': str(1024 * GiB)})
        self.assertEqual(shown['reserve_bytes'], {'value': str(1024 * GiB), 'source': 'web'})
        self.assertEqual((await self.settings())['turn_urls']['source'], 'env')

    async def test_settings_need_the_administrator(self):
        self.forget_session()
        await self.post('/api/login', {'room': '01'})
        for method, path in (('GET', ''), ('POST', ''), ('DELETE', '/turn_urls'), ('POST', '/opensubtitles/test')):
            r = await self.client.request(method, '/api/admin/settings' + path, json={})
            self.assertEqual((r.status, r.headers['X-Cinema-Error']), (401, 'admin_login_required'))


if __name__ == '__main__':
    unittest.main()
