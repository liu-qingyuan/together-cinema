import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from cinema.conversion import work_once
from cinema.server import create_app
from tests.media_fixture import clip, mp4
from tests.upload_client import upload

H264_MKV = ("matroska", "-c:v", "libx264", "-pix_fmt", "yuv420p")


class MP4Intake(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = TestClient(TestServer(create_app(self.root, "fixture-session-key", secure=False)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.client.post("/api/login", json={"room": "TEST"})

    async def assert_rejected(self, response, code):
        self.assertEqual(response.status, 422, await response.text())
        self.assertEqual(response.headers.get("X-Cinema-Error"), code)
        self.assertEqual((await (await self.client.get("/api/conversions")).json())["jobs"], [])

    async def test_same_extension_different_codecs(self):
        direct = mp4()
        r = await upload(self.client, "modern.MP4", direct)
        self.assertEqual(r.status, 201, await r.text())
        name = (await r.json())["name"]
        self.assertEqual((self.root / "media" / name).read_bytes(), direct)
        old_files = set((self.root / "media").iterdir())
        await self.assert_rejected(await upload(self.client, "legacy.MP4", mp4("mpeg4")), "upload_needs_reencode")
        self.assertEqual(old_files, set((self.root / "media").iterdir()))

    async def test_m4v_and_webm_follow_the_mp4_rules(self):
        cases = [("kept.m4v", "libx264", "mp4", 201), ("legacy.m4v", "mpeg4", "mp4", 422),
                 ("kept.webm", "libvpx-vp9", "webm", 201), ("legacy.webm", "mpeg4", "matroska", 422)]
        for name, codec, container, status in cases:
            with self.subTest(name=name):
                data = clip(container, "-pix_fmt", "yuv420p", "-c:v", codec)
                r = await upload(self.client, name, data)
                if status == 201:
                    self.assertEqual(r.status, 201, await r.text())
                    self.assertEqual((self.root / "media" / (await r.json())["name"]).read_bytes(), data)
                else:
                    await self.assert_rejected(r, "upload_needs_reencode")

    async def test_mkv_named_webm_is_remuxed_instead_of_kept(self):
        # ffprobe names Matroska and WebM alike, so only WebM codecs make a `.webm` a WebM.
        real = clip("webm", "-c:v", "libvpx-vp9", audio="libopus")
        r = await upload(self.client, "real.webm", real)
        self.assertEqual(r.status, 201, await r.text())
        self.assertEqual((self.root / "media" / (await r.json())["name"]).read_bytes(), real)

        r = await upload(self.client, "renamed.webm", clip(*H264_MKV, audio="aac"))
        self.assertEqual(r.status, 202, await r.text())
        await asyncio.to_thread(work_once, self.root, 0)
        job = (await (await self.client.get("/api/conversions")).json())["jobs"][0]
        self.assertEqual((job["status"], job["mode"]), ("done", "remux"), job)
        self.assertTrue(job["output"].endswith(".mp4"), job)

    async def test_conversion_leaves_active_playback_running(self):
        playing = (await (await upload(self.client, "playing.mp4", mp4())).json())["name"]
        async with self.client.ws_connect("/ws?room=TEST") as ws:
            await ws.receive_json()
            await ws.receive_json()
            await ws.send_json({"type": "control", "file": playing, "position": 10, "paused": False})
            initial = await ws.receive_json(timeout=3)
            self.assertEqual(initial["file"], playing)
            self.assertFalse(initial["paused"])
            self.assertEqual((await upload(self.client, "other.mkv", clip(*H264_MKV))).status, 202)
            await asyncio.to_thread(work_once, self.root, 0)
            await ws.send_json({"type": "ping"})
            current = await ws.receive_json(timeout=3)
            self.assertEqual(current["file"], playing)
            self.assertFalse(current["paused"])
            self.assertGreaterEqual(current["position"], initial["position"])

    async def test_bad_mp4_does_not_appear_in_library(self):
        await self.assert_rejected(await upload(self.client, "invalid.mp4", b"not a movie"), "upload_unreadable")
        self.assertFalse(list((self.root / "media").iterdir()))

    async def test_full_queue_does_not_block_compatible_mp4(self):
        for _ in range(3):
            self.assertEqual((await upload(self.client, "pending.mkv", clip(*H264_MKV))).status, 202)
        self.assertEqual((await upload(self.client, "remux.mp4", clip(*H264_MKV))).status, 409)
        self.assertEqual((await upload(self.client, "ready.mp4", mp4())).status, 201)
