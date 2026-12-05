"""Playback policy Interface on real synthetic media: describe, universal classification, verify."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from cinema.playback_policy import Rejected, Universal, classify, describe, read, verify


def media(directory, name, *args):
    path = Path(directory) / name
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=24',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1',
                    '-pix_fmt', 'yuv420p', *args, str(path)], check=True)
    return read(path)


class PlaybackPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.h264 = media(tmp.name, 'h264.mp4', '-c:v', 'libx264', '-c:a', 'aac')
        cls.hevc = media(tmp.name, 'hevc.mp4', '-c:v', 'libx265', '-x265-params', 'log-level=error',
                         '-tag:v', 'hvc1', '-c:a', 'aac')
        cls.vp9 = media(tmp.name, 'vp9.webm', '-c:v', 'libvpx-vp9', '-an')
        cls.hdr = media(tmp.name, 'hdr.mp4', '-vf',
                        'setparams=color_trc=smpte2084:color_primaries=bt2020:colorspace=bt2020nc',
                        '-c:v', 'libx265', '-x265-params', 'log-level=error', '-c:a', 'aac')

    def test_describe_gives_browser_types_and_playback_facts(self):
        h264 = describe(self.h264)
        self.assertEqual(h264['label'], 'H.264 · 180p · AAC')
        self.assertRegex(h264['video_type'], r'^video/mp4; codecs="avc1\.64[0-9A-F]{4}"$')
        self.assertEqual(h264['audio_type'], 'audio/mp4; codecs="mp4a.40.2"')
        self.assertEqual((h264['width'], h264['height'], h264['framerate']), (320, 180, 24))
        self.assertGreater(h264['bitrate'], 0)
        self.assertAlmostEqual(h264['media_duration'], 1, delta=0.1)
        self.assertTrue(h264['universal'])
        hevc = describe(self.hevc)
        self.assertEqual(hevc['label'], 'H.265 · 180p · AAC')
        self.assertRegex(hevc['video_type'], r'^video/mp4; codecs="hvc1\.1\.6\.L\d+\.90"$')
        self.assertFalse(hevc['universal'])
        vp9 = describe(self.vp9)
        self.assertEqual(vp9['label'], 'VP9 · 180p')
        self.assertEqual(vp9['video_type'], 'video/webm; codecs="vp09.00.10.08"')
        self.assertIsNone(vp9['audio_type'])
        self.assertGreater(vp9['bitrate'], 0)
        self.assertFalse(vp9['universal'])

    def test_universal_target_needs_a_universal_result(self):
        with self.assertRaisesRegex(Rejected, '已是通用版本'):
            classify(self.h264, Universal('720p'))
        with self.assertRaisesRegex(Rejected, 'HDR'):
            classify(self.hdr, Universal('720p'))
        plan = classify(self.hevc, Universal('1080p'))
        self.assertEqual((plan.mode, plan.max_width, plan.max_height, plan.max_fps), ('transcode', 1920, 1080, 30))
        self.assertEqual(classify(self.vp9, Universal()).max_height, 720)

    def test_verify_checks_the_output_against_the_plan(self):
        plan = classify(self.hevc, Universal('720p'))
        verify(self.h264, plan)
        with self.assertRaisesRegex(Rejected, '输出文件检查失败'):
            verify(self.hevc, plan)


if __name__ == '__main__':
    unittest.main()
