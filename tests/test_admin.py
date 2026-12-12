"""Site settings (`/admin`): claiming the one administrator with the setup code, signing in,
forgetting the password. Driven through the public HTTP seam, like tests/test_server.py."""
import logging
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from cinema.server import create_app

ROOT = Path(__file__).resolve().parents[1]
SECRET = 'admin-test-secret-123456'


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


class AdminTests(unittest.IsolatedAsyncioTestCase):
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


if __name__ == '__main__':
    unittest.main()
