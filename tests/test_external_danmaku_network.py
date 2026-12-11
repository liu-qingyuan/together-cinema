"""External danmaku for network sources (#43), through `/api/network/resolve`, room
WebSockets and `/api/external-danmaku/net:<id>...` against the local fake danmu_api.

A network source's record key is its page address, normalised; `net:` IDs are random and
change every time the page is resolved."""
import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema.external_danmaku import page_key
from cinema.external_media import ExternalMedia, Source, public_url
from cinema.server import create_app
from tests.fake_danmu_api import FakeDanmuApi, comment, match

QQ = 'https://v.qq.com/x/cover/mzc002007knmh3g/i0045u918s5.html'
IQIYI = 'https://www.iqiyi.com/v_27d5ltb7u58.html'


class FixtureMedia(ExternalMedia):
    """Resolves a page to one source titled `titles[page]`, without contacting the page."""

    def __init__(self):
        super().__init__('http://unused', 'fixture')
        self.titles = {}
        self.count = 0

    async def resolve(self, url, mode):
        public_url(url)
        self.count += 1
        source_id = f'id{self.count}'
        self.sources[source_id] = Source(source_id, {'url': 'https://cdn.example/v.mp4', 'kind': 'mp4',
                                                     'title': self.titles[url]}, mode, url)
        return [self.describe(source_id)]


class NetworkExternalDanmakuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.danmu = FakeDanmuApi()
        self.danmu_server = TestServer(self.danmu.app, host='127.0.0.1')
        await self.danmu_server.start_server()
        self.addAsyncCleanup(self.danmu_server.close)
        self.network = FixtureMedia()
        with mock.patch.dict(os.environ, {'WATCH_DANMU_API_URL': self.danmu.base_url(self.danmu_server)}), \
                mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def resolve(self, page, title):
        self.network.titles[page] = title
        response = await self.client.post('/api/network/resolve', json={'url': page, 'mode': 'relay'})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['choices'][0]['file']

    async def watching(self, room, file):
        """A WebSocket member of `room` (its host) once the room shows `file`."""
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

    async def settled(self, *keys):
        for _ in range(200):
            with closing(sqlite3.connect(self.root / 'danmaku.sqlite3')) as db:
                states = dict(db.execute('SELECT key,status FROM external_status'))
            if all(key in states for key in keys):
                return [states[key] for key in keys]
            await asyncio.sleep(.02)
        self.fail('matching did not finish: ' + repr(states))

    async def external(self, file, path='', status=200):
        response = await self.client.get('/api/external-danmaku/' + file + path)
        self.assertEqual(response.status, status, await response.text())
        return await response.json() if status == 200 else None

    def test_page_key_lowercases_scheme_and_host_drops_fragment_keeps_query(self):
        self.assertEqual(page_key('HTTPS://WWW.Bilibili.COM/video/BV1GJ411x7h7?p=2#t=30'),
                         'https://www.bilibili.com/video/BV1GJ411x7h7?p=2')
        self.assertEqual(page_key('https://Example.com/Play/Ep.html'), 'https://example.com/Play/Ep.html')
        self.assertNotEqual(page_key('https://www.bilibili.com/video/BV1?p=1'),
                            page_key('https://www.bilibili.com/video/BV1?p=2'))

    async def test_recognized_platform_page_is_matched_by_its_link_and_the_room_reads_it(self):
        file = await self.resolve(QQ + '#frag', '三体 第1集_腾讯视频 · 片源1')
        self.danmu.comments = {QQ: [comment(1, 5, 16711680, '平台弹幕')]}
        ws = await self.watching('ROOMA', file)
        self.assertEqual(await self.event(ws, 'external_danmaku'), {'type': 'external_danmaku', 'file': file})
        self.assertEqual(await self.settled(QQ), ['matched'])
        body = await self.external(file)
        self.assertEqual((body['status'], [row['source'] for row in body['matches']]), ('matched', ['tencent']))
        self.assertEqual(body['comments'], [{'time': 1.0, 'mode': 'top', 'color': '#ff0000', 'text': '平台弹幕'}])
        self.assertEqual(self.danmu.requests, [('comment', QQ)])  # by link, never `match`

    async def test_other_pages_are_matched_by_tidied_title_and_their_links_never_leave(self):
        pages = {'https://www.example-tv.com/play/88.html?ep=5': '庆余年第二季 第5集_某某影视 · 片源1',
                 'https://another.example/v/1#top': '【4K】三体 第1集-高清在线观看 · 片源2',
                 'https://news.qq.com/a/20230101': '狂飙 - 腾讯新闻',
                 'https://plain.example/watch': '网页视频 1'}
        self.danmu.matches = {'庆余年 S02E05': match('庆余年 第二季', QQ + '?ep=5', episode='第5集'),
                              '三体 S01E01': match('三体', IQIYI),
                              '狂飙': match('狂飙', IQIYI + '?kb')}  # no episode: rejected
        files = [await self.resolve(page, title) for page, title in pages.items()]
        for index, file in enumerate(files):
            await self.watching(f'ROOM{index}', file)
        keys = [page_key(page) for page in pages]
        self.assertEqual(await self.settled(*keys), ['matched', 'matched', 'unmatched', 'unmatched'])
        self.assertEqual(sorted(name for kind, name in self.danmu.requests if kind == 'match'),
                         sorted(['庆余年 S02E05', '三体 S01E01', '狂飙']))  # placeholder title: no request
        sent = repr(self.danmu.requests)
        for page in pages:
            self.assertNotIn(page_key(page), sent)
            self.assertNotIn(page.split('://')[1].split('/')[0], sent)
        state = await self.external(files[0], '/matches')
        self.assertEqual(([row['source'] for row in state['matches']], state['keyword']), (['tencent'], '庆余年'))

    async def test_resolving_the_same_page_again_keeps_its_match(self):
        page = 'https://www.example-tv.com/play/1.html'
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        self.danmu.comments = {QQ: [comment(1, 1, 16777215, '沿用')]}
        first = await self.resolve(page, '三体 第1集 · 片源1')
        await self.watching('ROOMA', first)
        self.assertEqual(await self.settled(page), ['matched'])
        await self.network.release(first[4:])  # recycling the source keeps the record

        second = await self.resolve('HTTPS://WWW.Example-TV.com/play/1.html#again', '三体 第1集 · 片源1')
        self.assertNotEqual(first, second)
        await self.watching('ROOMB', second)
        body = await self.external(second)
        self.assertEqual((body['status'], [row['text'] for row in body['comments']]), ('matched', ['沿用']))
        await asyncio.sleep(.1)
        self.assertEqual([kind for kind, _ in self.danmu.requests].count('match'), 1)
        await self.external(first, status=404)  # a released `net:` ID is unknown

    async def test_members_choose_matches_of_a_network_source_like_a_film(self):
        page = 'https://plain.example/watch'
        file = await self.resolve(page, '网页视频 1')
        ws = await self.watching('ROOMA', file)
        self.assertEqual(await self.settled(page), ['unmatched'])
        state = await self.external(file, '/matches')
        self.assertEqual((state['status'], state['matches']), ('unmatched', []))
        response = await self.client.post('/api/external-danmaku/' + file + '/matches',
                                          json={'url': IQIYI, 'anime': '三体 from iqiyi', 'episode': '第1集'})
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(await self.event(ws, 'external_danmaku'), {'type': 'external_danmaku', 'file': file})
        self.assertEqual((await self.external(file, '/matches'))['status'], 'matched')
        response = await self.client.delete('/api/external-danmaku/' + file + '/matches/iqiyi')
        self.assertEqual(response.status, 200)
        self.assertEqual((await self.external(file, '/matches'))['status'], 'unmatched')
        await self.external('net:unknown', status=404)


    async def test_after_a_watch_restart_members_read_the_match_and_a_stale_id_is_refused_cleanly(self):
        """A watch restart forgets every `net:` ID. The room's network library entry, played
        again, gets a new ID whose page keeps its match, so a member joining afterwards reads the
        external comments; the old ID is refused (404 or a danmaku error), never a server error."""
        page = 'https://www.bhtv-fixture.com/vodplay/363-1-1.html'
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        self.danmu.comments = {QQ: [comment(1, 1, 16777215, '重启后')]}
        old = await self.resolve(page, '三体 第1集 · 片源1')
        host = await self.watching('ROOMA', old)
        self.assertEqual(await self.settled(page), ['matched'])
        await host.close()
        await self.client.close()
        self.network = FixtureMedia()
        self.network.count = 100  # real IDs are random: never the old one again
        self.network.titles[page] = '三体 第1集 · 片源1'
        with mock.patch.dict(os.environ, {'WATCH_DANMU_API_URL': self.danmu.base_url(self.danmu_server)}), \
                mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'ROOMA'})

        await self.external(old, status=404)
        self.assertEqual((await self.client.get('/api/danmaku/' + old + '?room=ROOMA')).status, 404)
        response = await self.client.post('/api/network/library/ROOMA')
        self.assertEqual(response.status, 200, await response.text())
        new = (await response.json())['choice']['file']
        host = await self.watching('ROOMA', new)
        member = await self.client.ws_connect('/ws?room=ROOMA')
        self.addAsyncCleanup(member.close)
        self.assertEqual((await self.event(member, 'state'))['file'], new)
        body = await self.external(new)
        self.assertEqual((body['status'], [row['text'] for row in body['comments']]), ('matched', ['重启后']))
        await member.send_json({'type': 'danmaku', 'file': old, 'text': '旧编号'})
        self.assertEqual((await self.event(member, 'error'))['code'], 'danmaku_invalid')
        await member.send_json({'type': 'danmaku', 'file': new, 'text': '新编号'})
        self.assertEqual((await self.event(member, 'danmaku'))['comment']['text'], '新编号')

if __name__ == '__main__':
    unittest.main()
