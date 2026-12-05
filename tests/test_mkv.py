import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer
from cinema import playback_policy
from cinema.server import create_app
from tests.media_fixture import av1_args, clip
from tests.upload_client import upload

H264_MKV = ('matroska', '-c:v', 'libx264', '-pix_fmt', 'yuv420p')


class MkvUploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(TestServer(create_app(self.tmp.name, 'test-password-123456', secure=False)))
        await self.client.start_server()
        await self.client.post('/api/login', json={'room': '01'})

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_mkv_is_queued_and_not_exposed_before_conversion(self):
        response = await upload(self.client, 'movie.mkv', clip(*H264_MKV))
        self.assertEqual(response.status, 202)
        job = await response.json()
        self.assertEqual(job['status'], 'queued')
        jobs = await (await self.client.get('/api/conversions')).json()
        self.assertEqual(jobs['jobs'][0]['id'], job['id'])
        library = await (await self.client.get('/api/library')).json()
        self.assertEqual(library['files'], [])

    async def test_conversions_report_progress_without_estimates(self):
        await upload(self.client, 'estimate.mkv', clip(*H264_MKV))
        await upload(self.client, 'queued.mkv', clip(*H264_MKV))
        estimates = {'speeds', 'eta_seconds', 'queue_position', 'starts_in_seconds', 'media_duration',
                     'started_at', 'finished_at', 'speed', 'kind', 'quality'}
        for statuses in (['queued', 'queued'], ['queued', 'done']):
            data = await (await self.client.get('/api/conversions')).json()
            self.assertEqual(set(data), {'jobs'})
            self.assertEqual([j['status'] for j in data['jobs']], statuses)
            for job in data['jobs']:
                self.assertFalse(estimates & set(job), job)
            if statuses[-1] == 'queued':
                await self.run_worker()

    async def test_partial_conversion_output_stays_private(self):
        media = Path(self.tmp.name) / 'media'
        (media / '.partial.processing.mp4').write_bytes(b'incomplete')
        library = await (await self.client.get('/api/library')).json()
        self.assertEqual(library['files'], [])
        self.assertEqual((await self.client.get('/media/.partial.processing.mp4')).status, 404)

    async def test_cancel_queued_mkv_cleans_only_its_source(self):
        job = await (await upload(self.client, 'cancel.mkv', clip(*H264_MKV))).json()
        sentinel = Path(self.tmp.name) / 'incoming' / 'keep.txt'
        sentinel.write_text('keep')
        response = await self.client.post('/api/conversions/' + job['id'] + '/cancel')
        self.assertEqual(response.status, 202)
        await self.run_worker()
        jobs = await (await self.client.get('/api/conversions')).json()
        self.assertEqual(jobs['jobs'][0]['status'], 'cancelled')
        self.assertEqual(sentinel.read_text(), 'keep')
        self.assertFalse((sentinel.parent / (job['id'] + '.mkv')).exists())

    async def test_completed_mkv_becomes_h264_aac_mp4_in_library(self):
        fixture = Path(self.tmp.name) / 'fixture.mkv'
        p = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'testsrc2=size=160x90:rate=10', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=48000', '-t', '3',
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt',
                            'yuv420p', '-c:a', 'ac3', '-y', str(fixture)], capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        job = await (await upload(self.client, '测试.mkv', fixture.read_bytes())).json()
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion',
            '--once', '--data-dir', self.tmp.name,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await process.communicate()
        self.assertEqual(process.returncode, 0, stderr)
        jobs = await (await self.client.get('/api/conversions')).json()
        self.assertEqual(jobs['jobs'][0]['status'], 'done', (stdout, stderr, jobs))
        self.assertEqual(jobs['jobs'][0]['mode'], 'audio')
        library = await (await self.client.get('/api/library')).json()
        self.assertEqual(len(library['files']), 1)
        output = Path(self.tmp.name) / 'media' / library['files'][0]['name']
        streams = json.loads(subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams']
        self.assertEqual([s['codec_name'] for s in streams], ['h264', 'aac'])
        self.assertFalse((Path(self.tmp.name) / 'incoming' / (job['id'] + '.mkv')).exists())

    async def test_original_video_in_mkv_is_only_remuxed(self):
        hevc = ('-c:v', 'libx265', '-preset', 'ultrafast', '-x265-params', 'log-level=error')
        cases = [('h264', 'yuv420p', '96x64', ('-c:v', 'libx264', '-pix_fmt', 'yuv420p')),
                 ('hevc', 'yuv420p10le', '96x64', hevc + ('-pix_fmt', 'yuv420p10le')),
                 ('hevc', 'yuv420p', '3840x2160', hevc + ('-pix_fmt', 'yuv420p')),
                 ('av1', 'yuv420p', '128x96', av1_args() + ('-pix_fmt', 'yuv420p'))]
        for codec, pix_fmt, size, args in cases:
            with self.subTest(codec=codec, pix_fmt=pix_fmt, size=size):
                response = await upload(self.client, codec + '.mkv', clip('matroska', *args, size=size, audio='aac'))
                self.assertEqual(response.status, 202, await response.text())
                submitted = await response.json()
                await self.run_worker()
                jobs = await (await self.client.get('/api/conversions')).json()
                job = next(j for j in jobs['jobs'] if j['id'] == submitted['id'])
                self.assertEqual((job['status'], job['mode']), ('done', 'remux'), job)
                output = Path(self.tmp.name) / 'media' / job['output']
                video, audio = json.loads(subprocess.check_output(
                    ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams']
                self.assertEqual((video['codec_name'], video['pix_fmt'], f"{video['width']}x{video['height']}"),
                                 (codec, pix_fmt, size))
                self.assertEqual(audio['codec_name'], 'aac')

    async def run_worker(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion',
            '--once', '--data-dir', self.tmp.name)
        self.assertEqual(await process.wait(), 0)
        return (await (await self.client.get('/api/conversions')).json())['jobs'][0]

    async def test_sdr_hevc_main_mkv_is_remuxed_into_library_as_hevc(self):
        fixture = Path(self.tmp.name) / 'hevc.mkv'
        generated = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                    'testsrc2=size=160x90:rate=10', '-f', 'lavfi', '-i',
                                    'sine=frequency=440:sample_rate=48000', '-t', '1',
                                    '-c:v', 'libx265', '-profile:v', 'main', '-pix_fmt', 'yuv420p',
                                    '-x265-params', 'log-level=error', '-c:a', 'aac', '-y', str(fixture)],
                                   capture_output=True)
        self.assertEqual(generated.returncode, 0, generated.stderr)
        await upload(self.client, 'hevc.mkv', fixture.read_bytes())
        job = await self.run_worker()
        self.assertEqual(job['status'], 'done', job)
        self.assertEqual(job['mode'], 'remux')
        library = await (await self.client.get('/api/library')).json()
        self.assertEqual([f['name'] for f in library['files']], [job['output']])
        output = Path(self.tmp.name) / 'media' / job['output']
        streams = json.loads(subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams']
        self.assertEqual([(s['codec_name'], s.get('codec_tag_string')) for s in streams],
                         [('hevc', 'hvc1'), ('aac', 'mp4a')])

    async def assert_rejected(self, response, code):
        self.assertEqual(response.status, 422, await response.text())
        self.assertEqual(response.headers.get('X-Cinema-Error'), code)
        self.assertIn('H.264 MP4', await response.text())
        self.assertEqual((await (await self.client.get('/api/conversions')).json())['jobs'], [])
        root = Path(self.tmp.name)
        self.assertEqual(list(root.glob('incoming/*')), [])
        self.assertEqual(list(root.glob('media/*')) + list(root.glob('media/.*')), [])

    async def test_video_that_needs_reencoding_is_rejected_at_upload(self):
        for name, muxer in [('legacy.mkv', 'matroska'), ('legacy.avi', 'avi'), ('legacy.mp4', 'mp4')]:
            with self.subTest(name=name):
                response = await upload(self.client, name, clip(muxer, '-c:v', 'mpeg4', audio='aac'))
                await self.assert_rejected(response, 'upload_needs_reencode')
        # Browsers rarely decode 10-bit H.264, unlike 10-bit HEVC.
        for name, muxer in [('hi10.mkv', 'matroska'), ('hi10.mp4', 'mp4')]:
            with self.subTest(name=name):
                film = clip(muxer, '-c:v', 'libx264', '-pix_fmt', 'yuv420p10le', audio='aac')
                await self.assert_rejected(await upload(self.client, name, film), 'upload_needs_reencode')

    async def test_hdr_mkv_is_rejected_at_upload(self):
        hdr = clip('matroska', '-vf', 'setparams=color_trc=smpte2084:color_primaries=bt2020:colorspace=bt2020nc',
                   '-c:v', 'libx264', '-pix_fmt', 'yuv420p')
        await self.assert_rejected(await upload(self.client, 'hdr.mkv', hdr), 'upload_hdr')

    async def test_unreadable_file_is_rejected_at_upload(self):
        for name in ['broken.mkv', 'broken.avi', 'broken.mp4']:
            with self.subTest(name=name):
                await self.assert_rejected(await upload(self.client, name, b'not a real video'), 'upload_unreadable')

    async def test_file_whose_probe_times_out_is_rejected_as_unreadable(self):
        def slow(command, **kwargs):
            raise subprocess.TimeoutExpired(command, kwargs['timeout'])

        film = clip('matroska', '-c:v', 'libx264', audio='aac')
        with mock.patch.object(playback_policy.subprocess, 'run', slow):
            response = await upload(self.client, 'slow.mkv', film)
        await self.assert_rejected(response, 'upload_unreadable')


if __name__ == '__main__':
    unittest.main()
