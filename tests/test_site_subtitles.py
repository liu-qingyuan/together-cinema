"""A network source's own subtitles (#74): yt-dlp's human-made `subtitles` of a page join its
shared subtitle list as `网站 · <语言>`, through `/api/network/resolve` and `/api/subtitles/*`;
`automatic_captions` never do. The page and its subtitle files are local fixtures."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema.external_media import ExternalMedia, Source, public_url
from cinema.extractor import Extractor
from cinema.server import create_app

PAGE = 'https://www.youtube.com/watch?v=abcdefghijk'
VTT = 'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n{}\n'
SRT = '1\n00:00:01,000 --> 00:00:02,000\n{}\n'
FORMATS = [{'url': 'https://cdn.example/v.mp4', 'protocol': 'https', 'vcodec': 'avc1.4D401E',
            'acodec': 'mp4a.40.2', 'height': 360, 'width': 640}]


def info(subtitles=None, automatic=None):
    """yt-dlp's `--dump-single-json` of the fixture page."""
    return {'id': 'abcdefghijk', 'title': 'Fixture film', 'formats': FORMATS,
            'subtitles': subtitles or {}, 'automatic_captions': automatic or {}}


def track(ext, url):
    return {'ext': ext, 'url': url, 'name': 'fixture'}


class SiteMedia(ExternalMedia):
    """Resolves a page as the extractor does from `infos[page]`; serves `files` by address."""

    def __init__(self):
        super().__init__('http://unused', 'fixture')
        self.infos, self.files, self.fetched = {}, {}, []
        self.count = 0

    async def resolve(self, url, mode):
        public_url(url)
        described = []
        for choice in Extractor.candidates(self.infos[url]):
            self.count += 1
            source_id = f'id{self.count}'
            self.sources[source_id] = Source(source_id, choice, mode, url)
            described.append(self.describe(source_id))
        return described

    async def subtitle_file(self, url, limit=2 * 1024**2):
        public_url(url)
        self.fetched.append(url)
        if url not in self.files:
            raise ValueError('HTTP 404')
        return self.files[url]


class SiteSubtitleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.network = SiteMedia()
        with mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(self.root, 'site-subtitle-123456', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def resolve(self, page=PAGE):
        response = await self.client.post('/api/network/resolve', json={'url': page, 'mode': 'relay'})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['choices'][0]['file']

    async def tracks(self, file):
        response = await self.client.get('/api/subtitles/' + file)
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['tracks']

    async def settled(self, file, count):
        for _ in range(150):
            found = await self.tracks(file)
            if len(found) >= count:
                return found
            await asyncio.sleep(.02)
        self.fail(f'site subtitles did not arrive: {found}')

    async def test_human_made_site_subtitles_join_the_page_list_and_can_be_read(self):
        self.network.infos[PAGE] = info(
            {'en': [track('json3', 'https://subs.example/en.json3'), track('vtt', 'https://subs.example/en.vtt')],
             'zh-Hans': [track('srv3', 'https://subs.example/zh.srv3'), track('srt', 'https://subs.example/zh.srt')]},
            {'fr': [track('vtt', 'https://subs.example/auto-fr.vtt')]})
        self.network.files = {'https://subs.example/en.vtt': VTT.format('Hello from the site').encode(),
                              'https://subs.example/zh.srt': SRT.format('网站字幕').encode('gbk')}
        ws = await self.client.ws_connect('/ws?room=SITE')
        self.addAsyncCleanup(ws.close)
        file = await self.resolve()
        await ws.send_json({'type': 'control', 'file': file, 'position': 0, 'paused': True})
        found = await self.settled(file, 2)
        self.assertEqual(sorted(t['label'] for t in found), ['网站 · English', '网站 · 中文 · zh-Hans'])
        self.assertEqual({(t['source'], t['external'], t['format']) for t in found}, {('site', False, 'vtt')})
        texts = {}
        for row in found:
            response = await self.client.get(f'/api/subtitles/{file}/{row["id"]}.vtt')
            self.assertEqual(response.status, 200)
            texts[row['lang']] = await response.text()
        self.assertIn('Hello from the site', texts['en'])
        self.assertIn('网站字幕', texts['zh'])
        self.assertTrue(texts['zh'].startswith('WEBVTT'))
        self.assertEqual(sorted(self.network.fetched), ['https://subs.example/en.vtt', 'https://subs.example/zh.srt'])
        response = await self.client.delete(f'/api/subtitles/{file}/{found[0]["id"]}')
        self.assertEqual((response.status, response.headers['X-Cinema-Error']), (403, 'subtitle_embedded'))
        # The room showing the page heard of its new subtitles.
        async with asyncio.timeout(2):
            while (await ws.receive_json()).get('type') != 'subtitles':
                pass
        # The same page resolved again under a new `net:` ID keeps one copy, fetched once.
        again = await self.resolve()
        self.assertNotEqual(again, file)
        await asyncio.sleep(.2)
        self.assertEqual([t['id'] for t in await self.tracks(again)], [t['id'] for t in found])
        self.assertEqual(len(self.network.fetched), 2)

    async def test_only_automatic_captions_leave_the_list_unchanged(self):
        self.network.infos[PAGE] = info(automatic={'en': [track('vtt', 'https://subs.example/auto-en.vtt')]})
        self.network.files = {'https://subs.example/auto-en.vtt': VTT.format('auto').encode()}
        file = await self.resolve()
        await asyncio.sleep(.2)
        self.assertEqual(await self.tracks(file), [])
        self.assertEqual(self.network.fetched, [])
        self.assertFalse((self.root / 'page-subtitles').exists())

    async def test_a_page_without_any_subtitles_resolves_as_before(self):
        self.network.infos[PAGE] = info()
        file = await self.resolve()
        await asyncio.sleep(.1)
        self.assertEqual(await self.tracks(file), [])
        self.assertEqual(self.network.fetched, [])

    async def test_a_subtitle_that_fails_is_skipped_and_the_others_still_join(self):
        self.network.infos[PAGE] = info({'en': [track('vtt', 'https://subs.example/missing.vtt')],
                                         'ja': [track('vtt', 'https://subs.example/broken.vtt')],
                                         'ko': [track('vtt', 'https://subs.example/ko.vtt')]})
        self.network.files = {'https://subs.example/broken.vtt': b'no cues here',
                              'https://subs.example/ko.vtt': VTT.format('안녕').encode()}
        file = await self.resolve()
        await self.settled(file, 1)
        await asyncio.sleep(.1)
        self.assertEqual([t['label'] for t in await self.tracks(file)], ['网站 · 한국어'])


class ChooseTests(unittest.TestCase):
    def test_one_convertible_format_per_language_at_most_eight_chinese_and_english_first(self):
        from cinema.site_subtitles import choose
        languages = ['de', 'fr', 'es', 'it', 'pt', 'ru', 'ja', 'ko', 'en', 'zh-Hant']
        subtitles = {key: [track('ttml', f'https://s.example/{key}.ttml'), track('srt', f'https://s.example/{key}.srt'),
                           track('vtt', f'https://s.example/{key}.vtt')] for key in languages}
        subtitles['live_chat'] = [track('json', 'https://s.example/chat.json')]
        subtitles['nl'] = [track('json3', 'https://s.example/nl.json3')]  # no convertible format
        subtitles['sv'] = [track('vtt', 'http://s.example/sv.vtt')]  # not HTTPS
        chosen = choose({'subtitles': subtitles, 'automatic_captions': {'zh': [track('vtt', 'https://s.example/a.vtt')]}})
        self.assertEqual([t['key'] for t in chosen], ['zh-Hant', 'en', 'de', 'fr', 'es', 'it', 'pt', 'ru'])
        self.assertEqual({t['ext'] for t in chosen}, {'vtt'})
        self.assertEqual(choose({'subtitles': {'en': [track('ass', 'https://s.example/en.ass'),
                                                       track('srt', 'https://s.example/en.srt')]}})[0]['ext'], 'srt')

    def test_site_subtitle_downloads_only_reach_public_https_addresses(self):
        media = ExternalMedia('http://unused', 'fixture')
        for url in ('http://subs.example/en.vtt', 'https://127.0.0.1/en.vtt', 'https://intranet.local/en.vtt'):
            with self.assertRaises(ValueError):
                asyncio.run(media.subtitle_file(url))


if __name__ == '__main__':
    unittest.main()
