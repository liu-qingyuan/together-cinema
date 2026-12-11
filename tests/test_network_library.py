"""The network library (#64): each room keeps one network source, the page its host last
selected, in `network-library.sqlite3`; selecting it again resolves the page anew and picks
the candidate chosen last time. Driven through `/api/network/...` and room WebSockets."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema.external_danmaku import page_key
from cinema.external_media import ExternalMedia, Source, public_url
from cinema.server import create_app

PAGE = 'https://Clips.Example/watch/1#t=5'
OTHER = 'https://other.example/watch/2'


class FixtureMedia(ExternalMedia):
    """Resolves a page to `pages[page_key(url)]` candidates (titles) without contacting it;
    a page in `failures` fails like an unreachable origin."""

    def __init__(self):
        super().__init__('http://unused', 'fixture')
        self.pages, self.failures, self.calls, self.count = {}, {}, [], 0

    async def resolve(self, url, mode):
        public_url(url)
        self.calls.append((url, mode))
        if page_key(url) in self.failures:
            raise RuntimeError(self.failures[page_key(url)])
        found = []
        for index, title in enumerate(self.pages[page_key(url)]):
            self.count += 1
            source_id = f'id{self.count}'
            self.sources[source_id] = Source(source_id, {'url': f'https://cdn.example/{self.count}.mp4?sig=secret',
                                                         'kind': 'mp4', 'title': title}, mode, url, choice=index)
            found.append(self.describe(source_id))
        return found


class NetworkLibraryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        await self.start()

    async def start(self):
        """A watch app on `self.root`; calling it again simulates a watch restart."""
        self.network = FixtureMedia()
        self.network.pages = {page_key(PAGE): ['网页视频 1', '网页视频 2'], page_key(OTHER): ['另一部']}
        with mock.patch.dict(os.environ, {'WATCH_DANMU_API_URL': ''}), \
                mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def resolve(self, page, mode='relay'):
        response = await self.client.post('/api/network/resolve', json={'url': page, 'mode': mode})
        self.assertEqual(response.status, 200, await response.text())
        return [choice['file'] for choice in (await response.json())['choices']]

    async def join(self, room):
        """`(ws, hello)` of a new member of `room`."""
        ws = await self.client.ws_connect('/ws?room=' + room)
        self.addAsyncCleanup(ws.close)
        return ws, await self.event(ws, 'hello')

    async def shelf(self, room):
        ws, hello = await self.join(room)
        await ws.close()
        return hello['network_library']

    async def select(self, ws, file):
        """The room state once `ws` (the host) selected `file`."""
        await ws.send_json({'type': 'control', 'file': file, 'position': 0, 'paused': True})
        while (state := await self.event(ws, 'state')).get('file') != file:
            pass
        return state

    async def shelved(self, ws):
        """The network library entry next announced in a room state."""
        while 'network_library' not in (state := await self.event(ws, 'state')):
            pass
        return state['network_library']

    async def event(self, ws, kind, timeout=2):
        async with asyncio.timeout(timeout):
            while True:
                message = await ws.receive_json()
                if message.get('type') == kind:
                    return message

    async def replay(self, room, status=200):
        response = await self.client.post('/api/network/library/' + room)
        self.assertEqual(response.status, status, await response.text())
        return await response.json() if status == 200 else await response.text()

    async def test_host_selection_is_kept_resolving_alone_or_a_guest_does_not_replace_it(self):
        host, hello = await self.join('ROOMA')
        guest, _ = await self.join('ROOMA')
        self.assertIsNone(hello['network_library'])
        first = await self.resolve(PAGE)
        entry = (await self.select(host, first[1]))['network_library']
        self.assertEqual(entry, {'page': page_key(PAGE), 'title': '网页视频 2', 'mode': 'relay'})
        self.assertEqual(await self.shelved(guest), entry)
        self.assertEqual(await self.shelf('ROOMA'), entry)

        other = await self.resolve(OTHER, 'direct')  # resolved, never selected
        await guest.send_json({'type': 'control', 'file': other[0], 'position': 0, 'paused': True})  # not host
        self.assertNotIn('network_library', await self.select(host, first[1]))
        self.assertEqual(await self.shelf('ROOMA'), entry)

        await self.select(host, other[0])
        self.assertEqual(await self.shelf('ROOMA'),
                         {'page': page_key(OTHER), 'title': '另一部', 'mode': 'direct'})

    async def test_entry_survives_release_leaving_and_restart_then_resolves_the_same_choice(self):
        host, _ = await self.join('ROOMA')
        files = await self.resolve(PAGE)
        await self.select(host, files[1])
        await host.close()
        for file in files:
            await self.network.release(file[4:])  # recycling memory keeps the entry
        await self.client.close()
        await self.start()  # watch restart
        self.network.pages[page_key(PAGE)] = ['网页视频 1', '网页视频 2', '网页视频 3']

        _, hello = await self.join('ROOMA')
        self.assertEqual(hello['network_library'], {'page': page_key(PAGE), 'title': '网页视频 2', 'mode': 'relay'})
        guest_replay = await self.replay('ROOMA')  # any member may resolve
        self.assertEqual(guest_replay['choice']['title'], '网页视频 2')
        self.assertEqual(self.network.calls, [(page_key(PAGE), 'relay')])
        self.assertEqual(set(self.network.sources), {guest_replay['choice']['file'][4:]})  # others released

        self.assertIsNone(await self.shelf('ROOMB'))
        await self.replay('ROOMB', 404)

    async def test_choice_is_found_by_title_then_by_position(self):
        host, _ = await self.join('ROOMA')
        await self.select(host, (await self.resolve(PAGE))[1])
        self.network.pages[page_key(PAGE)] = ['网页视频 2', '网页视频 1']  # reordered
        self.assertEqual((await self.replay('ROOMA'))['choice']['title'], '网页视频 2')
        self.network.pages[page_key(PAGE)] = ['甲', '乙', '丙']  # renamed: same position
        self.assertEqual((await self.replay('ROOMA'))['choice']['title'], '乙')
        self.network.pages[page_key(PAGE)] = ['只剩一个']
        self.assertIn('候选', await self.replay('ROOMA', 502))

    async def test_failed_resolve_reports_the_reason_and_keeps_the_entry(self):
        host, _ = await self.join('ROOMA')
        file = (await self.resolve(PAGE))[1]
        entry = (await self.select(host, file))['network_library']
        self.network.failures[page_key(PAGE)] = '原站返回HTTP 404'
        self.assertIn('原站返回HTTP 404', await self.replay('ROOMA', 502))
        self.assertEqual(await self.shelf('ROOMA'), entry)
        await host.send_json({'type': 'ping'})
        self.assertEqual((await self.event(host, 'state'))['file'], file)  # selection unchanged

    async def test_rooms_keep_their_own_entry_and_signed_media_addresses_are_not_saved(self):
        a, _ = await self.join('ROOMA')
        b, _ = await self.join('ROOMB')
        await self.select(a, (await self.resolve(PAGE))[0])
        await self.select(b, (await self.resolve(OTHER))[0])
        self.assertEqual((await self.shelf('ROOMA'))['page'], page_key(PAGE))
        self.assertEqual((await self.shelf('ROOMB'))['page'], page_key(OTHER))
        self.assertEqual((await self.replay('ROOMB'))['choice']['title'], '另一部')
        saved = (self.root / 'network-library.sqlite3').read_bytes()
        self.assertNotIn(b'cdn.example', saved)
        self.assertNotIn(b'sig=', saved)


    async def test_empty_room_keeps_its_source_within_grace_then_releases_it(self):
        """B: an emptied room keeps its selected source and selection for `RECONNECT_GRACE`
        seconds (shortened here); afterwards both go as before. Unselected candidates keep
        their own 120-second rule."""
        with mock.patch('cinema.server.RECONNECT_GRACE', .8, create=True):
            host, _ = await self.join('ROOMA')
            files = await self.resolve(PAGE)
            await self.select(host, files[1])
            await asyncio.sleep(.5)  # several sweeps of the 0.2-second watchdog see it shown
            await host.close()
            await asyncio.sleep(.5)
            self.assertIn(files[1][4:], self.network.sources)
            back, _ = await self.join('ROOMA')
            self.assertEqual((await self.event(back, 'state'))['file'], files[1])
            await back.close()
            async with asyncio.timeout(3):
                while files[1][4:] in self.network.sources:
                    await asyncio.sleep(.1)
            self.assertIn(files[0][4:], self.network.sources)  # never selected: 120-second rule
            late, _ = await self.join('ROOMA')
            self.assertIsNone((await self.event(late, 'state'))['file'])
            self.assertEqual((await self.shelf('ROOMA'))['title'], '网页视频 2')

if __name__ == '__main__':
    unittest.main()
