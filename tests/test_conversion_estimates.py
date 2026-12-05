"""Conversion time estimates in `/api/conversions`, measured from this server's own conversions."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from cinema.server import create_app
from tests.test_universal import film


class ConversionEstimates(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post('/api/login', json={'room': 'AB'})

    async def submit(self, name, quality='720p'):
        response = await self.client.post(f'/api/library/{name}/universal', json={'quality': quality})
        self.assertEqual(response.status, 202)
        return (await response.json())['id']

    def worker(self):
        return asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion', '--once', '--data-dir', str(self.root))

    async def conversions(self):
        data = await (await self.client.get('/api/conversions')).json()
        return data['speeds'], {job['id']: job for job in data['jobs']}

    async def test_speeds_come_from_finished_transcodes_of_each_quality(self):
        film(self.media / 'first.webm', '-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-c:a', 'libopus', seconds=2)
        film(self.media / 'second.webm', '-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-c:a', 'libopus', seconds=2)
        self.assertEqual((await self.conversions())[0], {'720p': None, '1080p': None})
        first = await self.submit('first.webm')
        await (await self.worker()).wait()

        for _ in range(60):
            speeds, jobs = await self.conversions()
            if jobs[first]['status'] == 'done':
                break
            await asyncio.sleep(.1)
        job = jobs[first]
        self.assertEqual((job['status'], job['mode']), ('done', 'transcode'), job)
        self.assertAlmostEqual(job['media_duration'], 2, delta=.1)
        self.assertGreater(job['finished_at'], job['started_at'])
        self.assertGreater(speeds['720p'], 0)
        self.assertIsNone(speeds['1080p'])

        second = await self.submit('second.webm')
        queued = (await self.conversions())[1][second]
        self.assertEqual((queued['status'], queued['queue_position'], queued['starts_in_seconds']), ('queued', 0, 0))
        self.assertGreater(queued['eta_seconds'], 0)
        self.assertAlmostEqual(queued['eta_seconds'], 2 / speeds['720p'], delta=1)

    async def test_running_and_queued_jobs_estimate_only_from_known_speeds(self):
        film(self.media / 'long.mp4', '-c:v', 'mpeg4', '-c:a', 'aac', size='1280x720', rate=30, seconds=30)
        film(self.media / 'next.mp4', '-c:v', 'mpeg4', '-c:a', 'aac', seconds=1)
        film(self.media / 'last.mp4', '-c:v', 'mpeg4', '-c:a', 'aac', seconds=1)
        running, waiting, last = [await self.submit(name) for name in ('long.mp4', 'next.mp4', 'last.mp4')]
        worker = await self.worker()
        try:
            for _ in range(100):
                speeds, jobs = await self.conversions()
                if jobs[running]['eta_seconds'] is not None:
                    break
                await asyncio.sleep(.1)
            job = jobs[running]
            self.assertEqual(job['status'], 'running', job)
            self.assertGreater(job['speed'], 0)
            self.assertGreater(job['eta_seconds'], 0)
            self.assertLessEqual(job['eta_seconds'], 30 / job['speed'] + 1)
            self.assertEqual((job['queue_position'], job['starts_in_seconds']), (None, None))
            # No finished transcode yet: the queued films' own durations cannot be estimated.
            self.assertEqual(speeds, {'720p': None, '1080p': None})
            nearest, farthest = jobs[waiting], jobs[last]
            self.assertEqual((nearest['queue_position'], nearest['eta_seconds']), (1, None))
            self.assertGreater(nearest['starts_in_seconds'], 0)
            self.assertEqual((farthest['queue_position'], farthest['eta_seconds'], farthest['starts_in_seconds']),
                             (2, None, None))
        finally:
            await self.client.post(f'/api/conversions/{running}/cancel')
            await worker.wait()


if __name__ == '__main__':
    unittest.main()
