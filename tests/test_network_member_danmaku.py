"""Member danmaku of network sources (#65), through `/api/network/resolve`, room WebSockets
and `/api/danmaku/net:<id>`: kept by the normalised page address, shared by every room, so
a page resolved again under a new `net:` ID shows the comments sent before."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema.server import create_app
from tests.test_external_danmaku_network import FixtureMedia

PAGE = 'https://Example.com/play/ep1.html'
OTHER = 'https://example.com/play/ep2.html'


class NetworkMemberDanmakuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.network = FixtureMedia()
        with mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(Path(tmp.name), 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def resolve(self, page):
        self.network.titles[page] = '网页视频 1'
        response = await self.client.post('/api/network/resolve', json={'url': page, 'mode': 'relay'})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['choices'][0]['file']

    async def watching(self, room, file):
        ws = await self.client.ws_connect('/ws?room=' + room)
        self.addAsyncCleanup(ws.close)
        await ws.send_json({'type': 'control', 'file': file, 'position': 0, 'paused': True})
        while (await self.event(ws, 'state')).get('file') != file:
            pass
        return ws

    async def event(self, ws, kind, timeout=2):
        async with asyncio.timeout(timeout):
            while True:
                message = await ws.receive_json()
                if message.get('type') == kind:
                    return message

    async def history(self, file, room):
        response = await self.client.get(f'/api/danmaku/{file}?room={room}')
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['comments']

    async def test_a_page_resolved_again_reads_and_sends_the_same_comments_in_every_room(self):
        first = await self.resolve(PAGE)
        again = await self.resolve('HTTPS://example.COM/play/ep1.html#t=30')
        self.assertNotEqual(first, again)
        a = await self.watching('AA', first)
        b = await self.watching('BB', again)

        await a.send_json({'type': 'danmaku', 'file': first, 'text': 'hello'})
        sent = await self.event(a, 'danmaku')
        self.assertEqual(sent['file'], first)
        seen = await self.event(b, 'danmaku')
        self.assertEqual((seen['file'], seen['comment']), (again, sent['comment']))
        for file, room in ((first, 'AA'), (again, 'AA'), (again, 'BB'), (first, 'CC')):
            self.assertEqual(await self.history(file, room), [sent['comment']])

        await b.send_json({'type': 'danmaku', 'file': again, 'text': 'reply'})
        reply = (await self.event(b, 'danmaku'))['comment']
        echoed = await self.event(a, 'danmaku')
        self.assertEqual((echoed['file'], echoed['comment']), (first, reply))
        self.assertEqual(await self.history(first, 'AA'), [sent['comment'], reply])

    async def test_another_page_keeps_its_own_comments_and_the_old_page_keeps_its(self):
        first = await self.resolve(PAGE)
        a = await self.watching('AA', first)
        await a.send_json({'type': 'danmaku', 'file': first, 'text': 'old page'})
        old = (await self.event(a, 'danmaku'))['comment']

        other = await self.resolve(OTHER)
        await a.send_json({'type': 'control', 'file': other, 'position': 0, 'paused': True})
        while (await self.event(a, 'state')).get('file') != other:
            pass
        self.assertEqual(await self.history(other, 'AA'), [])

        back = await self.resolve(PAGE)
        self.assertEqual(await self.history(back, 'AA'), [old])
