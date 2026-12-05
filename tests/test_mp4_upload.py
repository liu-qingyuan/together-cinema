import asyncio
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from cinema.conversion import work_once
from cinema.playback_policy import read
from cinema.server import create_app
from tests.media_fixture import mp4
from tests.upload_client import upload


def clip(codec, container):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "clip"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=12", "-t", "0.5",
                        "-pix_fmt", "yuv420p", "-c:v", codec, "-f", container, str(path)], check=True)
        return path.read_bytes()


class MP4Intake(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = TestClient(TestServer(create_app(self.root, "fixture-session-key", secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post("/api/login", json={"room": "TEST"})

    async def test_same_extension_different_codecs(self):
        direct = mp4()
        r = await upload(self.client, "modern.MP4", direct)
        self.assertEqual(r.status, 201, await r.text())
        name = (await r.json())["name"]
        self.assertEqual((self.root / "media" / name).read_bytes(), direct)
        old_files = set((self.root / "media").iterdir())
        r = await upload(self.client, "legacy.MP4", mp4("mpeg4"))
        self.assertEqual(r.status, 202, await r.text())
        self.assertEqual(old_files, set((self.root / "media").iterdir()))
        await asyncio.to_thread(work_once, self.root, 0)
        result, = set((self.root / "media").iterdir()) - old_files
        streams = read(result)["streams"]
        self.assertEqual([s["codec_name"] for s in streams], ["h264", "aac"])
        self.assertEqual(streams[0]["pix_fmt"], "yuv420p")
        self.assertFalse(list((self.root / "incoming").iterdir()))

    async def test_m4v_and_webm_follow_the_mp4_rules(self):
        cases = [("kept.m4v", "libx264", "mp4", 201), ("legacy.m4v", "mpeg4", "mp4", 202),
                 ("kept.webm", "libvpx-vp9", "webm", 201), ("legacy.webm", "mpeg4", "matroska", 202)]
        for name, codec, container, status in cases:
            with self.subTest(name=name):
                data = clip(codec, container)
                r = await upload(self.client, name, data)
                self.assertEqual(r.status, status, await r.text())
                if status == 201:
                    self.assertEqual((self.root / "media" / (await r.json())["name"]).read_bytes(), data)
                    continue
                job = await r.json()
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "cinema.conversion", "--once", "--data-dir", str(self.root))
                self.assertEqual(await process.wait(), 0)
                jobs = (await (await self.client.get("/api/conversions")).json())["jobs"]
                done = next(j for j in jobs if j["id"] == job["id"])
                self.assertEqual((done["status"], done["mode"]), ("done", "transcode"), done)
                library = [f["name"] for f in (await (await self.client.get("/api/library")).json())["files"]]
                self.assertIn(done["output"], library)
                streams = read(self.root / "media" / done["output"])["streams"]
                self.assertEqual(streams[0]["codec_name"], "h264")

    async def test_conversion_leaves_active_playback_running(self):
        playing = (await (await upload(self.client, "playing.mp4", mp4())).json())["name"]
        async with self.client.ws_connect("/ws?room=TEST") as ws:
            await ws.receive_json()
            await ws.receive_json()
            await ws.send_json({"type": "control", "file": playing, "position": 10, "paused": False})
            initial = await ws.receive_json(timeout=3)
            self.assertEqual(initial["file"], playing)
            self.assertFalse(initial["paused"])
            self.assertEqual((await upload(self.client, "old.mp4", mp4("mpeg4"))).status, 202)
            await asyncio.to_thread(work_once, self.root, 0)
            await ws.send_json({"type": "ping"})
            current = await ws.receive_json(timeout=3)
            self.assertEqual(current["file"], playing)
            self.assertFalse(current["paused"])
            self.assertGreaterEqual(current["position"], initial["position"])

    async def test_bad_mp4_does_not_appear_in_library(self):
        r = await upload(self.client, "invalid.mp4", b"not a movie")
        self.assertEqual(r.status, 422)
        self.assertFalse(list((self.root / "media").iterdir()))

    async def test_full_queue_does_not_block_compatible_mp4(self):
        for _ in range(3):
            self.assertEqual((await upload(self.client, "pending.avi", b"queued")).status, 202)
        self.assertEqual((await upload(self.client, "needs-h264.mp4", mp4("mpeg4"))).status, 409)
        self.assertEqual((await upload(self.client, "ready.mp4", mp4())).status, 201)
