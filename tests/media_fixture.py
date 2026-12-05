"""Tiny real media inputs for upload contracts; no personal media or network."""
import functools
import subprocess
import tempfile
from pathlib import Path


@functools.cache
def mp4(codec="libx264"):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "fixture.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=12",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "0.5",
                        "-pix_fmt", "yuv420p", "-c:v", codec, "-c:a", "aac",
                        "-movflags", "+faststart", str(path)], check=True)
        return path.read_bytes()


@functools.cache
def clip(muxer, *args, size="96x64", audio=None):
    """Half a second of test video muxed by FFmpeg `muxer`; `args` are encoder options and
    `audio` is an optional audio encoder (a sine tone is added only when given)."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "clip"
        inputs = ["-f", "lavfi", "-i", f"testsrc2=s={size}:r=12"]
        if audio:
            inputs += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
            args += ("-c:a", audio)
        subprocess.run(["ffmpeg", "-v", "error", *inputs, "-t", "0.5", *args, "-f", muxer, str(path)],
                       check=True, capture_output=True)
        return path.read_bytes()


def av1_args():
    """Fast encoder options for an AV1 encoder this FFmpeg build has (SVT-AV1 or libaom)."""
    encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    if " libsvtav1 " in encoders:
        return ("-c:v", "libsvtav1", "-preset", "12")
    return ("-c:v", "libaom-av1", "-cpu-used", "8")
