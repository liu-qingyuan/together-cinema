"""`/api/library` entries carry the playback policy `format` of each published film."""
import asyncio
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from cinema import playback_policy
from cinema.server import create_app


def film(path, *args):
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=24',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1',
                    '-pix_fmt', 'yuv420p', *args, str(path)], check=True)


class LibraryFormat(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'TEST'})

    async def entries(self):
        response = await self.client.get('/api/library')
        self.assertEqual(response.status, 200)
        return {f['name']: f for f in (await response.json())['files']}

    async def test_entries_describe_h264_hevc_and_vp9_films(self):
        film(self.media / 'h264.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        film(self.media / 'hevc.mp4', '-c:v', 'libx265', '-x265-params', 'log-level=error',
             '-tag:v', 'hvc1', '-c:a', 'aac')
        film(self.media / 'vp9.webm', '-c:v', 'libvpx-vp9', '-c:a', 'libopus')
        files = await self.entries()

        h264 = files['h264.mp4']['format']
        self.assertEqual(h264['label'], 'H.264 · 180p · AAC')
        self.assertRegex(h264['video_type'], r'^video/mp4; codecs="avc1\.64[0-9A-F]{4}"$')
        self.assertEqual(h264['audio_type'], 'audio/mp4; codecs="mp4a.40.2"')
        self.assertEqual((h264['width'], h264['height'], h264['framerate']), (320, 180, 24))
        self.assertGreater(h264['bitrate'], 0)
        self.assertAlmostEqual(h264['media_duration'], 1, delta=0.1)
        self.assertTrue(h264['universal'])

        hevc = files['hevc.mp4']['format']
        self.assertEqual(hevc['label'], 'H.265 · 180p · AAC')
        self.assertRegex(hevc['video_type'], r'^video/mp4; codecs="hvc1\.1\.6\.L\d+\.90"$')
        self.assertFalse(hevc['universal'])

        vp9 = files['vp9.webm']['format']
        self.assertEqual(vp9['label'], 'VP9 · 180p · Opus')
        self.assertEqual(vp9['video_type'], 'video/webm; codecs="vp09.00.10.08"')
        self.assertEqual(vp9['audio_type'], 'audio/webm; codecs="opus"')
        self.assertEqual((vp9['width'], vp9['height']), (320, 180))
        self.assertFalse(vp9['universal'])
        self.assertEqual(files['vp9.webm']['bytes'], (self.media / 'vp9.webm').stat().st_size)

    async def test_unreadable_film_is_listed_with_null_format(self):
        (self.media / 'broken.mp4').write_bytes(b'not a video' * 100)
        film(self.media / 'audio-only.mp4', '-vn', '-c:a', 'aac')
        files = await self.entries()
        self.assertEqual(files['broken.mp4'], {'name': 'broken.mp4', 'bytes': 1100, 'format': None})
        self.assertIsNone(files['audio-only.mp4']['format'])

    async def test_changed_file_is_described_again(self):
        path = self.media / 'film.mp4'
        film(path, '-c:v', 'libx264', '-c:a', 'aac')
        self.assertTrue((await self.entries())['film.mp4']['format']['universal'])
        film(path.with_name('next.mp4'), '-c:v', 'libx265', '-x265-params', 'log-level=error', '-c:a', 'aac')
        path.with_name('next.mp4').replace(path)
        self.assertEqual((await self.entries())['film.mp4']['format']['label'], 'H.265 · 180p · AAC')

    async def test_film_with_odd_metadata_is_listed_with_null_format(self):
        for name in ('good.mp4', 'no-size.mp4', 'no-rate.mp4'):
            film(self.media / name, '-c:v', 'libx264', '-c:a', 'aac')
        read = playback_policy.read

        def odd_read(path):
            metadata = read(path)
            video = next(s for s in metadata['streams'] if s['codec_type'] == 'video')
            if path.name == 'no-size.mp4':
                del video['width'], video['height']
            if path.name == 'no-rate.mp4':
                video['avg_frame_rate'] = video['r_frame_rate'] = '0/0'
            return metadata

        with mock.patch.object(playback_policy, 'read', odd_read):
            files = await self.entries()
        self.assertIsNone(files['no-size.mp4']['format'])
        self.assertIsNone(files['no-rate.mp4']['format'])
        self.assertEqual(files['good.mp4']['format']['label'], 'H.264 · 180p · AAC')

    async def test_slow_film_does_not_hold_up_library_requests(self):
        film(self.media / 'fast.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        film(self.media / 'slow.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        read = playback_policy.read
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_read(path):
            if path.name == 'slow.mp4':
                release.wait()
            return read(path)

        with mock.patch.object(playback_policy, 'read', slow_read):
            first, second = await asyncio.wait_for(asyncio.gather(self.entries(), self.entries()), 10)
            for files in (first, second):
                self.assertIsNone(files['slow.mp4']['format'])
                self.assertEqual(files['fast.mp4']['format']['label'], 'H.264 · 180p · AAC')
            release.set()
            files = await asyncio.wait_for(self.entries(), 10)
        self.assertEqual(files['slow.mp4']['format']['label'], 'H.264 · 180p · AAC')

    async def test_failed_probe_is_retried_instead_of_failing_the_library(self):
        film(self.media / 'film.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        read, failures = playback_policy.read, [OSError('Resource temporarily unavailable')]

        def flaky_read(path):
            if failures:
                raise failures.pop()
            return read(path)

        with mock.patch.object(playback_policy, 'read', flaky_read):
            self.assertIsNone((await self.entries())['film.mp4']['format'])
            self.assertEqual((await self.entries())['film.mp4']['format']['label'], 'H.264 · 180p · AAC')


if __name__ == '__main__':
    unittest.main()
