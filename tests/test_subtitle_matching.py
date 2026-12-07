"""Subtitle matching (#70): members upload SRT / ASS / SSA / VTT subtitles into the shared
subtitle list of a local film or of a network source's page, through `/api/subtitles/*`;
rooms showing the film hear `{type: 'subtitles'}`."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from cinema.server import create_app
from tests.test_external_danmaku_network import FixtureMedia

PAGE = 'https://Example.com/play/ep1.html'
OTHER = 'https://example.com/play/ep2.html'
SRT = '1\n00:00:01,000 --> 00:00:02,500\n{}\n\n2\n00:00:03,000 --> 00:00:04,000\n第二行\n'
ASS = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\an8\\c&H00FFFF&}{}
"""


class SubtitleMatchingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.network = FixtureMedia()
        with mock.patch('cinema.server.ExternalMedia', return_value=self.network):
            self.client = TestClient(TestServer(create_app(self.root, 'subtitle-match-123456', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        (self.root / 'media/clip.mp4').write_bytes(b'clip')
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def upload(self, film, name, body, lang=None, status=201):
        form = FormData(quote_fields=False)  # raw UTF-8 file names, as browsers send them
        form.add_field('file', body if isinstance(body, bytes) else body.encode(), filename=name)
        if lang:
            form.add_field('lang', lang)
        response = await self.client.post('/api/subtitles/' + film, data=form)
        self.assertEqual(response.status, status, await response.text())
        return response

    async def tracks(self, film):
        response = await self.client.get('/api/subtitles/' + film)
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['tracks']

    async def vtt(self, film, track):
        response = await self.client.get(f'/api/subtitles/{film}/{track["id"]}.vtt')
        self.assertEqual(response.status, 200)
        return await response.text()

    async def resolve(self, page):
        self.network.titles[page] = '网页视频 1'
        response = await self.client.post('/api/network/resolve', json={'url': page, 'mode': 'relay'})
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

    async def test_every_format_and_chinese_encoding_becomes_utf8_vtt(self):
        cases = [('三体.chs.srt', SRT.format('字幕测试').encode('gbk'), '字幕测试', 'zh'),
                 ('三體.cht.srt', SRT.format('這是繁體字幕，我們一起看電影').encode('big5'), '這是繁體字幕，我們一起看電影', 'zh'),
                 ('movie.en.srt', ('﻿' + SRT.format('Hello')).encode('utf-8'), 'Hello', 'en'),
                 ('utf16.srt', SRT.format('宽字符').encode('utf-16'), '宽字符', 'und'),
                 ('styled.ass', ASS.replace('{}', '样式丢失\\N第二行', 1).encode('gbk'), '样式丢失\n第二行', 'und'),
                 ('old.ssa', ASS.replace('v4.00+', 'v4.00').replace('[V4+ Styles]', '[V4 Styles]')
                  .replace('{}', 'SSA line', 1).encode(), 'SSA line', 'und'),
                 ('web.vtt', 'WEBVTT\n\n00:01.000 --> 00:02.000\nVTT 行\n'.encode(), 'VTT 行', 'und')]
        for name, body, text, lang in cases:
            with self.subTest(name):
                await self.upload('clip.mp4', name, body)
                track = (await self.tracks('clip.mp4'))[-1]
                self.assertEqual((track['lang'], track['source'], track['external'], track['format']),
                                 (lang, 'upload', True, 'vtt'))
                self.assertEqual(track['title'], name)
                vtt = await self.vtt('clip.mp4', track)
                self.assertTrue(vtt.startswith('WEBVTT'), vtt)
                self.assertIn(text, vtt)
                self.assertIn('00:01.000 --> 00:02.', vtt)
                self.assertNotIn('\\an8', vtt)
        self.assertEqual(len(await self.tracks('clip.mp4')), len(cases))

    async def test_names_show_language_and_source_and_a_chosen_language_wins(self):
        await self.upload('clip.mp4', 'movie.srt', SRT.format('x'), lang='ja')
        folder = self.root / 'subtitles/clip.mp4'
        manifest = (folder / 'tracks.json').read_text()
        # as extract_subtitles writes them: the title tag, else a language name
        embedded = [{'id': '2', 'label': '中文字幕', 'lang': 'zh', 'default': True},
                    {'id': '3', 'label': 'English', 'lang': 'en'}, {'id': '4', 'label': '简中特效', 'lang': 'zh'}]
        (folder / 'tracks.json').write_text(manifest.replace('{"tracks": [', '{"tracks": [' + ', '.join(
            json.dumps(row, ensure_ascii=False) for row in embedded) + ', '))
        for row in embedded:
            (folder / (row['id'] + '.vtt')).write_text('WEBVTT\n\n00:01.000 --> 00:02.000\n内嵌\n')
        tracks = await self.tracks('clip.mp4')
        self.assertEqual([(t['label'], t['title'], t['source'], t['external']) for t in tracks],
                         [('内嵌 · 中文', '', 'embedded', False), ('内嵌 · English', '', 'embedded', False),
                          ('内嵌 · 中文 · 简中特效', '简中特效', 'embedded', False),
                          ('日本語 · 上传 · movie.srt', 'movie.srt', 'upload', True)])

    async def test_too_large_or_unreadable_files_are_refused_with_a_reason_and_not_kept(self):
        refused = [('big.srt', b'1' * (2 * 1024**2 + 1), 413, 'subtitle_too_large'),
                   ('notes.txt', SRT.format('x').encode(), 400, 'subtitle_type'),
                   ('empty.srt', b'hello, no cues here', 422, 'subtitle_invalid'),
                   ('binary.srt', bytes(range(256)) * 8, 422, 'subtitle_encoding')]
        for name, body, status, code in refused:
            with self.subTest(name):
                response = await self.upload('clip.mp4', name, body, status=status)
                self.assertEqual(response.headers['X-Cinema-Error'], code)
                self.assertTrue(await response.text())
        self.assertEqual(await self.tracks('clip.mp4'), [])
        self.assertEqual(sorted(p.name for p in (self.root / 'subtitles').rglob('*') if p.is_file()), [])

    async def test_network_subtitles_follow_the_page_address_and_outlive_another_page(self):
        first = await self.resolve(PAGE)
        await self.upload(first, 'ep1.zh.srt', SRT.format('网页字幕'))
        again = await self.resolve('HTTPS://example.COM/play/ep1.html#t=30')
        self.assertNotEqual(first, again)
        [track] = await self.tracks(again)
        self.assertEqual((track['label'], track['external']), ('中文 · 上传 · ep1.zh.srt', True))
        self.assertIn('网页字幕', await self.vtt(again, track))

        other = await self.resolve(OTHER)
        self.assertEqual(await self.tracks(other), [])
        self.assertEqual(len(await self.tracks(await self.resolve(PAGE))), 1)

    async def test_every_room_showing_the_film_hears_of_a_change(self):
        first = await self.resolve(PAGE)
        again = await self.resolve(PAGE)
        local, a, b = await self.watching('AA', 'clip.mp4'), await self.watching('BB', first), await self.watching('CC', again)
        await self.upload(first, 'ep1.srt', SRT.format('x'))
        self.assertEqual((await self.event(a, 'subtitles'))['file'], first)
        self.assertEqual((await self.event(b, 'subtitles'))['file'], again)
        await self.upload('clip.mp4', 'clip.srt', SRT.format('y'))
        self.assertEqual((await self.event(local, 'subtitles'))['file'], 'clip.mp4')
        with self.assertRaises(TimeoutError):
            await self.event(a, 'subtitles', timeout=.3)

    async def test_external_subtitles_can_be_deleted_but_embedded_ones_cannot(self):
        folder = self.root / 'subtitles/clip.mp4'
        folder.mkdir(parents=True)
        (folder / 'tracks.json').write_text('{"tracks":[{"id":"7","label":"中文","lang":"zh","default":true}]}')
        (folder / '7.vtt').write_text('WEBVTT\n\n00:01.000 --> 00:02.000\n内嵌\n')
        await self.upload('clip.mp4', 'clip.srt', SRT.format('y'))
        embedded, uploaded = await self.tracks('clip.mp4')
        ws = await self.watching('AA', 'clip.mp4')

        response = await self.client.delete('/api/subtitles/clip.mp4/' + embedded['id'])
        self.assertEqual((response.status, response.headers['X-Cinema-Error']), (403, 'subtitle_embedded'))
        response = await self.client.delete('/api/subtitles/clip.mp4/' + uploaded['id'])
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual([t['id'] for t in (await response.json())['tracks']], ['7'])
        self.assertEqual((await self.event(ws, 'subtitles'))['file'], 'clip.mp4')
        self.assertFalse((folder / (uploaded['id'] + '.vtt')).exists())
        self.assertEqual((await self.client.delete('/api/subtitles/clip.mp4/' + uploaded['id'])).status, 404)

        net = await self.resolve(PAGE)
        await self.upload(net, 'ep1.srt', SRT.format('x'))
        [track] = await self.tracks(net)
        self.assertEqual((await self.client.delete(f'/api/subtitles/{net}/{track["id"]}')).status, 200)
        self.assertEqual(await self.tracks(net), [])

        self.assertEqual((await self.client.delete('/api/library/clip.mp4')).status, 200)
        self.assertFalse(folder.exists())
        self.assertEqual((await self.client.get('/api/subtitles/clip.mp4')).status, 404)
        await self.upload('gone.mp4', 'x.srt', SRT.format('x'), status=404)
        await self.upload('net:missing', 'x.srt', SRT.format('x'), status=404)


if __name__ == '__main__':
    unittest.main()
