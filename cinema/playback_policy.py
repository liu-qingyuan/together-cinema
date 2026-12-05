"""Playback compatibility policy: the only owner of what a universal version is.

Callers read media metadata here, ask `classify()` what an upload or a universal
conversion needs, `verify()` the produced file against that plan, and use
`describe()` for the browser-facing format. They never inspect codecs themselves.
"""
import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

# Quality tiers for transcoding: maximum width, height and frame rate.
QUALITIES = {'720p': (1280, 720, 30), '1080p': (1920, 1080, 30)}
DEFAULT_QUALITY = '720p'

# Upload containers the library serves as uploaded; others always become MP4.
KEPT_CONTAINERS = {'.mp4', '.m4v', '.webm'}
ORIGINAL_VIDEO = {'hevc', 'av1', 'vp8', 'vp9'}
HDR_TRANSFERS = {'smpte2084', 'arib-std-b67'}


class Rejected(ValueError):
    """The policy will not process this media; the message is the user-facing reason."""


@dataclass(frozen=True)
class Upload:
    """Target for an upload; `name` is the uploaded file name (its extension is the container)."""
    name: str


@dataclass(frozen=True)
class Universal:
    """Target for converting a library original into the universal version."""
    quality: str = DEFAULT_QUALITY


@dataclass(frozen=True)
class Plan:
    """What to do with a source.

    `mode` is `keep` (publish as uploaded), `remux` (copy streams into MP4),
    `audio` (copy video, convert audio to AAC) or `transcode` (H.264 + AAC MP4
    within `max_width` x `max_height` at `max_fps`). `video` / `audio` are the
    chosen source streams from the metadata (`audio` is None without audio);
    `copy_audio` is False when the audio must become AAC-LC stereo.
    """
    mode: str
    video: dict
    audio: dict | None
    copy_audio: bool
    max_width: int | None = None
    max_height: int | None = None
    max_fps: int | None = None


def read(path):
    """Return ffprobe streams/format metadata; raise ValueError if it is not readable media.

    Bounded probe: local files only, limited allocation, streams and probe size, and only
    MP4/MOV, Matroska/WebM and AVI demuxers (detected from content, not the extension;
    MOV external references stay disabled by the demuxer default).
    """
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-max_alloc', '33554432', '-protocol_whitelist', 'file',
         '-format_whitelist', 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi', '-max_streams', '64',
         '-probesize', '4194304', '-analyzeduration', '3000000',
         '-show_streams', '-show_format', '-of', 'json', str(path)],
        capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise ValueError('无法识别视频，文件可能损坏或编码不受支持')
    return json.loads(result.stdout)


def classify(metadata, target):
    """Return the Plan for `target` (Upload or Universal), or raise Rejected with the reason.

    Upload: MP4/M4V/WebM keep H.264 4:2:0 and HEVC/AV1/VP8/VP9 originals as uploaded; MKV/AVI
    (and anything not kept) remux universal H.264 or SDR HEVC Main up to 1080p, otherwise
    transcode at 720p. Universal: the result must be a universal version within the chosen
    quality tier (size and frame rate), so video is copied only if it already fits; an already
    universal MP4 is rejected. HDR is never processed automatically.
    """
    video, audio = _video(metadata), _audio(metadata)
    if isinstance(target, Upload):
        if Path(target.name).suffix.lower() in KEPT_CONTAINERS and _original_video(video):
            return Plan('keep', video, audio, True)
        copy_video = _universal_video(video) or _hevc_main(video)
        limits = QUALITIES[DEFAULT_QUALITY]
    else:
        if is_universal(metadata):
            raise Rejected('已是通用版本')
        limits = QUALITIES[target.quality]
        copy_video = _universal_video(video) and _within(video, *limits)
    if video.get('color_transfer') in HDR_TRANSFERS:
        raise Rejected('HDR 视频暂不自动转换，请先在电脑上转换为 SDR 视频')
    copy_audio = _universal_audio(audio)
    if not copy_video:
        return Plan('transcode', video, audio, copy_audio, *limits)
    mode = 'remux' if copy_audio else 'audio'
    if isinstance(target, Upload):
        return Plan(mode, video, audio, copy_audio)
    return Plan(mode, video, audio, copy_audio, *limits)


def verify(output, plan):
    """Raise Rejected unless the produced MP4 metadata matches what `plan` promised,
    including its size and frame-rate limits when the plan has them."""
    video, audio = _video(output), _audio(output)
    expected_video = 'h264' if plan.mode == 'transcode' else plan.video['codec_name']
    ok = video.get('codec_name') == expected_video
    if plan.audio:
        expected_audio = plan.audio['codec_name'] if plan.copy_audio else 'aac'
        ok = ok and audio is not None and audio.get('codec_name') == expected_audio
    if plan.max_width:
        ok = ok and _within(video, plan.max_width, plan.max_height, plan.max_fps)
    if not ok:
        raise Rejected('输出文件检查失败，没有加入片库')


def is_universal(metadata):
    """True when the file already is a universal version (H.264 + AAC-LC MP4)."""
    return (metadata['format']['format_name'].startswith('mov,mp4')
            and _universal_video(_video(metadata)) and _universal_audio(_audio(metadata)))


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
        'universal': is_universal(metadata),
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
        raise Rejected('视频中没有可播放的视频轨道')
    return videos[0]


def _audio(metadata):
    return next((s for s in metadata['streams'] if s['codec_type'] == 'audio'), None)


def _original_video(v):
    if v['codec_name'] == 'h264':
        return v.get('pix_fmt') in ('yuv420p', 'yuvj420p')
    return v['codec_name'] in ORIGINAL_VIDEO


def _universal_video(v):
    return (v['codec_name'] == 'h264' and v.get('pix_fmt') == 'yuv420p'
            and v.get('profile') in ('Constrained Baseline', 'Baseline', 'Main', 'High')
            and v.get('width', 0) <= 1920 and v.get('height', 0) <= 1080 and v.get('level', 99) <= 42)


def _hevc_main(v):
    return (v['codec_name'] == 'hevc' and v.get('profile') == 'Main' and v.get('pix_fmt') == 'yuv420p'
            and v.get('width', 0) <= 1920 and v.get('height', 0) <= 1080)


def _framerate(v):
    rate = v.get('avg_frame_rate', '0/0')
    if rate.endswith('/0'):
        rate = v.get('r_frame_rate', '0/1')
    return Fraction(rate)


def _within(v, max_width, max_height, max_fps):
    return v['width'] <= max_width and v['height'] <= max_height and _framerate(v) <= max_fps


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
