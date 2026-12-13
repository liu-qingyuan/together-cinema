"""External danmaku for uploaded films, through `/api/library`, `/api/external-danmaku/...`,
`/api/external-danmaku-search` and room WebSockets against a local fake danmu_api
(tests/fake_danmu_api.py)."""
import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema.server import create_app
from cinema.danmaku import DanmakuStore
from cinema.external_danmaku import RETAIN_SECONDS, ExternalDanmaku, search_keyword
from tests.fake_danmu_api import FakeDanmuApi, anime, comment, episode, match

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
                states = dict(db.execute('SELECT key,status FROM external_status'))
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
        self.assertEqual(body['matches'], [{'source': 'tencent', 'anime': '三体(2023)【国产剧】from tencent',
                                            'episode': '【qq】 三体 第1集'}])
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
            self.assertEqual(db.execute('SELECT key FROM external_status').fetchall(), [(films[1],)])
            self.assertEqual(db.execute('SELECT key FROM external_sources').fetchall(), [(films[1],)])
        self.assertEqual((await self.client.delete('/api/library/' + films[1])).status, 200)
        with sqlite3.connect(database) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_status').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_sources').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_comments').fetchone()[0], 0)

    async def test_unconfigured_reports_disabled_and_sends_nothing(self):
        film = self.film('88888888-三体 第1集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        await self.start(url='')
        listed = await self.library()
        self.assertIs(listed['external_danmaku'], False)
        self.assertNotIn('external_status', listed['files'][0])
        self.assertEqual(await self.external(film), {'enabled': False})
        self.assertEqual(await self.matches(film), {'enabled': False})
        response = await self.client.get('/api/external-danmaku-search', params={'keyword': '三体'})
        self.assertEqual(await response.json(), {'enabled': False})
        await asyncio.sleep(.1)
        self.assertEqual(self.danmu.requests, [])

    async def test_external_danmaku_requires_login(self):
        film = self.film('99999999-三体 第1集.mp4')
        await self.start()
        self.client.session.cookie_jar.clear()
        self.assertEqual((await self.client.get('/api/external-danmaku/' + film)).status, 401)
        self.assertEqual((await self.client.get('/api/external-danmaku/' + film + '/matches')).status, 401)
        self.assertEqual((await self.client.post('/api/external-danmaku/' + film + '/matches',
                                                 json={'url': QQ, 'anime': 'a', 'episode': 'b'})).status, 401)
        self.assertEqual((await self.client.delete('/api/external-danmaku/' + film + '/matches/tencent')).status, 401)
        self.assertEqual((await self.client.get('/api/external-danmaku-search', params={'keyword': 'a'})).status, 401)
        self.assertEqual((await self.client.get('/api/external-danmaku-search/5001')).status, 401)
        self.assertEqual(self.danmu.requests, [])

    # -- #42: manual search, choose, append, clear, broadcast, merge --

    async def matches(self, name, status=200):
        response = await self.client.get('/api/external-danmaku/' + name + '/matches')
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def choose(self, name, url, anime='三体(2023)【国产剧】from tencent', episode='第1集', status=200, **headers):
        response = await self.client.post('/api/external-danmaku/' + name + '/matches', headers=headers,
                                          json={'url': url, 'anime': anime, 'episode': episode})
        self.assertEqual(response.status, status, await response.text())
        return response

    async def clear(self, name, source, status=200):
        response = await self.client.delete('/api/external-danmaku/' + name + '/matches/' + source)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def watching(self, room, film):
        """A WebSocket member of `room` (its host) once the room shows `film`."""
        ws = await self.client.ws_connect('/ws?room=' + room)
        self.addAsyncCleanup(ws.close)
        await ws.send_json({'type': 'control', 'file': film, 'position': 0, 'paused': True})
        while (await self.event(ws, 'state')).get('file') != film:
            pass
        return ws

    async def event(self, ws, kind, timeout=2):
        async with asyncio.timeout(timeout):
            while True:
                message = await ws.receive_json()
                if message.get('type') == kind:
                    return message

    async def silent(self, ws, kind, wait=.3):
        with self.assertRaises(TimeoutError):
            await self.event(ws, kind, wait)

    def test_search_keyword_is_the_tidied_title(self):
        self.assertEqual(search_keyword('三体 第1集'), '三体')
        self.assertEqual(search_keyword('庆余年第二季 第5集'), '庆余年')
        self.assertEqual(search_keyword('葬送的芙莉莲 S01E03'), '葬送的芙莉莲')
        self.assertEqual(search_keyword('流浪地球2.2023.2160p.WEB-DL'), '流浪地球2')
        self.assertEqual(search_keyword('Attack_on_Titan.S01E05.1080p'), 'Attack on Titan')
        self.assertEqual(search_keyword('狂飙'), '狂飙')

    async def test_search_lists_candidates_and_only_episodes_with_platform_links(self):
        film = self.film('a1b2c3d4-三体 第1集.mp4')
        self.danmu.animes = {'三体': [anime(5001, '三体', 'tencent', count=3), anime(5002, '三体', 'renren')]}
        self.danmu.episodes = {5001: [episode(10001, '【qq】 三体 第1集', 1, QQ),
                                      episode(10002, '【qq】 三体 第2集', 2, QQ + '?ep=2'),
                                      episode(10003, '【renren】 三体 第3集', 3, '41837-296929'),
                                      episode(10004, '【other】 三体 第4集', 4, 'https://example.com/ep4')]}
        await self.start()
        self.assertEqual(await self.matches(film), {'enabled': True, 'status': 'untried', 'matches': [],
                                                    'keyword': '三体'})
        response = await self.client.get('/api/external-danmaku-search', params={'keyword': ' 三体 '})
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'enabled': True, 'animes': [
            {'id': 5001, 'title': '三体(2023)【国产剧】from tencent', 'source': 'tencent', 'type': '国产剧', 'episodes': 3},
            {'id': 5002, 'title': '三体(2023)【国产剧】from renren', 'source': 'renren', 'type': '国产剧', 'episodes': 1}]})
        response = await self.client.get('/api/external-danmaku-search/5001')
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['episodes'], [
            {'title': '【qq】 三体 第1集', 'number': '1', 'url': QQ, 'source': 'tencent'},
            {'title': '【qq】 三体 第2集', 'number': '2', 'url': QQ + '?ep=2', 'source': 'tencent'}])

        self.danmu.restart()  # anime IDs only live as long as the danmu_api process
        response = await self.client.get('/api/external-danmaku-search/5001')
        self.assertEqual(response.status, 404)
        self.assertEqual(response.headers['X-Cinema-Error'], 'external_danmaku_search_expired')

        for keyword in ('', ' ', 'x' * 101):
            response = await self.client.get('/api/external-danmaku-search', params={'keyword': keyword})
            self.assertEqual(response.status, 400, keyword)
        self.danmu.available = False
        response = await self.client.get('/api/external-danmaku-search', params={'keyword': '三体'})
        self.assertEqual(response.status, 502)
        self.assertEqual(response.headers['X-Cinema-Error'], 'external_danmaku_unavailable')

    async def test_choose_replaces_or_appends_one_match_per_source_and_clear_removes_it(self):
        film = self.film('a1b2c3d4-三体 第1集.mp4')
        await self.start()
        tencent1 = {'source': 'tencent', 'anime': '三体(2023)【国产剧】from tencent', 'episode': '第1集'}
        tencent2 = {**tencent1, 'episode': '第2集'}
        iqiyi = {'source': 'iqiyi', 'anime': '三体 from iqiyi', 'episode': '第1集'}
        response = await self.choose(film, QQ)
        self.assertEqual(await response.json(), {'enabled': True, 'status': 'matched', 'matches': [tencent1],
                                                 'keyword': '三体'})
        await self.choose(film, QQ + '?ep=2', episode='第2集')
        self.assertEqual((await self.matches(film))['matches'], [tencent2])
        await self.choose(film, IQIYI, anime='三体 from iqiyi')
        self.assertEqual((await self.matches(film))['matches'], [iqiyi, tencent2])
        self.assertEqual((await self.external(film))['matches'], [iqiyi, tencent2])

        self.assertEqual((await self.clear(film, 'tencent'))['matches'], [iqiyi])
        cleared = await self.clear(film, 'iqiyi')
        self.assertEqual((cleared['status'], cleared['matches']), ('unmatched', []))
        self.assertEqual((await self.library())['files'][0]['external_status'], 'unmatched')
        await asyncio.sleep(.1)
        self.assertEqual([kind for kind, _ in self.danmu.requests if kind == 'match'], [])  # not matched again

        for url in ('https://example.com/ep1', '41837-296929', 'javascript:alert(1)', 'https://v.qq.com.evil.example/x'):
            response = await self.choose(film, url, status=400)
            self.assertEqual(response.headers['X-Cinema-Error'], 'external_danmaku_link_invalid')
        for body in ({'url': QQ}, {'url': QQ, 'anime': 1, 'episode': 'x'}, {'url': QQ, 'anime': 'a' * 301, 'episode': 'x'}):
            response = await self.client.post('/api/external-danmaku/' + film + '/matches', json=body)
            self.assertEqual(response.status, 400, body)
        await self.choose('ffffffff-不存在.mp4', QQ, status=404)
        await self.choose(film, QQ, status=403, Origin='http://evil.example')
        self.assertEqual((await self.matches(film))['status'], 'unmatched')

    async def test_background_match_never_overrides_a_member_choice(self):
        film = self.film('a1b2c3d4-三体 第1集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        self.danmu.match_delay = .3
        await self.start()
        await self.library()
        await self.requests_settled(1)
        await self.choose(film, IQIYI, anime='三体 from iqiyi')
        await asyncio.sleep(.5)
        self.assertEqual([row['source'] for row in (await self.matches(film))['matches']], ['iqiyi'])

    async def test_changes_are_broadcast_only_to_rooms_showing_the_film(self):
        film, other = self.film('a1b2c3d4-三体 第1集.mp4'), self.film('b1b2c3d4-狂飙 第5集.mp4')
        await self.start()
        showing, elsewhere = await self.watching('ROOMA', film), await self.watching('ROOMB', other)
        await self.choose(film, QQ)
        self.assertEqual(await self.event(showing, 'external_danmaku'), {'type': 'external_danmaku', 'file': film})
        await self.choose(film, IQIYI)
        await self.event(showing, 'external_danmaku')
        await self.clear(film, 'tencent')
        self.assertEqual((await self.event(showing, 'external_danmaku'))['file'], film)
        await self.silent(elsewhere, 'external_danmaku')

    async def test_background_match_is_broadcast_to_rooms_showing_the_film(self):
        film, other = self.film('a1b2c3d4-三体 第1集.mp4'), self.film('b1b2c3d4-狂飙 第5集.mp4')
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        await self.start()
        showing, elsewhere = await self.watching('ROOMA', film), await self.watching('ROOMB', other)
        await self.library()
        self.assertEqual(await self.event(showing, 'external_danmaku'), {'type': 'external_danmaku', 'file': film})
        self.assertEqual(await self.settled(film, other), ['matched', 'unmatched'])
        await self.silent(elsewhere, 'external_danmaku')
        await self.silent(showing, 'external_danmaku')

    async def test_sources_are_merged_deduplicated_and_capped_together(self):
        film, long = self.film('a1b2c3d4-三体 第1集.mp4'), self.film('b1b2c3d4-庆余年 第2集.mp4')
        white = 16777215
        self.danmu.comments = {
            QQ: [comment(1.02, 1, white, '同一条'), comment(2, 1, white, '只在腾讯'), comment(3, 1, white, '相隔')],
            IQIYI: [comment(1.04, 1, white, '同一条'), comment(3.2, 1, white, '相隔'), comment(1, 1, white, '不同内容')],
            QQ + '?long': [comment(i / 1000, 1, white, f'a{i}') for i in range(20000)],
            IQIYI + '?long': [comment(i / 1000 + .0004, 1, white, f'b{i}') for i in range(20000)]}
        await self.start()
        for name, suffix in ((film, ''), (long, '?long')):
            await self.choose(name, QQ + suffix)
            await self.choose(name, IQIYI + suffix)
        rows = (await self.external(film))['comments']  # sources merge by name: iqiyi's copy stays
        self.assertEqual([(row['time'], row['text']) for row in rows],
                         [(1.0, '不同内容'), (1.04, '同一条'), (2.0, '只在腾讯'), (3.0, '相隔'), (3.2, '相隔')])
        rows = (await self.external(long))['comments']
        self.assertEqual(len(rows), 30000)
        self.assertEqual(len({row['text'] for row in rows}), 30000)
        self.assertEqual({row['text'][0] for row in rows}, {'a', 'b'})
        self.assertGreater(rows[-1]['time'], 19.9)  # sampled across the merged film, not cut off
        self.assertEqual(rows, sorted(rows, key=lambda row: row['time']))

    async def test_library_marks_each_film_with_its_match_state(self):
        films = [self.film('a1b2c3d4-三体 第1集.mp4'), self.film('b1b2c3d4-不存在的片 第1集.mp4')]
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        await self.start()
        self.assertEqual([row['external_status'] for row in (await self.library())['files']], ['untried', 'untried'])
        await self.settled(*films)
        self.assertEqual({row['name']: row['external_status'] for row in (await self.library())['files']},
                         {films[0]: 'matched', films[1]: 'unmatched'})

    async def test_single_match_records_of_the_first_version_are_migrated(self):
        films = [self.film('a1b2c3d4-三体 第1集.mp4'), self.film('b1b2c3d4-不存在的片 第1集.mp4')]
        cached = [{'time': 1.0, 'mode': 'scroll', 'color': '#ffffff', 'text': '缓存'}]
        with closing(sqlite3.connect(self.root / 'danmaku.sqlite3')) as db, db:
            db.execute('CREATE TABLE external_matches (file TEXT PRIMARY KEY, status TEXT NOT NULL, '
                       'url TEXT, anime_title TEXT, episode_title TEXT)')
            db.execute('CREATE TABLE external_comments (url TEXT PRIMARY KEY, comments TEXT NOT NULL)')
            db.executemany('INSERT INTO external_matches VALUES(?,?,?,?,?)', [
                (films[0], 'matched', QQ, '三体(2023)【国产剧】from tencent', '【qq】 三体 第1集'),
                (films[1], 'unmatched', None, None, None)])
            db.execute('INSERT INTO external_comments VALUES(?,?)', (QQ, json.dumps(cached)))
        await self.start()
        self.assertEqual(await self.matches(films[0]), {'enabled': True, 'status': 'matched', 'keyword': '三体', 'matches': [
            {'source': 'tencent', 'anime': '三体(2023)【国产剧】from tencent', 'episode': '【qq】 三体 第1集'}]})
        self.assertEqual((await self.matches(films[1]))['status'], 'unmatched')
        self.assertEqual((await self.external(films[0]))['comments'], cached)
        await self.library()
        await asyncio.sleep(.1)
        self.assertEqual(self.danmu.requests, [])
        with closing(sqlite3.connect(self.root / 'danmaku.sqlite3')) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            used = db.execute('SELECT used_at FROM external_comments').fetchone()[0]
        self.assertNotIn('external_matches', tables)
        self.assertAlmostEqual(used, time.time(), delta=60)  # 90 days start at the upgrade

    async def test_comment_cache_unused_for_90_days_is_dropped_and_fetched_again(self):
        film = self.film('c1c2c3c4-三体 第1集.mp4')
        page = 'https://v.qq.com/x/cover/abc/def.html'
        self.danmu.matches = {'三体 S01E01': match('三体', QQ)}
        self.danmu.comments = {QQ: [comment(1, 1, 16777215, '缓存')]}
        await self.start()
        await self.library()
        await self.settled(film)
        members = DanmakuStore(self.root)
        members.add(film, '成员', 1, room='TEST')
        members.add(page, '按网址', 1, room='TEST')
        before = time.time()
        await self.external(film)
        database = self.root / 'danmaku.sqlite3'
        with closing(sqlite3.connect(database)) as db:
            used = db.execute('SELECT used_at FROM external_comments WHERE url=?', (QQ,)).fetchone()[0]
        self.assertGreaterEqual(used, before)
        await asyncio.sleep(.01)
        await self.external(film)  # reading the cache counts as use
        with closing(sqlite3.connect(database)) as db:
            again = db.execute('SELECT used_at FROM external_comments').fetchone()[0]
        self.assertGreater(again, used)
        used = again

        store = ExternalDanmaku('', database, None)
        store.expire(used + RETAIN_SECONDS)  # exactly 90 days: still kept
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_comments').fetchone()[0], 1)
        store.expire(used + RETAIN_SECONDS + 1)
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM external_comments').fetchone()[0], 0)
            # The match is the member's choice, not cache: it stays.
            self.assertEqual(db.execute('SELECT key FROM external_sources').fetchall(), [(film,)])
        # User data in the same database is never touched.
        self.assertEqual([row['text'] for row in members.list(film, 'TEST')], ['成员'])
        self.assertEqual([row['text'] for row in members.list(page, 'TEST')], ['按网址'])
        self.assertEqual(self.danmu.requests.count(('comment', QQ)), 1)
        self.assertEqual([row['text'] for row in (await self.external(film))['comments']], ['缓存'])
        self.assertEqual(self.danmu.requests.count(('comment', QQ)), 2)

    async def test_watch_start_drops_comment_cache_unused_for_90_days(self):
        database = self.root / 'danmaku.sqlite3'
        fresh = [{'time': 1.0, 'mode': 'scroll', 'color': '#ffffff', 'text': '新'}]
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE external_comments (url TEXT PRIMARY KEY, comments TEXT NOT NULL, used_at REAL NOT NULL)')
            db.execute('INSERT INTO external_comments VALUES(?,?,?)', (QQ, '[]', time.time() - RETAIN_SECONDS - 60))
            db.execute('INSERT INTO external_comments VALUES(?,?,?)', (IQIYI, json.dumps(fresh), time.time() - 86400))
        await self.start()
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('SELECT url FROM external_comments').fetchall(), [(IQIYI,)])
