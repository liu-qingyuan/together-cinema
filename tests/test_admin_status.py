"""Site settings (`/admin`): the read-only deployment status. Driven through the public HTTP
seam, like tests/test_admin.py."""
import logging
import os
import re
import tempfile
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cinema.server import create_app

SECRET = 'admin-status-secret-123456'
DANMU_TOKEN = 'd' * 64
# Nothing listens on port 1, so the extractor counts as not running.
NO_EXTRACTOR = {'WATCH_EXTRACTOR_URL': 'http://127.0.0.1:1'}


class AdminStatusTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmps, self.clients = [], []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        for tmp in self.tmps:
            tmp.cleanup()

    async def signed_in(self, env, secure=False):
        """A fresh, claimed site started with `env` (on top of the test's environment), signed in."""
        tmp = tempfile.TemporaryDirectory()
        self.tmps.append(tmp)
        codes, logger = [], logging.getLogger('cinema')
        handler = logging.Handler()
        handler.emit = lambda record: codes.extend(re.findall(r'setup code: (\S+)', record.getMessage()))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            with mock.patch.dict(os.environ, env):
                for name in ('COOKIE_SECURE', 'RESERVE_BYTES', 'CONVERTER_MEMORY', 'CONVERTER_CPUS', 'WATCH_DANMU_API_URL'):
                    if name not in env:
                        os.environ.pop(name, None)
                app = create_app(tmp.name, SECRET, secure=secure)
        finally:
            logger.removeHandler(handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.clients.append(client)
        r = await client.post('/api/admin/setup', json={'code': codes[0], 'password': 'status-password'})
        self.assertEqual(r.status, 200, await r.text())
        # Sent by hand: with COOKIE_SECURE the cookie is `Secure`, which the test client keeps off plain HTTP.
        client.admin_cookie = {'Cookie': 'admin_session=' + r.cookies['admin_session'].value}
        return client

    async def status(self, env, secure=False):
        client = await self.signed_in(env, secure)
        r = await client.get('/api/admin/status', headers=client.admin_cookie)
        self.assertEqual(r.status, 200, await r.text())
        self.assertIn('no-store', r.headers['Cache-Control'])
        return await r.json()

    async def extractor(self):
        """A stand-in for the `network` profile's extractor: it answers its health check."""
        app = web.Application()
        app.router.add_get('/healthz', lambda request: web.json_response({'ok': True, 'busy': False}))
        server = TestServer(app, host='127.0.0.1')
        await server.start_server()
        self.addAsyncCleanup(server.close)
        return str(server.make_url('')).rstrip('/')

    async def test_status_needs_an_admin_session(self):
        client = await self.signed_in(NO_EXTRACTOR)
        client.session.cookie_jar.clear()
        r = await client.get('/api/admin/status', headers={'Cookie': 'admin_session=forged'})
        self.assertEqual(r.status, 401)
        r = await client.get('/api/admin/status')
        self.assertEqual(r.status, 401)
        self.assertEqual(r.headers['X-Cinema-Error'], 'admin_login_required')

    async def test_defaults_without_optional_deployment_settings(self):
        self.assertEqual(await self.status(NO_EXTRACTOR), {
            'https': False, 'network': False, 'danmaku': False, 'reserve_bytes': 2 * 1024**3,
            'converter_memory': '384m', 'converter_cpus': '0.25'})

    async def test_status_follows_the_environment(self):
        env = {'WATCH_EXTRACTOR_URL': await self.extractor(), 'COOKIE_SECURE': 'true',
               'WATCH_DANMU_API_URL': 'http://danmu:9321/' + DANMU_TOKEN, 'RESERVE_BYTES': str(5 * 1024**3),
               'CONVERTER_MEMORY': '1g', 'CONVERTER_CPUS': '1.5'}
        self.assertEqual(await self.status(env, secure=None), {
            'https': True, 'network': True, 'danmaku': True, 'reserve_bytes': 5 * 1024**3,
            'converter_memory': '1g', 'converter_cpus': '1.5'})

    async def test_status_and_page_never_show_secrets(self):
        site_password = 's' * 40
        env = {**NO_EXTRACTOR, 'WATCH_DANMU_API_URL': 'http://danmu:9321/' + DANMU_TOKEN,
               'DANMU_TOKEN': DANMU_TOKEN, 'SITE_PASSWORD': site_password}
        client = await self.signed_in(env)
        status = await (await client.get('/api/admin/status', headers=client.admin_cookie)).text()
        page = await (await client.get('/admin', headers=client.admin_cookie)).text()
        for secret in (SECRET, site_password, DANMU_TOKEN, 'danmu:9321'):
            self.assertNotIn(secret, status)
            self.assertNotIn(secret, page)


if __name__ == '__main__':
    unittest.main()
