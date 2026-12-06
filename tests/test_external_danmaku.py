"""External danmaku for uploaded films, through `/api/library` and `/api/external-danmaku/{name}`
against a local fake danmu_api (tests/fake_danmu_api.py)."""
import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema.server import create_app
from tests.fake_danmu_api import FakeDanmuApi, comment, match

QQ = 'https://v.qq.com/x/cover/mzc002007knmh3g/i0045u918s5.html'
IQIYI = 'https://www.iqiyi.com/v_27d5ltb7u58.html'


class ExternalDanmakuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.danmu = FakeDanmuApi()
        self.danmu_server = TestServer(self.danmu.app, host='127.0.0.1')
        await self.danmu_server.start_server()
        self.addAsyncCleanup(self.danmu_server.close)

    async def start(self, url=None):
        url = self.danmu.base_url(self.danmu_server) if url is None else url
        with mock.patch.dict(os.environ, {'WATCH_DANMU_API_URL': url}):
            self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'TEST'})

    def film(self, name):
        (self.media / name).write_bytes(b'not a real film')
        return name

    async def library(self):
        response = await self.client.get('/api/library')
        self.assertEqual(response.status, 200)
        return await response.json()

    async def external(self, name, status=200):
        response = await self.client.get('/api/external-danmaku/' + name)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def settled(self, *names):
        """Wait until the background match of every film has been recorded; return their states."""
        for _ in range(200):
            with closing(sqlite3.connect(self.root / 'danmaku.sqlite3')) as db:
                states = dict(db.execute('SELECT file,status FROM external_matches'))
            if all(name in states for name in names):
                return [states[name] for name in names]
            await asyncio.sleep(.02)
        self.fail('matching did not finish: ' + repr(states))

    async def requests_settled(self, count):
        for _ in range(200):
            if len(self.danmu.requests) >= count:
                await asyncio.sleep(.05)
                return
            await asyncio.sleep(.02)
        self.fail('danmu_api saw ' + repr(self.danmu.requests))

    async def test_names_are_rewritten_to_season_episode_and_matched_strictly(self):
        self.danmu.matches = {
            '三体 S01E01': match('三体', QQ),
            '庆余年 S02E05': match('庆余年 第二季', QQ + '?ep=5', episode='第5集'),
            '葬送的芙莉莲 S01E03': match('葬送的芙莉莲', IQIYI, '日番', '第3话'),
            '狂飙': match('狂飙', IQIYI),  # no episode: danmu_api silently picks episode 1
            '流浪地球2.2023.2160p.WEB-DL': match('流浪地球2', QQ + '?movie', '电影', '流浪地球2'),
            '进击的巨人 S01E05': match('进击的巨人', '95410005', 'TV动画', '第5话'),  # not an http link
        }
        films = [self.film('a1b2c3d4-三体 第1集.mp4'), self.film('a1b2c3d5-庆余年第二季 第5集.mp4'),
                 self.film('a1b2c3d6-葬送的芙莉莲 第3话.webm'), self.film('a1b2c3d7-狂飙.mp4'),
                 self.film('a1b2c3d8-流浪地球2.2023.2160p.WEB-DL.mp4'), self.film('a1b2c3d9-进击的巨人 S01E05.m4v'),
                 self.film('a1b2c3da-完全不存在的作品 E7.mp4')]
        await self.start()
        self.assertIs((await self.library())['external_danmaku'], True)
        await self.settled(*films)
        states = [(await self.external(name))['status'] for name in films]
        self.assertEqual(states, ['matched', 'matched', 'matched', 'unmatched', 'matched', 'unmatched', 'unmatched'])
        self.assertEqual(sorted(name for kind, name in self.danmu.requests if kind == 'match'), sorted([
            '三体 S01E01', '庆余年 S02E05', '葬送的芙莉莲 S01E03', '狂飙', '流浪地球2.2023.2160p.WEB-DL',
            '进击的巨人 S01E05', '完全不存在的作品 S01E07']))
        tried = len(self.danmu.requests)
        await self.library()  # every film already has a state: nothing is matched again
        await asyncio.sleep(.1)
        self.assertEqual(len(self.danmu.requests), tried)

    async def test_unavailable_danmu_api_records_nothing_and_the_next_list_retries(self):
        film = self.film('0badc0de-三体 第1集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        self.danmu.available = False
        await self.start()
        await self.library()
        await self.requests_settled(1)
        self.assertEqual((await self.external(film))['status'], 'untried')

        self.danmu.available = True
        await self.library()
        self.assertEqual(await self.settled(film), ['matched'])
        self.assertEqual(self.danmu.requests, [('match', '三体 S01E01')] * 2)

    async def test_oversized_match_answer_counts_as_unavailable(self):
        film = self.film('0badc0df-三体 第1集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        await self.start()
        with mock.patch('cinema.external_danmaku.MATCH_BYTES', 64):
            await self.library()
            await self.requests_settled(1)
        self.assertEqual((await self.external(film))['status'], 'untried')

    async def test_comments_are_mapped_sampled_and_only_non_empty_results_cached(self):
        films = [self.film('11111111-三体 第1集.mp4'), self.film('22222222-狂飙 第5集.mp4'),
                 self.film('12121212-庆余年 第2集.mp4')]
        self.danmu.matches = {'三体 S01E01': match('三体', QQ), '狂飙 S01E05': match('狂飙', IQIYI),
                              '庆余年 S01E02': match('庆余年', QQ + '?long')}
        drawn = [comment(1.5, 1, 16777215, '滚动'), comment(2, 4, 16711680, '底部红'),
                 comment(3, 5, 65280, '顶部绿'), comment(4, 0, 255, '零按滚动'), comment(5, 2, 255, '二按滚动')]
        hidden = [comment(6, 7, 16777215, '["0.05","0.1","1-1","4.07","定位"]'), comment(7, 8, 16777215, 'code')]
        long = [comment(i / 1000, 1, 16777215, str(i)) for i in range(45000)]
        self.danmu.comments = {QQ: hidden + drawn, QQ + '?long': long}
        await self.start()
        await self.library()
        await self.settled(*films)

        body = await self.external(films[0])
        self.assertEqual(body['status'], 'matched')
        self.assertEqual(body['title']['anime'], '三体(2023)【国产剧】from tencent')
        self.assertEqual(body['comments'], [
            {'time': 1.5, 'mode': 'scroll', 'color': '#ffffff', 'text': '滚动'},
            {'time': 2.0, 'mode': 'bottom', 'color': '#ff0000', 'text': '底部红'},
            {'time': 3.0, 'mode': 'top', 'color': '#00ff00', 'text': '顶部绿'},
            {'time': 4.0, 'mode': 'scroll', 'color': '#0000ff', 'text': '零按滚动'},
            {'time': 5.0, 'mode': 'scroll', 'color': '#0000ff', 'text': '二按滚动'}])
        self.assertEqual((await self.external(films[0]))['comments'], body['comments'])
        self.assertEqual(self.danmu.requests.count(('comment', QQ)), 1)

        rows = (await self.external(films[2]))['comments']
        self.assertEqual(len(rows), 30000)
        self.assertEqual(rows[0]['text'], '0')
        self.assertGreater(rows[-1]['time'], 44.9)  # sampled across the whole film, not cut off
        self.assertEqual(len({row['text'] for row in rows}), 30000)

        self.assertEqual((await self.external(films[1]))['comments'], [])  # risk control: 200, count 0
        self.danmu.comments[IQIYI] = [comment(1, 1, 16777215, '恢复了')]
        self.assertEqual([row['text'] for row in (await self.external(films[1]))['comments']], ['恢复了'])
        self.assertEqual(self.danmu.requests.count(('comment', IQIYI)), 2)

    async def test_comment_fetches_run_one_at_a_time(self):
        films = [self.film('33333333-三体 第1集.mp4'), self.film('44444444-狂飙 第5集.mp4')]
        self.danmu.matches = {'三体 S01E01': match('三体', QQ), '狂飙 S01E05': match('狂飙', IQIYI)}
        self.danmu.comments = {QQ: [comment(1, 1, 16777215, 'a')], IQIYI: [comment(1, 1, 16777215, 'b')]}
        self.danmu.comment_delay = .2
        await self.start()
        await self.library()
        await self.settled(*films)
        first, second = await asyncio.gather(self.external(films[0]), self.external(films[1]))
        self.assertEqual((first['comments'][0]['text'], second['comments'][0]['text']), ('a', 'b'))
        self.assertEqual(self.danmu.max_comment_requests, 1)

    async def test_unavailable_comment_fetch_is_a_gateway_error(self):
        film = self.film('55555555-三体 第1集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        await self.start()
        await self.library()
        await self.settled(film)
        self.danmu.available = False
        response = await self.client.get('/api/external-danmaku/' + film)
        self.assertEqual(response.status, 502)
        self.assertEqual(response.headers['X-Cinema-Error'], 'external_danmaku_unavailable')

    async def test_deleting_a_film_drops_its_match_and_keeps_shared_cache(self):
        films = [self.film('66666666-三体 第1集.mp4'), self.film('77777777-三体 第1集.mp4')]
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        self.danmu.comments = {QQ: [comment(1, 1, 16777215, '共享')]}
        await self.start()
        await self.library()
        await self.settled(*films)
        await self.external(films[0])
        self.assertEqual((await self.client.delete('/api/library/' + films[0])).status, 200)
        self.assertEqual((await self.client.get('/api/external-danmaku/' + films[0])).status, 404)
        self.assertEqual([row['text'] for row in (await self.external(films[1]))['comments']], ['共享'])
        self.assertEqual(self.danmu.requests.count(('comment', QQ)), 1)

        database = self.root / 'danmaku.sqlite3'
        with sqlite3.connect(database) as db:
            self.assertEqual(db.execute('SELECT file FROM external_matches').fetchall(), [(films[1],)])
        self.assertEqual((await self.client.delete('/api/library/' + films[1])).status, 200)
        with sqlite3.connect(database) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_matches').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_comments').fetchone()[0], 0)

    async def test_unconfigured_reports_disabled_and_sends_nothing(self):
        film = self.film('88888888-三体 第1集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        await self.start(url='')
        self.assertIs((await self.library())['external_danmaku'], False)
        self.assertEqual(await self.external(film), {'enabled': False})
        await asyncio.sleep(.1)
        self.assertEqual(self.danmu.requests, [])

    async def test_external_danmaku_requires_login(self):
        film = self.film('99999999-三体 第1集.mp4')
        await self.start()
        self.client.session.cookie_jar.clear()
        self.assertEqual((await self.client.get('/api/external-danmaku/' + film)).status, 401)
