"""OpenSubtitles search and download for subtitle matching (#73), through
`/api/subtitles/{name}/opensubtitles...` against the local fake of tests/fake_opensubtitles.py."""
import asyncio
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from cinema.opensubtitles import moviehash
from cinema.server import create_app
from tests.fake_opensubtitles import FakeOpenSubtitles, result
from tests.test_external_danmaku_network import FixtureMedia

FILM = 'a1b2c3d4-三体 第1集.mp4'
PAGE = 'https://video.example/play/kb5.html'


def reference_hash(data):
    """OpenSubtitles' published algorithm, written out independently of cinema.opensubtitles."""
    total = len(data)
    for block in (data[:65536], data[-65536:]):
        total += sum(int.from_bytes(block[i:i + 8], 'little') for i in range(0, 65536, 8))
    return format(total % 2**64, '016x')


class OpenSubtitlesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake = FakeOpenSubtitles()
        self.fake_server = TestServer(self.fake.app, host='127.0.0.1')
        await self.fake_server.start_server()
        self.addAsyncCleanup(self.fake_server.close)
        self.network = FixtureMedia()
        self.film_bytes = bytes((i * 7 + i // 251) % 256 for i in range(300_000))
        self.hash = reference_hash(self.film_bytes)

    async def start(self, **settings):
        environ = {**self.fake.environ(self.fake_server), **settings}
        with mock.patch.dict(os.environ, environ), mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(self.root, 'opensubtitles-test-123', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        (self.root / 'media' / FILM).write_bytes(self.film_bytes)
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def get(self, path, status=200):
        response = await self.client.get(path)
        self.assertEqual(response.status, status, await response.text())
        return await response.json() if status == 200 else response

    async def search(self, film, keyword, languages=None, status=200):
        query = {'keyword': keyword, **({'languages': languages} if languages else {})}
        response = await self.client.get(f'/api/subtitles/{film}/opensubtitles/search', params=query)
        self.assertEqual(response.status, status, await response.text())
        return await response.json() if status == 200 else response

    async def download(self, film, item, status=201):
        response = await self.client.post(f'/api/subtitles/{film}/opensubtitles', json={
            'file_id': item['file_id'], 'language': item['language'], 'release': item['release']})
        self.assertEqual(response.status, status, await response.text())
        return response

    def searched(self):
        return [params for path, params, _ in self.fake.requests if path == '/subtitles']

    def downloads(self):
        return [body for path, body, _ in self.fake.requests if path == '/download']

    async def tracks(self, film):
        return (await self.get('/api/subtitles/' + film))['tracks']

    async def resolve(self):
        self.network.titles[PAGE] = '狂飙 第5集 - 示例站'
        response = await self.client.post('/api/network/resolve', json={'url': PAGE, 'mode': 'relay'})
        return (await response.json())['choices'][0]['file']

    def test_moviehash_adds_size_and_the_first_and_last_64_kib(self):
        with tempfile.NamedTemporaryFile() as f:
            f.write(self.film_bytes)
            f.flush()
            self.assertEqual(moviehash(f.name), self.hash)
            self.assertRegex(moviehash(f.name), '^[0-9a-f]{16}$')
            f.truncate(100_000)
            self.assertIsNone(moviehash(f.name))

    async def test_a_local_film_is_searched_by_hash_then_by_name_with_editable_words_and_languages(self):
        self.fake.by_hash = {self.hash: [result(101, 'Three.Body.S01E01.WEB', 'en', hash_match=True),
                                         result(102, 'Three.Body.S01E01.chs', 'zh-cn', hash_match=True)]}
        self.fake.by_query = {'三体 s01e01': [result(201, '三体.第1集.简体', 'zh-cn')],
                              'three body': [result(301, 'Three.Body.ja', 'ja'), result(302, 'Three.Body.en', 'en')]}
        await self.start()
        state = await self.get(f'/api/subtitles/{FILM}/opensubtitles')
        self.assertEqual(state, {'enabled': True, 'keyword': '三体 S01E01', 'languages': 'en,zh-cn,zh-tw'})

        found = await self.search(FILM, state['keyword'])
        self.assertEqual((found['by'], [(r['file_id'], r['lang'], r['downloaded']) for r in found['results']]),
                         ('hash', [(101, 'en', False), (102, 'zh', False)]))
        self.assertEqual(self.searched(), [{'languages': 'en,zh-cn,zh-tw', 'moviehash': self.hash}])

        self.fake.by_hash = {}
        found = await self.search(FILM, state['keyword'])
        self.assertEqual((found['by'], [r['release'] for r in found['results']]), ('query', ['三体.第1集.简体']))
        self.assertEqual(self.searched()[1:], [{'languages': 'en,zh-cn,zh-tw', 'moviehash': self.hash},
                                               {'languages': 'en,zh-cn,zh-tw', 'query': '三体 s01e01'}])

        # A changed keyword is searched by name alone, in the languages chosen.
        found = await self.search(FILM, 'Three Body', languages='JA')
        self.assertEqual([r['file_id'] for r in found['results']], [301])
        self.assertEqual(self.searched()[3:], [{'languages': 'ja', 'query': 'three body'}])
        await self.search(FILM, 'Three Body', languages='en,ja')
        self.assertEqual(self.searched()[4:], [{'languages': 'en,ja', 'query': 'three body'}])
        for path, _, headers in self.fake.requests:
            self.assertEqual((headers['Api-Key'], headers['User-Agent']), ('fake-opensubtitles-key', 'TogetherCinema v1'))
        await self.search(FILM, 'x', languages='zh;drop', status=400)
        await self.search(FILM, '', status=400)
        await self.search('gone.mp4', 'x', status=404)

    async def test_a_network_source_is_searched_by_its_tidied_page_title(self):
        self.fake.by_query = {'狂飙': [result(401, 'The.Knockout.E05', 'zh-tw')]}
        await self.start()
        film = await self.resolve()
        state = await self.get(f'/api/subtitles/{film}/opensubtitles')
        self.assertEqual(state['keyword'], '狂飙')
        found = await self.search(film, state['keyword'])
        self.assertEqual((found['by'], [r['file_id'] for r in found['results']]), ('query', [401]))
        self.assertEqual(self.searched(), [{'languages': 'en,zh-cn,zh-tw', 'query': '狂飙'}])

    async def test_a_chosen_result_joins_the_shared_list_once_and_every_room_hears_of_it(self):
        self.fake.by_query = {'三体 s01e01': [result(201, '三体.第1集.简体', 'zh-cn', text='下载的字幕')]}
        await self.start()
        ws = await self.client.ws_connect('/ws?room=OTHER')
        self.addAsyncCleanup(ws.close)
        await ws.send_json({'type': 'control', 'file': FILM, 'position': 0, 'paused': True})
        [item] = (await self.search(FILM, '三体 S01E01'))['results']
        self.assertEqual(self.downloads(), [])  # searching downloads nothing

        response = await self.download(FILM, item)
        data = await response.json()
        self.assertEqual((data['reused'], data['remaining']), (False, 19))
        [track] = data['tracks']
        self.assertEqual((track['label'], track['source'], track['external'], track['lang']),
                         ('中文 · OpenSubtitles · 三体.第1集.简体', 'opensubtitles', True, 'zh'))
        vtt = await (await self.client.get(f'/api/subtitles/{FILM}/{track["id"]}.vtt')).text()
        self.assertTrue(vtt.startswith('WEBVTT') and '下载的字幕' in vtt, vtt)
        async with asyncio.timeout(2):
            while (message := await ws.receive_json()).get('type') != 'subtitles':
                pass
        self.assertEqual(message['file'], FILM)

        again = await (await self.download(FILM, item, status=200)).json()
        self.assertEqual((again['reused'], len(again['tracks'])), (True, 1))
        self.assertEqual(len(self.downloads()), 1)  # the same result never costs a second download
        self.assertEqual(self.downloads()[0]['file_id'], 201)
        self.assertTrue((await self.search(FILM, '三体 S01E01'))['results'][0]['downloaded'])
        self.assertEqual(await self.get(f'/api/subtitles/{FILM}/opensubtitles/quota'), {'remaining': 19})

    async def test_an_exhausted_quota_says_so_and_keeps_nothing(self):
        self.fake.by_query = {'三体 s01e01': [result(201, '三体.简体', 'zh-cn')]}
        self.fake.remaining = 0
        await self.start()
        self.assertEqual(await self.get(f'/api/subtitles/{FILM}/opensubtitles/quota'), {'remaining': 0})
        [item] = (await self.search(FILM, '三体 S01E01'))['results']
        response = await self.download(FILM, item, status=429)
        self.assertEqual(response.headers['X-Cinema-Error'], 'opensubtitles_quota')
        self.assertIn('今日额度已用完', await response.text())
        self.fake.status = 429
        response = await self.search(FILM, '三体 S01E01', status=429)
        self.assertEqual(response.headers['X-Cinema-Error'], 'opensubtitles_quota')
        self.assertEqual(await self.tracks(FILM), [])
        self.assertFalse((self.root / 'subtitles').exists())

    async def test_refused_credentials_and_network_errors_give_the_reason_and_keep_nothing(self):
        self.fake.by_query = {'三体 s01e01': [result(201, '三体.简体', 'zh-cn')]}
        await self.start(OPENSUBTITLES_PASSWORD='wrong')
        [item] = (await self.search(FILM, '三体 S01E01'))['results']  # searching needs only the key
        for response in (await self.download(FILM, item, status=502),
                         await self.get(f'/api/subtitles/{FILM}/opensubtitles/quota', status=502)):
            self.assertEqual(response.headers['X-Cinema-Error'], 'opensubtitles_auth')
            self.assertIn('invalid username/password', await response.text())
        await self.client.close()

        await self.start(OPENSUBTITLES_API_KEY='wrong-key')
        response = await self.search(FILM, '三体 S01E01', status=502)
        self.assertEqual(response.headers['X-Cinema-Error'], 'opensubtitles_auth')
        self.assertIn('cannot consume', await response.text())
        await self.client.close()

        with socket.socket() as closed:
            closed.bind(('127.0.0.1', 0))
            port = closed.getsockname()[1]
        await self.start(OPENSUBTITLES_API_URL=f'http://127.0.0.1:{port}/api/v1')
        response = await self.download(FILM, item, status=502)
        self.assertEqual(response.headers['X-Cinema-Error'], 'opensubtitles_unavailable')
        self.assertTrue(await response.text())
        self.assertEqual(await self.tracks(FILM), [])
        self.assertFalse((self.root / 'subtitles').exists())

    async def test_an_expired_token_is_renewed_once(self):
        await self.start()
        self.assertEqual(await self.get(f'/api/subtitles/{FILM}/opensubtitles/quota'), {'remaining': 20})
        self.fake.tokens.clear()
        self.assertEqual(await self.get(f'/api/subtitles/{FILM}/opensubtitles/quota'), {'remaining': 20})
        self.assertEqual([path for path, _, _ in self.fake.requests],
                         ['/login', '/infos/user', '/infos/user', '/login', '/infos/user'])

    async def test_without_settings_search_is_off_and_upload_still_works(self):
        for missing in ('OPENSUBTITLES_API_KEY', 'OPENSUBTITLES_USERNAME', 'OPENSUBTITLES_PASSWORD'):
            with self.subTest(missing):
                await self.start(**{missing: ''})
                self.assertEqual(await self.get(f'/api/subtitles/{FILM}/opensubtitles'), {'enabled': False})
                await self.search(FILM, '三体', status=404)
                await self.download(FILM, {'file_id': 1, 'language': 'en', 'release': 'x'}, status=404)
                await self.get(f'/api/subtitles/{FILM}/opensubtitles/quota', status=404)
                form = FormData()
                form.add_field('file', b'1\n00:00:01,000 --> 00:00:02,000\nhi\n', filename='up.en.srt')
                response = await self.client.post('/api/subtitles/' + FILM, data=form)
                self.assertEqual(response.status, 201, await response.text())
                await self.client.close()
        self.assertEqual(self.fake.requests, [])


if __name__ == '__main__':
    unittest.main()
