"""Playback compatibility policy: the only owner of which formats the library takes as they are.

Callers read media metadata here, ask `classify()` what an upload needs, `verify()` the
produced file against that plan, and use `describe()` for the browser-facing format.
They never inspect codecs themselves.
"""
import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

# Upload extensions the library serves as uploaded, with the ffprobe container family the
# content must actually be; everything else becomes MP4.
KEPT_CONTAINERS = {'.mp4': 'mov,mp4', '.m4v': 'mov,mp4', '.webm': 'matroska'}
# ffprobe names Matroska and WebM alike; a `.webm` is WebM only when it holds WebM codecs.
WEBM_VIDEO = {'vp8', 'vp9', 'av1'}
WEBM_AUDIO = {'opus', 'vorbis'}
ORIGINAL_VIDEO = {'hevc', 'av1', 'vp8', 'vp9'}
HDR_TRANSFERS = {'smpte2084', 'arib-std-b67'}
CONVERT_LOCALLY = '请在电脑上转成 H.264 MP4 后重新上传，方法见使用指南'


class Rejected(ValueError):
    """The policy refuses this upload.

    `code` is the stable reason (`upload_unreadable`, `upload_needs_reencode` or
    `upload_hdr`); the message is the user-facing Chinese reason.
    """
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Upload:
    """Target for an upload; `name` is the uploaded file name (its extension is the container)."""
    name: str


@dataclass(frozen=True)
class Plan:
    """What to do with a source.

    `mode` is `keep` (publish as uploaded), `remux` (copy streams into MP4) or
    `audio` (copy video, convert audio to AAC); video is never re-encoded.
    `video` / `audio` are the chosen source streams from the metadata (`audio` is
    None without audio); `copy_audio` is False when the audio must become AAC-LC stereo.
    """
    mode: str
    video: dict
    audio: dict | None
    copy_audio: bool


