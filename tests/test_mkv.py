import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from cinema.server import create_app
from tests.upload_client import upload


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
        response = await upload(self.client, 'movie.mkv', b'pending-mkv-data')
        self.assertEqual(response.status, 202)
        job = await response.json()
        self.assertEqual(job['status'], 'queued')
        jobs = await (await self.client.get('/api/conversions')).json()
        self.assertEqual(jobs['jobs'][0]['id'], job['id'])
        library = await (await self.client.get('/api/library')).json()
        self.assertEqual(library['files'], [])

    async def test_conversions_report_progress_without_estimates(self):
        fixture = Path(self.tmp.name) / 'estimate.mkv'
        generated = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                    'testsrc2=size=160x90:rate=10', '-t', '1', '-c:v', 'libx264',
                                    '-pix_fmt', 'yuv420p', '-y', str(fixture)], capture_output=True)
        self.assertEqual(generated.returncode, 0, generated.stderr)
        await upload(self.client, 'estimate.mkv', fixture.read_bytes())
        await upload(self.client, 'queued.mkv', b'pending-mkv-data')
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
        job = await (await upload(self.client, 'cancel.mkv', b'pending-data')).json()
        sentinel = Path(self.tmp.name) / 'incoming' / 'keep.txt'
        sentinel.write_text('keep')
        response = await self.client.post('/api/conversions/' + job['id'] + '/cancel')
        self.assertEqual(response.status, 202)
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion',
            '--once', '--data-dir', self.tmp.name)
        self.assertEqual(await process.wait(), 0)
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

    async def test_remux_and_video_transcode_paths(self):
        for codec, mode in [('libx264', 'remux'), ('mpeg4', 'transcode')]:
            with self.subTest(codec=codec):
                fixture = Path(self.tmp.name) / (codec + '.mkv')
                command = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                           'testsrc2=size=160x90:rate=10', '-f', 'lavfi', '-i',
                           'sine=frequency=440:sample_rate=48000', '-t', '1',
                           '-c:v', codec, '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-y', str(fixture)]
                result = subprocess.run(command, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                submitted = await (await upload(self.client, codec + '.mkv', fixture.read_bytes())).json()
                process = await asyncio.create_subprocess_exec(
                    sys.executable, '-m', 'cinema.conversion',
                    '--once', '--data-dir', self.tmp.name)
                self.assertEqual(await process.wait(), 0)
                jobs = await (await self.client.get('/api/conversions')).json()
                job = next(j for j in jobs['jobs'] if j['id'] == submitted['id'])
                self.assertEqual(job['status'], 'done', job)
                self.assertEqual(job['mode'], mode)
                output = Path(self.tmp.name) / 'media' / job['output']
                streams = json.loads(subprocess.check_output(
                    ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams']
                self.assertEqual([s['codec_name'] for s in streams], ['h264', 'aac'])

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

    async def test_hdr_mkv_is_rejected_without_publishing(self):
        fixture = Path(self.tmp.name) / 'hdr.mkv'
        generated = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                    'testsrc2=size=160x90:rate=10', '-t', '0.5', '-vf',
                                    'setparams=color_trc=smpte2084:color_primaries=bt2020:colorspace=bt2020nc',
                                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-y', str(fixture)], capture_output=True)
        self.assertEqual(generated.returncode, 0, generated.stderr)
        await upload(self.client, 'hdr.mkv', fixture.read_bytes())
        job = await self.run_worker()
        self.assertEqual(job['status'], 'failed', job)
        self.assertIn('HDR', job['error'])
        self.assertEqual((await (await self.client.get('/api/library')).json())['files'], [])

    async def test_corrupt_mkv_reports_failure_without_publishing(self):
        submitted = await (await upload(self.client, 'broken.mkv', b'not a real video')).json()
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion',
            '--once', '--data-dir', self.tmp.name)
        self.assertEqual(await process.wait(), 0)
        jobs = await (await self.client.get('/api/conversions')).json()
        self.assertEqual(jobs['jobs'][0]['status'], 'failed')
        library = await (await self.client.get('/api/library')).json()
        self.assertEqual(library['files'], [])
        self.assertEqual((await self.client.post('/api/conversions/' + submitted['id'] + '/cancel')).status, 202)

    async def test_portrait_transcode_respects_720p_height_limit(self):
        fixture = Path(self.tmp.name) / 'portrait.mkv'
        generated = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                    'color=size=720x1280:rate=5', '-t', '0.2',
                                    '-c:v', 'mpeg4', '-y', str(fixture)], capture_output=True)
        self.assertEqual(generated.returncode, 0, generated.stderr)
        submitted = await (await upload(self.client, 'portrait.mkv', fixture.read_bytes())).json()
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion',
            '--once', '--data-dir', self.tmp.name)
        self.assertEqual(await process.wait(), 0)
        jobs = await (await self.client.get('/api/conversions')).json()
        job = next(j for j in jobs['jobs'] if j['id'] == submitted['id'])
        self.assertEqual(job['status'], 'done', job)
        output = Path(self.tmp.name) / 'media' / job['output']
        streams = json.loads(subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams']
        self.assertLessEqual(streams[0]['width'], 1280)
        self.assertLessEqual(streams[0]['height'], 720)


if __name__ == '__main__':
    unittest.main()
