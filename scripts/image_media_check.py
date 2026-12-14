#!/usr/bin/env python3
"""Check ffmpeg inside a built app image: it starts, links every library, passes the release
playback gate, and converts and extracts subtitles from a set of host-made test films exactly
as the image did before its unused GPU libraries were removed.

    python scripts/image_media_check.py IMAGE [--fixtures DIR] [--summary FILE]

Fixtures are made with the host's ffmpeg (libx264, libx265, an AV1 encoder, AC-3, MP3);
the PGS track is written here because ffmpeg has no PGS encoder. The checks run in a
networkless container through the app's own conversion and subtitle code.
"""
import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE_CLIP = ROOT / 'web/assets/room-art/anime-opening-v1.mp4'
SIZE = (128, 96)
SRT = '1\n00:00:00,200 --> 00:00:01,000\nHello cinema\n\n2\n00:00:01,000 --> 00:00:01,800\nSecond line\n'
ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 128
PlayResY: 96

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,16,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.20,0:00:01.00,Default,,0,0,0,,{\\b1}一起看电影{\\b0}
Dialogue: 0,0:00:01.00,0:00:01.80,Default,,0,0,0,,第二行
"""
# Uploads that go through the conversion queue, with the upload name each one gets.
CONVERTED = {'mkv_ac3.mkv': 'MKV AC3.mkv', 'avi_mp3.avi': 'AVI MP3.avi', 'hevc10.mkv': 'HEVC 10.mkv',
             'av1.mkv': 'AV1.mkv', 'pgs.mkv': 'PGS.mkv'}

# In-container results of the image before its GPU libraries were removed.
EXPECTED = Path(__file__).with_suffix('.json')


def pgs_sup():
    """A two-display-set PGS stream: a 32x8 box shown from 0.5 s, cleared at 1.5 s."""
    w, h = SIZE

    def segment(kind, data, pts):
        return b'PG' + struct.pack('>IIBH', pts, 0, kind, len(data)) + data

    window = struct.pack('>BBHHHH', 1, 0, 48, 70, 32, 8)
    rle = (b'\x00' + bytes([0x80 | 32, 1]) + b'\x00\x00') * 8
    show = 45000
    out = segment(0x16, struct.pack('>HHBHBBBB', w, h, 0x10, 0, 0x80, 0, 0, 1)
                  + struct.pack('>HBBHH', 0, 0, 0, 48, 70), show)
    out += segment(0x17, window, show)
    out += segment(0x14, b'\x00\x00' + bytes([0, 16, 128, 128, 0, 1, 235, 128, 128, 255]), show)
    out += segment(0x15, struct.pack('>HBB', 0, 0, 0xC0) + (len(rle) + 4).to_bytes(3, 'big')
                   + struct.pack('>HH', 32, 8) + rle, show)
    out += segment(0x80, b'', show)
    clear = 135000
    out += segment(0x16, struct.pack('>HHBHBBBB', w, h, 0x10, 1, 0x00, 0, 0, 0), clear)
    out += segment(0x17, window, clear)
    out += segment(0x80, b'', clear)
    return out


def make_fixtures(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'en.srt').write_text(SRT, encoding='utf-8')
    (folder / 'zh.ass').write_text(ASS, encoding='utf-8')
    (folder / 'pgs.sup').write_bytes(pgs_sup())
    shutil.copyfile(GATE_CLIP, folder / 'gate.mp4')
    encoders = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True,
                              check=True).stdout
    av1 = next(e for e in ('libsvtav1', 'libaom-av1', 'librav1e') if ' ' + e + ' ' in encoders)
    av1_options = {'libsvtav1': ['-preset', '12'], 'libaom-av1': ['-cpu-used', '8'], 'librav1e': ['-speed', '10']}[av1]
    video = ['-f', 'lavfi', '-i', 'testsrc2=size=%dx%d:rate=10' % SIZE]
    tone = ['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000']
    h264 = ['-c:v', 'libx264', '-pix_fmt', 'yuv420p']
    films = {
        'mkv_ac3.mkv': video + tone + ['-i', 'en.srt', '-i', 'zh.ass', '-map', '0:v', '-map', '1:a', '-map', '2',
                                       '-map', '3'] + h264 + ['-c:a', 'ac3', '-ac', '2', '-c:s', 'copy',
                                       '-metadata:s:s:0', 'language=eng', '-metadata:s:s:1', 'language=chi'],
        'avi_mp3.avi': video + tone + h264 + ['-c:a', 'libmp3lame', '-ar', '44100', '-ac', '2'],
        'hevc10.mkv': video + tone + ['-c:v', 'libx265', '-pix_fmt', 'yuv420p10le', '-x265-params', 'log-level=error',
                                      '-c:a', 'aac', '-ac', '2'],
        'av1.mkv': video + ['-c:v', av1, '-pix_fmt', 'yuv420p'] + av1_options,
        'pgs.mkv': video + ['-i', 'pgs.sup', '-map', '0:v', '-map', '1'] + h264
                   + ['-c:s', 'copy', '-metadata:s:s:0', 'language=eng'],
        'movtext.mp4': video + tone + ['-i', 'en.srt', '-map', '0:v', '-map', '1:a', '-map', '2'] + h264
                       + ['-c:a', 'aac', '-ac', '2', '-c:s', 'mov_text', '-metadata:s:s:0', 'language=chi'],
    }
    for name, arguments in films.items():
        subprocess.run(['ffmpeg', '-v', 'error', '-y'] + arguments + ['-t', '2', name], cwd=folder, check=True,
                       env=dict(os.environ, SVT_LOG='1'))


def run_inside(image, fixtures):
    # The image runs as a non-root user with another uid: on Linux it reads the bind mount
    # with the host's permissions, and a temporary folder is created owner-only.
    fixtures.chmod(0o755)
    for path in fixtures.iterdir():
        path.chmod(0o644)
    command = ['docker', 'run', '--rm', '-i', '--network', 'none', '-v', str(fixtures.resolve()) + ':/fixtures:ro',
               image, 'python', '-', '--inside', '/fixtures']
    result = subprocess.run(command, input=Path(__file__).read_bytes(), capture_output=True, timeout=600)
    if result.returncode:
        sys.stderr.write(result.stderr.decode(errors='replace'))
        raise SystemExit('In-container check crashed')
    return json.loads(result.stdout)


def inside(fixtures):
    """Runs in the image (cwd /app): exercise ffmpeg through the app's own code."""
    import hashlib
    from cinema import conversion, playback_policy, subtitles

    def sha(data):
        return hashlib.sha256(data).hexdigest()[:16]

    def decoded(path):
        """MD5 of every decoded video frame: equal only if the video was not re-encoded."""
        return subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:v:0', '-fps_mode', 'passthrough',
                               '-f', 'md5', '-'], capture_output=True, text=True, check=True).stdout.strip()

    def fields(metadata):
        keep = {'video': ('codec_name', 'profile', 'pix_fmt', 'width', 'height', 'codec_tag_string'),
                'audio': ('codec_name', 'profile', 'channels', 'sample_rate'),
                'subtitle': ('codec_name',)}
        streams = [{k: s.get(k) for k in keep[s['codec_type']]} | {'type': s['codec_type'],
                    'language': s.get('tags', {}).get('language')}
                   for s in metadata['streams'] if s.get('codec_type') in keep]
        return {'format': metadata['format']['format_name'], 'streams': streams}

    def tracks(data_dir, name):
        return [dict(t, sha=sha(subtitles.subtitle_path(data_dir, name, t['id']).read_bytes()))
                for t in subtitles.list_subtitles(data_dir, name)['tracks']]

    fixtures = Path(fixtures)
    summary = {}
    summary['starts'] = [subprocess.run([tool, '-version'], capture_output=True, text=True).stdout.startswith(tool + ' version')
                         for tool in ('ffmpeg', 'ffprobe')]
    ldd = subprocess.run(['ldd', '/usr/bin/ffmpeg', '/usr/bin/ffprobe'], capture_output=True, text=True)
    summary['missing_libraries'] = [line.strip() for line in ldd.stdout.splitlines() if 'not found' in line]
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-threads', '1', '-i', 'pipe:0', '-frames:v', '2',
                          '-vf', 'scale=16:16', '-threads', '1', '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1'],
                         input=(fixtures / 'gate.mp4').read_bytes(), capture_output=True)
    summary['playback_gate_bytes'] = len(raw.stdout)
    data_dir = Path(tempfile.mkdtemp())
    for fixture, upload in CONVERTED.items():
        source = fixtures / fixture
        spool = data_dir / ('upload-' + fixture)
        shutil.copyfile(source, spool)
        job = conversion.enqueue(data_dir, spool, upload)
        conversion.process_job(data_dir, job, 0)
        row = {k: job.get(k) for k in ('status', 'mode', 'error', 'subtitle_count', 'unsupported_subtitle_count')}
        row['source'] = fields(playback_policy.read(source))
        if job['status'] == 'done':
            output = data_dir / 'media' / job['output']
            row['output'] = fields(playback_policy.read(output))
            row['video_copied'] = decoded(source) == decoded(output)
            row['subtitles'] = tracks(data_dir, job['output'])
        summary[fixture] = row
    source = fixtures / 'movtext.mp4'
    metadata = playback_policy.read(source)
    manifest = subtitles.extract_subtitles(data_dir, source, 'movtext.mp4', metadata)
    summary['movtext.mp4'] = {'mode': playback_policy.classify(metadata, playback_policy.Upload('movtext.mp4')).mode,
                              'source': fields(metadata), 'unsupported_count': manifest['unsupported_count'],
                              'subtitles': tracks(data_dir, 'movtext.mp4')}
    for name in ('en.srt', 'zh.ass'):
        summary['upload ' + name] = sha(subtitles.to_vtt((fixtures / name).read_bytes(), name).encode())
    shutil.rmtree(data_dir)
    json.dump(summary, sys.stdout, ensure_ascii=False)


def main():
    if sys.argv[1:2] == ['--inside']:
        return inside(sys.argv[2])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('image')
    parser.add_argument('--fixtures', type=Path, help='reuse or create test films here (default: a temporary folder)')
    parser.add_argument('--summary', type=Path, help='also write the in-container results here')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='image-media-') as temporary:
        fixtures = args.fixtures or Path(temporary)
        if not (fixtures / 'movtext.mp4').exists():
            make_fixtures(fixtures)
        summary = run_inside(args.image, fixtures)
    if args.summary:
        args.summary.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    expected = json.loads(EXPECTED.read_text(encoding='utf-8'))
    problems = [k for k in expected.keys() | summary.keys() if summary.get(k) != expected.get(k)]
    for key in sorted(problems):
        print('FAIL', key, 'got', json.dumps(summary.get(key), ensure_ascii=False),
              'expected', json.dumps(expected.get(key), ensure_ascii=False), file=sys.stderr)
    if problems:
        raise SystemExit(1)
    print('Image media check passed:', args.image)


if __name__ == '__main__':
    main()