def read(path):
    """Return ffprobe streams/format metadata; raise Rejected(`upload_unreadable`) if it is
    not readable media.

    Bounded probe: local files only, limited allocation, streams and probe size, and only
    MP4/MOV, Matroska/WebM and AVI demuxers (detected from content, not the extension;
    MOV external references stay disabled by the demuxer default).
    """
    unreadable = Rejected('upload_unreadable', '无法读取这个视频文件，可能已损坏或格式不受支持；' + CONVERT_LOCALLY)
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-max_alloc', '33554432', '-protocol_whitelist', 'file',
             '-format_whitelist', 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi', '-max_streams', '64',
             '-probesize', '4194304', '-analyzeduration', '3000000',
             '-show_streams', '-show_format', '-of', 'json', str(path)],
            capture_output=True, text=True, timeout=45)
        if result.returncode:
            raise unreadable
        return json.loads(result.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        raise unreadable from error


def classify(metadata, upload):
    """Return the Plan for an Upload, or raise Rejected with the reason.

    Original video is 8-bit H.264 4:2:0 (browsers rarely decode 10-bit H.264), or HEVC, AV1,
    VP8 or VP9 at any resolution and bit depth. An upload named MP4/M4V/WebM whose content
    really is that container (WebM: only WebM codecs) keeps such video as uploaded. Anything else (MKV, AVI, renamed files) with original video is remuxed into
    MP4, converting only audio that is not AAC-LC stereo; other video and HDR that would
    need remuxing are rejected, because the server never re-encodes video.
    """
    video, audio = _video(metadata), _audio(metadata)
    if not _original_video(video):
        raise Rejected('upload_needs_reencode', '这个视频的编码需要重新编码才能播放，服务器不转码；' + CONVERT_LOCALLY)
    suffix = Path(upload.name).suffix.lower()
    kept = KEPT_CONTAINERS.get(suffix)
    if (kept and metadata['format']['format_name'].startswith(kept)
            and (suffix != '.webm' or video['codec_name'] in WEBM_VIDEO
                 and (audio is None or audio['codec_name'] in WEBM_AUDIO))):
        return Plan('keep', video, audio, True)
    if video.get('color_transfer') in HDR_TRANSFERS:
        raise Rejected('upload_hdr', 'HDR 视频换封装后可能无法正确播放，服务器不转码；' + CONVERT_LOCALLY)
    copy_audio = _universal_audio(audio)
    return Plan('remux' if copy_audio else 'audio', video, audio, copy_audio)


def verify(output, plan):
    """Raise ValueError unless the produced MP4 metadata has the codecs `plan` promised."""
    video, audio = _video(output), _audio(output)
    ok = video.get('codec_name') == plan.video['codec_name']
    if plan.audio:
        expected_audio = plan.audio['codec_name'] if plan.copy_audio else 'aac'
        ok = ok and audio is not None and audio.get('codec_name') == expected_audio
    if not ok:
        raise ValueError('输出文件检查失败，没有加入片库')


def describe(metadata):
    """Return the library `format` for browsers (MediaCapabilities 'file' configuration fields)."""
    video, audio = _video(metadata), _audio(metadata)
    webm = not metadata['format']['format_name'].startswith('mov,mp4')
    container = 'webm' if webm else 'mp4'
    width, height = video['width'], video['height']
    label = [CODEC_LABELS.get(video['codec_name'], video['codec_name'].upper()), _resolution(width, height)]
    if audio:
        label.append(CODEC_LABELS.get(audio['codec_name'], audio['codec_name'].upper()))
    bitrate = video.get('bit_rate') or metadata['format'].get('bit_rate') or 0
    return {
        'label': ' · '.join(label),
        'video_type': f'video/{container}; codecs="{_video_codec(video)}"',
        'audio_type': f'audio/{container}; codecs="{_audio_codec(audio)}"' if audio else None,
        'width': width,
        'height': height,
        'framerate': round(float(_framerate(video)), 3),
        'bitrate': int(bitrate),
        'media_duration': float(metadata['format'].get('duration', 0)),
    }


CODEC_LABELS = {'h264': 'H.264', 'hevc': 'H.265', 'av1': 'AV1', 'vp8': 'VP8', 'vp9': 'VP9',
                'mpeg4': 'MPEG-4', 'aac': 'AAC', 'opus': 'Opus', 'vorbis': 'Vorbis', 'mp3': 'MP3',
                'ac3': 'AC-3', 'eac3': 'E-AC-3', 'flac': 'FLAC'}
H264_PROFILES = {'Constrained Baseline': '42E0', 'Baseline': '4200', 'Main': '4D40', 'High': '6400',
                 'High 10': '6E00', 'High 4:2:2': '7A00', 'High 4:4:4 Predictive': 'F400'}
AUDIO_CODECS = {'aac': 'mp4a.40.2', 'mp3': 'mp4a.6B', 'ac3': 'ac-3', 'eac3': 'ec-3',
                'opus': 'opus', 'vorbis': 'vorbis', 'flac': 'flac'}


def _video(metadata):
    videos = [s for s in metadata['streams'] if s['codec_type'] == 'video'
              and not s.get('disposition', {}).get('attached_pic')]
    if not videos:
        raise Rejected('upload_unreadable', '视频中没有可播放的视频轨道；' + CONVERT_LOCALLY)
    return videos[0]


def _audio(metadata):
    return next((s for s in metadata['streams'] if s['codec_type'] == 'audio'), None)


def _original_video(v):
    if v['codec_name'] == 'h264':
        return v.get('pix_fmt') in ('yuv420p', 'yuvj420p')
    return v['codec_name'] in ORIGINAL_VIDEO


def _framerate(v):
    rate = v.get('avg_frame_rate', '0/0')
    if rate.endswith('/0'):
        rate = v.get('r_frame_rate', '0/1')
    return Fraction(rate)


def _universal_audio(a):
    return a is None or (a['codec_name'] == 'aac' and a.get('profile') == 'LC' and a.get('channels', 0) <= 2)


def _resolution(width, height):
    long, short = max(width, height), min(width, height)
    for name, (w, h) in (('4K', (3840, 2160)), ('1080p', (1920, 1080)), ('720p', (1280, 720))):
        if long >= w or short >= h:
            return name
    return f'{short}p'


def _video_codec(v):
    codec, level = v['codec_name'], v.get('level', 0)
    if codec == 'h264':
        return f"avc1.{H264_PROFILES.get(v.get('profile'), '6400')}{level:02X}"
    if codec == 'hevc':
        tag = 'hev1' if v.get('codec_tag_string') == 'hev1' else 'hvc1'
        return f"{tag}.2.4.L{level}.90" if v.get('profile') == 'Main 10' else f"{tag}.1.6.L{level}.90"
    depth = 10 if '10' in v.get('pix_fmt', '') else 8
    if codec == 'av1':
        profile = {'Main': 0, 'High': 1, 'Professional': 2}.get(v.get('profile'), 0)
        return f'av01.{profile}.{max(level, 0):02d}M.{depth:02d}'
    if codec == 'vp9':
        profile = int(v.get('profile', 'Profile 0')[-1])
        return f'vp09.{profile:02d}.10.{depth:02d}'
    return {'vp8': 'vp8', 'mpeg4': 'mp4v.20.9'}.get(codec, codec)


def _audio_codec(a):
    if a['codec_name'] == 'aac' and a.get('profile') == 'HE-AAC':
        return 'mp4a.40.5'
    return AUDIO_CODECS.get(a['codec_name'], a['codec_name'])
