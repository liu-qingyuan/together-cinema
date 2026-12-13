"""The Rust entry service's relay asks watch to admit each request and lease quota (#90).

watch stays the one owner of network sources, their link secrets and the 24-hour relay quota;
these are the two internal endpoints the gateway calls.
"""
import base64
import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from cinema.external_media import ExternalMedia, Source
from cinema.server import create_app

PASSWORD = 'gateway-relay-test-secret'
KEY = {'X-Relay-Key': hashlib.sha256(('relay-gateway:' + PASSWORD).encode()).hexdigest()}


class GatewayRelay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.media = ExternalMedia('http://unused', PASSWORD, daily_limit=1000)
        with patch('cinema.server.ExternalMedia', return_value=self.media):
            app = create_app(Path(self.root.name), PASSWORD, secure=False)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.source = Source('abc', {'url': 'https://public.example/v.m3u8', 'kind': 'hls',
                                     'headers': {'Referer': 'https://public.example/page'}},
                             'relay', 'https://public.example/page')
        self.media.sources['abc'] = self.source

    async def asyncTearDown(self):
        await self.client.close()
        self.root.cleanup()

    async def open(self, source='abc', key=KEY, **body):
        return await self.client.post('/internal/relay/%s/open' % source, json={'take': 100, **body}, headers=key)

    async def lease(self, source='abc', **body):
        return await self.client.post('/internal/relay/%s/lease' % source, json=body, headers=KEY)

    def signed(self, url):
        encoded = base64.urlsafe_b64encode(url.encode()).decode().rstrip('=')
        return {'u': encoded, 's': hmac.new(self.source.secret, url.encode(), hashlib.sha256).hexdigest()}

    async def test_requires_the_password_derived_key(self):
        for key in [{}, {'X-Relay-Key': '0' * 64}]:
            response = await self.open(key=key)
            self.assertEqual((response.status, response.headers['X-Cinema-Error']), (403, 'http_403'))
        self.assertEqual(self.media.streams, 0)

    async def test_admits_a_source_with_its_target_and_a_quota_lease(self):
        response = await self.open(**self.signed('https://public.example/seg1.ts'))
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {
            'url': 'https://public.example/seg1.ts', 'headers': {'Referer': 'https://public.example/page'},
            'kind': 'hls', 'mode': 'relay', 'secret': self.source.secret.hex(), 'granted': 100})
        self.assertEqual((self.media.bytes_sent, self.media.streams), (100, 1))
        self.assertTrue(self.source.was_active)
        # The unsigned request plays the source's own address.
        self.assertEqual((await (await self.open()).json())['url'], 'https://public.example/v.m3u8')

    async def test_same_refusals_as_the_python_relay(self):
        cases = [(dict(source='gone'), 410, 'source_expired'),
                 (dict(busy=True), 429, 'relay_busy'),
                 (dict(u='_w', s='x'), 400, 'http_400'),
                 (dict(self.signed('https://public.example/a.ts'), u=self.signed('https://public.example/b.ts')['u']),
                  403, 'http_403')]
        for body, status, identifier in cases:
            with self.subTest(identifier):
                response = await self.open(**body)
                self.assertEqual((response.status, response.headers['X-Cinema-Error']), (status, identifier))
        self.media.bytes_sent = 1000
        response = await self.open()
        self.assertEqual((response.status, response.headers['X-Cinema-Error']), (429, 'relay_quota'))
        self.assertEqual(self.media.streams, 0)

    async def test_separate_audio_gets_the_synthesized_master_playlist(self):
        self.source.info.update(url='https://public.example/video.m3u8', audio_url='https://public.example/audio.m3u8',
                                codec='avc1.42C01E', audio_codec='mp4a.40.2')
        body = await (await self.open()).json()
        self.assertEqual(list(body), ['manifest'])
        self.assertIn('CODECS="avc1.42C01E,mp4a.40.2"', body['manifest'])
        self.assertIn('/api/network/abc/play?u=', body['manifest'])
        self.assertEqual((self.media.bytes_sent, self.media.streams), (0, 0))

    async def test_leases_never_exceed_the_quota_and_unused_bytes_return(self):
        await self.open(take=600)
        self.assertEqual(await (await self.lease(take=600)).json(), {'granted': 400})
        self.assertEqual(self.media.bytes_sent, 1000)
        self.assertEqual(await (await self.lease(take=1)).json(), {'granted': 0})
        self.assertEqual(await (await self.lease(give=250, done=True)).json(), {'granted': 0})
        self.assertEqual((self.media.bytes_sent, self.media.streams), (750, 0))
        self.media.bytes_sent = 0  # a quota reset meanwhile never goes below zero
        await self.lease(give=500)
        self.assertEqual(self.media.bytes_sent, 0)

    async def test_a_released_source_ends_its_leases(self):
        await self.open()
        await self.media.release('abc')
        response = await self.lease(take=100, give=30, done=True)
        self.assertEqual((response.status, response.headers['X-Cinema-Error']), (410, 'source_expired'))
        self.assertEqual((self.media.bytes_sent, self.media.streams), (70, 0))
