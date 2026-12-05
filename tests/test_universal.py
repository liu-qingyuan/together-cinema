"""Converting a library original into the universal version, from HTTP submission through
the converter subprocess to the watch process replacing the original."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from cinema.server import create_app
from tests.upload_client import upload


def film(path, *args, size='160x90', rate=10, seconds=1):
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate={rate}',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', str(seconds),
                    '-pix_fmt', 'yuv420p', *args, '-y', str(path)], check=True)


HEVC = ['-c:v', 'libx265', '-x265-params', 'log-level=error', '-tag:v', 'hvc1']


def streams(path):
    return json.loads(subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(path)]))['streams']


class UniversalVersion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.sockets = []
        await self.start()

    async def start(self):
        self.client = TestClient(TestServer(create_app(self.root, 'fixture-session-key', secure=False)))
        await self.client.start_server()
        await self.client.post('/api/login', json={'room': 'AB'})

    async def stop(self):
        for ws in self.sockets:
            await ws.close()
        self.sockets = []
        await self.client.close()

    async def asyncTearDown(self):
        await self.stop()

    async def submit(self, name, quality='720p'):
        return await self.client.post(f'/api/library/{name}/universal', json={'quality': quality})

    async def run_worker(self, **env):
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'cinema.conversion', '--once', '--data-dir', str(self.root),
            stderr=asyncio.subprocess.PIPE, env={**os.environ, **env})
        _, stderr = await process.communicate()
        self.assertEqual(process.returncode, 0, stderr)

    async def job(self, ident):
        jobs = (await (await self.client.get('/api/conversions')).json())['jobs']
        return next(j for j in jobs if j['id'] == ident)

    async def settled(self, ident):
        """Wait for the watch commit loop to finish a verified job."""
        for _ in range(60):
            job = await self.job(ident)
            if job['status'] != 'verified':
                return job
            await asyncio.sleep(.1)
        self.fail('verified job was not committed')

    async def library(self):
        return [f['name'] for f in (await (await self.client.get('/api/library')).json())['files']]

    async def comment(self, name, text):
        """Select `name` in room AB and leave a danmaku on it; return the host socket."""
        ws = await self.client.ws_connect('/ws?room=AB')
        self.sockets.append(ws)
        await ws.receive_json(timeout=2)
        await ws.receive_json(timeout=2)
        await ws.send_json({'type': 'control', 'file': name, 'position': 0, 'paused': True})
        self.assertEqual((await ws.receive_json(timeout=2))['file'], name)
        await ws.send_json({'type': 'danmaku', 'file': name, 'text': text})
        self.assertEqual((await ws.receive_json(timeout=2))['type'], 'danmaku')
        return ws

    async def pair(self, room):
        """Connect a host and a guest to `room`; return both sockets once each has seen the other join."""
        host = await self.client.ws_connect('/ws?room=' + room)
        self.sockets.append(host)
        await host.receive_json(timeout=2)
        await host.receive_json(timeout=2)
        guest = await self.client.ws_connect('/ws?room=' + room)
        self.sockets.append(guest)
        await guest.receive_json(timeout=2)
        joined = await guest.receive_json(timeout=2)
        self.assertEqual(await host.receive_json(timeout=2), joined)
        return host, guest

    async def play(self, pair, name, position, paused):
        await pair[0].send_json({'type': 'control', 'file': name, 'position': position, 'paused': paused})
        states = [await ws.receive_json(timeout=2) for ws in pair]
        self.assertEqual(states[0]['file'], name)
        return states[0]

    async def replace_while_watching(self, name, paused):
        """Room AB watches `name` at 12s while room CD watches other.mp4 paused at 7s; replace
        `name` with its universal version and return (AB's next two messages per member, CD's next states)."""
        film(self.media / 'other.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        watching, other = await self.pair('AB'), await self.pair('CD')
        await self.play(other, 'other.mp4', 7, True)
        await self.play(watching, name, 12, paused)
        submitted = await (await self.submit(name)).json()
        await self.run_worker()
        job = await self.settled(submitted['id'])
        self.assertEqual(job['status'], 'done', job)
        messages = [[await ws.receive_json(timeout=2) for _ in range(2)] for ws in watching]
        return messages, [await ws.receive_json(timeout=2) for ws in other]

    def assert_other_room_untouched(self, states):
        for state in states:
            self.assertEqual(state['type'], 'state')
            self.assertEqual((state['file'], state['paused'], state['position']), ('other.mp4', True, 7))

    async def test_room_watching_an_mp4_resumes_from_the_same_position_after_replacement(self):
        film(self.media / 'hevc.mp4', *HEVC, '-c:a', 'aac')
        messages, other = await self.replace_while_watching('hevc.mp4', paused=True)
        for replaced, state in messages:
            self.assertEqual(replaced, {'type': 'source_replaced', 'from': 'hevc.mp4', 'to': 'hevc.mp4'})
            self.assertEqual((state['type'], state['file'], state['paused'], state['position']),
                             ('state', 'hevc.mp4', True, 12))
        self.assertEqual(messages[0][1], messages[1][1])
        self.assert_other_room_untouched(other)

    async def test_room_watching_a_webm_keeps_playing_under_the_new_mp4_name(self):
        film(self.media / 'ab12-晚安.webm', '-c:v', 'libvpx-vp9', '-c:a', 'libopus')
        started = time.monotonic()
        messages, other = await self.replace_while_watching('ab12-晚安.webm', paused=False)
        elapsed = time.monotonic() - started
        for replaced, state in messages:
            self.assertEqual(replaced, {'type': 'source_replaced', 'from': 'ab12-晚安.webm', 'to': 'ab12-晚安.mp4'})
            self.assertEqual((state['type'], state['file'], state['paused']), ('state', 'ab12-晚安.mp4', False))
            self.assertGreaterEqual(state['position'], 12)
            self.assertLessEqual(state['position'], 12 + elapsed)
        self.assert_other_room_untouched(other)

    async def danmaku(self, name):
        response = await self.client.get(f'/api/danmaku/{name}?room=AB')
        return response.status, (await response.json())['comments'] if response.status == 200 else None

    async def test_mp4_original_is_replaced_in_place_keeping_subtitles_and_danmaku(self):
        source = self.root / 'hevc.mkv'
        film(source, *HEVC, '-c:a', 'aac', size='1280x720')
        subtitle = self.root / 'line.srt'
        subtitle.write_text('1\n00:00:00,000 --> 00:00:01,000\nhello\n')
        with_subtitle = self.root / 'film.mkv'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(source), '-i', str(subtitle), '-map', '0:v',
                        '-map', '0:a:0', '-map', '1', '-c', 'copy', '-y', str(with_subtitle)], check=True)
        await upload(self.client, 'film.mkv', with_subtitle.read_bytes())
        await self.run_worker()
        [name] = await self.library()
        self.assertEqual(streams(self.media / name)[0]['codec_name'], 'hevc')
        tracks = (await (await self.client.get(f'/api/subtitles/{name}')).json())['tracks']
        self.assertEqual(len(tracks), 1)
        await self.comment(name, '还在吗')

        response = await self.submit(name)
        self.assertEqual(response.status, 202)
        submitted = await response.json()
        self.assertEqual((submitted['kind'], submitted['source'], submitted['quality'], submitted['status']),
                         ('universal', name, '720p', 'queued'))
        self.assertEqual(submitted['source_size'], (self.media / name).stat().st_size)
        await self.run_worker()
        job = await self.settled(submitted['id'])

        self.assertEqual((job['status'], job['output']), ('done', name), job)
        self.assertEqual(await self.library(), [name])
        video, audio = streams(self.media / name)
        self.assertEqual((video['codec_name'], audio['codec_name']), ('h264', 'aac'))
        self.assertLessEqual(video['width'], 1280)
        self.assertLessEqual(video['height'], 720)
        self.assertEqual(video['avg_frame_rate'], '10/1')  # 30fps is a ceiling, not a target
        self.assertEqual((await (await self.client.get(f'/api/subtitles/{name}')).json())['tracks'], tracks)
        self.assertEqual([c['text'] for c in (await self.danmaku(name))[1]], ['还在吗'])
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), [name])

    async def test_webm_original_becomes_mp4_under_the_same_name(self):
        film(self.media / 'ab12-晚安.webm', '-c:v', 'libvpx-vp9', '-c:a', 'libopus')
        host = await self.comment('ab12-晚安.webm', '晚安')
        submitted = await (await self.submit('ab12-晚安.webm')).json()
        await self.run_worker()
        job = await self.settled(submitted['id'])

        self.assertEqual((job['status'], job['output']), ('done', 'ab12-晚安.mp4'), job)
        self.assertEqual(await self.library(), ['ab12-晚安.mp4'])
        self.assertEqual((await self.client.get('/media/ab12-晚安.webm')).status, 404)
        response = await self.client.get('/media/ab12-晚安.mp4')
        self.assertEqual(response.status, 200)
        self.assertEqual([s['codec_name'] for s in streams(self.media / 'ab12-晚安.mp4')], ['h264', 'aac'])
        self.assertEqual([c['text'] for c in (await self.danmaku('ab12-晚安.mp4'))[1]], ['晚安'])
        self.assertEqual((await self.danmaku('ab12-晚安.webm'))[0], 404)
        self.assertEqual((await host.receive_json(timeout=2))['type'], 'source_replaced')
        self.assertEqual((await host.receive_json(timeout=2))['file'], 'ab12-晚安.mp4')

    async def test_1080p60_h264_with_ac3_respects_the_720p_tier(self):
        film(self.media / 'sixty.mp4', '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'ac3',
             size='1920x1080', rate=60, seconds=0.5)
        submitted = await (await self.submit('sixty.mp4')).json()
        await self.run_worker()
        job = await self.settled(submitted['id'])
        self.assertEqual(job['status'], 'done', job)
        video, audio = streams(self.media / 'sixty.mp4')
        self.assertEqual((video['codec_name'], audio['codec_name']), ('h264', 'aac'))
        self.assertLessEqual(video['width'], 1280)
        self.assertLessEqual(video['height'], 720)
        self.assertEqual(video['avg_frame_rate'], '30/1')

    async def test_submission_errors(self):
        film(self.media / 'h264.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        film(self.media / 'hdr.mp4', '-vf', 'setparams=color_trc=smpte2084:color_primaries=bt2020:colorspace=bt2020nc',
             *HEVC, '-c:a', 'aac')
        for name in ('a', 'b', 'c'):
            film(self.media / f'{name}.webm', '-c:v', 'libvpx-vp9', '-an', seconds=.2)
        self.assertEqual((await self.submit('missing.mp4')).status, 404)
        self.assertEqual((await self.submit('a.webm', quality='4k')).status, 400)
        self.assertEqual((await self.submit('h264.mp4')).status, 422)
        response = await self.submit('hdr.mp4')
        self.assertEqual(response.status, 422)
        self.assertIn('HDR', await response.text())
        self.assertEqual((await self.submit('a.webm')).status, 202)
        self.assertEqual((await self.submit('a.webm', quality='1080p')).status, 409)
        self.assertEqual((await self.submit('b.webm')).status, 202)
        await upload(self.client, 'pending.mkv', b'pending-mkv-data')
        response = await self.submit('c.webm')
        self.assertEqual(response.status, 409)
        self.assertIn('3 个', await response.text())
        self.assertEqual((await upload(self.client, 'more.mkv', b'pending-mkv-data')).status, 409)

    def assert_untouched(self, name, original):
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), [name])
        self.assertEqual((self.media / name).read_bytes(), original)

    async def test_failed_conversion_leaves_the_original(self):
        path = self.media / 'hevc.mp4'
        film(path, *HEVC, '-c:a', 'aac')
        original = path.read_bytes()
        submitted = await (await self.submit('hevc.mp4')).json()
        # FFmpeg builds differ in which corrupt inputs they reject; a disk reserve no disk meets fails everywhere.
        await self.run_worker(RESERVE_BYTES=str(2**62))
        job = await self.job(submitted['id'])
        self.assertEqual(job['status'], 'failed', job)
        self.assert_untouched('hevc.mp4', original)

    async def test_cancel_before_conversion_leaves_the_original(self):
        film(self.media / 'hevc.mp4', *HEVC, '-c:a', 'aac')
        original = (self.media / 'hevc.mp4').read_bytes()
        submitted = await (await self.submit('hevc.mp4')).json()
        self.assertEqual((await self.client.post(f"/api/conversions/{submitted['id']}/cancel")).status, 202)
        await self.run_worker()
        self.assertEqual((await self.job(submitted['id']))['status'], 'cancelled')
        self.assert_untouched('hevc.mp4', original)

    async def test_cancel_after_verified_discards_the_result(self):
        film(self.media / 'hevc.mp4', *HEVC, '-c:a', 'aac')
        original = (self.media / 'hevc.mp4').read_bytes()
        submitted = await (await self.submit('hevc.mp4')).json()
        await self.stop()  # the watch process is down while the converter runs
        await self.run_worker()
        await self.start()  # the restarted watch commits leftover verified jobs on its first pass
        self.assertEqual((await self.job(submitted['id']))['status'], 'verified')
        self.assertEqual((await self.client.post(f"/api/conversions/{submitted['id']}/cancel")).status, 202)
        job = await self.settled(submitted['id'])
        self.assertEqual(job['status'], 'cancelled', job)
        self.assert_untouched('hevc.mp4', original)
        self.assertEqual(await self.library(), ['hevc.mp4'])

    async def test_deleted_original_is_not_replaced(self):
        film(self.media / 'hevc.mp4', *HEVC, '-c:a', 'aac')
        submitted = await (await self.submit('hevc.mp4')).json()
        self.assertEqual((await self.client.delete('/api/library/hevc.mp4')).status, 200)
        await self.run_worker()
        self.assertEqual((await self.job(submitted['id']))['status'], 'failed')
        self.assertEqual(list(self.media.iterdir()), [])
        self.assertEqual(await self.library(), [])

    async def test_original_changed_after_verification_is_not_replaced(self):
        film(self.media / 'hevc.mp4', *HEVC, '-c:a', 'aac')
        submitted = await (await self.submit('hevc.mp4')).json()
        await self.stop()  # the watch process is down while the converter runs
        await self.run_worker()
        film(self.media / 'hevc.mp4', *HEVC, '-c:a', 'aac', seconds=2)
        replaced = (self.media / 'hevc.mp4').read_bytes()
        await self.start()
        job = await self.settled(submitted['id'])
        self.assertEqual(job['status'], 'failed', job)
        self.assert_untouched('hevc.mp4', replaced)


if __name__ == '__main__':
    unittest.main()
