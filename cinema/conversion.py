"""Durable video ingestion and universal versions: queue privately, publish only checked MP4 files.

Upload jobs are published by the converter. Universal jobs read the original in `media/` without
ever changing it, stop at `verified` with a hidden MP4, and from then on only the watch process
writes the job (`commit_verified`).
"""
import json
import math
import os
import secrets
import subprocess
import time
from pathlib import Path
from . import playback_policy
from .storage import has_room
from .subtitles import extract_subtitles, remove_subtitles

CONVERSION_EXTENSIONS = {'.mkv', '.avi'}
# Statuses that hold one of the shared conversion slots and block resubmitting the same film.
PENDING = ('queued', 'running', 'verified')


def write_job(data_dir, job):
    folder = Path(data_dir) / 'conversions'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (job['id'] + '.json')
    temporary = folder / (job['id'] + '.' + secrets.token_hex(4) + '.tmp')
    temporary.write_text(json.dumps(job, ensure_ascii=False))
    temporary.replace(path)


def list_jobs(data_dir):
    folder = Path(data_dir) / 'conversions'
    jobs = []
    for p in folder.glob('*.json'):
        try:
            jobs.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(jobs, key=lambda j: j['created_at'], reverse=True)


def estimate(jobs):
    """Estimate time left from this server's own conversions; return the speed of each quality.

    A quality's speed is media seconds per wall-clock second over its finished transcodes,
    or None without any. Every job gains `eta_seconds`; queued jobs also `queue_position`
    (jobs ahead of it in the converter) and `starts_in_seconds` (their time left summed).
    Anything that cannot be estimated is None. Records older than these fields have none.
    """
    measured = [j for j in jobs if j['status'] in ('verified', 'done') and j.get('mode') == 'transcode'
                and j.get('finished_at') and j.get('media_duration')]
    speeds = {}
    for quality in playback_policy.QUALITIES:
        runs = [j for j in measured if j['quality'] == quality]
        elapsed = sum(j['finished_at'] - j['started_at'] for j in runs)
        speeds[quality] = sum(j['media_duration'] for j in runs) / elapsed if elapsed > 0 else None

    def seconds(duration, speed):
        return math.ceil(duration / speed) if duration and speed else None

    for job in jobs:
        job.update(eta_seconds=None, queue_position=None, starts_in_seconds=None)
    ahead = [j for j in jobs if j['status'] == 'running']
    for job in ahead:
        duration = job.get('media_duration')
        job['eta_seconds'] = seconds(duration and duration * (100 - job['progress']) / 100, job.get('speed'))
    for job in sorted((j for j in jobs if j['status'] == 'queued'), key=lambda j: j['created_at']):
        waits = [j['eta_seconds'] for j in ahead]
        job.update(eta_seconds=seconds(job.get('media_duration'), speeds.get(job.get('quality'))),
                   queue_position=len(ahead), starts_in_seconds=None if None in waits else sum(waits))
        ahead.append(job)
    return speeds


def media_duration(metadata):
    """The film's length in seconds as read by the playback policy, or None when unknown."""
    return float(metadata['format'].get('duration', 0)) or None


def enqueue(data_dir, source, original, duration=None):
    """Take ownership of an uploaded video and return its persisted queued job.

    `duration` is the film's length when the upload was already read; MKV/AVI are read only
    once their conversion starts.
    """
    data_dir = Path(data_dir)
    incoming = data_dir / 'incoming'
    incoming.mkdir(parents=True, exist_ok=True)
    ident = secrets.token_hex(8)
    job = {'id': ident, 'kind': 'upload', 'name': original, 'bytes': source.stat().st_size,
           'quality': playback_policy.DEFAULT_QUALITY, 'status': 'queued', 'progress': 0, 'mode': None,
           'media_duration': duration, 'created_at': time.time(), 'output': None, 'error': None}
    # Fixed private spool suffix preserves old jobs; ffprobe detects container bytes.
    source.replace(incoming / (ident + '.mkv'))
    write_job(data_dir, job)
    return job


def enqueue_universal(data_dir, name, quality, stat, duration):
    """Queue converting library film `name` (whose current `os.stat` is `stat`) at `quality`.

    The original stays in place and in use; the job records its size and mtime (ns) so the
    watch process replaces it only if it is still the same file.
    """
    job = {'id': secrets.token_hex(8), 'kind': 'universal', 'name': name, 'bytes': stat.st_size,
           'source': name, 'source_size': stat.st_size, 'source_mtime': stat.st_mtime_ns,
           'quality': quality, 'status': 'queued', 'progress': 0, 'mode': None,
           'media_duration': duration, 'created_at': time.time(), 'output': None, 'error': None}
    write_job(data_dir, job)
    return job


def processing_path(data_dir, job):
    """Hidden in-progress (and, for universal jobs, verified) output of `job` inside `media/`."""
    return Path(data_dir) / 'media' / ('.' + job['id'] + '.processing.mp4')


def commit_verified(data_dir, replace):
    """Finish every verified universal job; call only from the watch process.

    A cancelled job is discarded. Otherwise `replace(job, path)` must replace the original
    `job['source']` with the verified MP4 at `path` and return the film's name afterwards, or
    raise ValueError/OSError to fail the job. The verified file never survives this call.
    Returns the jobs that became `done` (their `output` is the new name).
    """
    folder = Path(data_dir) / 'conversions'
    done = []
    for job in list_jobs(data_dir):
        if job['status'] != 'verified':
            continue
        verified = processing_path(data_dir, job)
        cancel = folder / (job['id'] + '.cancel')
        try:
            if cancel.exists():
                job.update(status='cancelled', error='已取消，原片保持不变')
            else:
                job.update(status='done', output=replace(job, verified))
                done.append(job)
        except (ValueError, OSError) as error:
            job.update(status='failed', error=str(error))
        write_job(data_dir, job)
        verified.unlink(missing_ok=True)
        cancel.unlink(missing_ok=True)
    return done


def conversion_command(source, output, progress, plan):
    """Assemble the FFmpeg command that carries out a playback-policy Plan into an MP4."""
    command = ['ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-max_alloc', '134217728',
               '-threads', '1', '-filter_threads', '1', '-protocol_whitelist', 'file,pipe', '-i', str(source),
               '-map', '0:' + str(plan.video['index']), '-map_metadata', '-1', '-map_chapters', '-1', '-sn']
    if plan.audio:
        command += ['-map', '0:' + str(plan.audio['index'])]
    if plan.mode == 'transcode':
        level = '3.1' if plan.max_height <= 720 else '4.0'
        command += ['-c:v', 'libx264', '-threads', '1', '-preset', 'veryfast', '-crf', '23',
                    '-profile:v', 'high', '-level:v', level, '-fpsmax', str(plan.max_fps),
                    '-vf', f"scale=w='min({plan.max_width},iw)':h='min({plan.max_height},ih)'"
                           ":force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p"]
    else:
        command += ['-c:v', 'copy']
        if plan.video['codec_name'] == 'hevc':
            command += ['-tag:v', 'hvc1']
    if plan.audio:
        command += ['-c:a', 'copy'] if plan.copy_audio else ['-c:a', 'aac', '-ac', '2', '-b:a', '128k']
    command += ['-movflags', '+faststart', '-progress', str(progress), '-nostats', '-y', str(output)]
    return command


def process_job(data_dir, job, reserve):
    """Process one queued job.

    Upload: the final MP4 becomes visible only after success. Universal: the original is only
    read; a checked output stays hidden and the job becomes `verified` for the watch process.
    """
    data_dir = Path(data_dir)
    media = data_dir / 'media'
    media.mkdir(exist_ok=True)
    folder = data_dir / 'conversions'
    # Jobs written before universal versions existed have no kind: they are uploads.
    universal = job.get('kind') == 'universal'
    source = media / job['source'] if universal else data_dir / 'incoming' / (job['id'] + '.mkv')
    temporary = processing_path(data_dir, job)
    progress = folder / (job['id'] + '.progress')
    error_log = folder / (job['id'] + '.log')
    cancel = folder / (job['id'] + '.cancel')
    cancelled = '已取消转换，原片保持不变' if universal else '已取消处理，并清理服务器上的源文件'
    process = None
    output_name = None
    job.update(status='running', progress=0, error=None, attempts=job.get('attempts', 0) + 1,
               started_at=time.time(), finished_at=None, speed=None)
    write_job(data_dir, job)
    try:
        if source.is_symlink() or not source.is_file():
            raise ValueError('原片不存在或已经删除' if universal else '上传的源文件不存在')
        if not has_room(data_dir, 0, reserve):
            raise ValueError('可用空间不足，已保留系统磁盘余量')
        metadata = playback_policy.read(source)
        if universal:
            plan = playback_policy.classify(metadata, playback_policy.Universal(job['quality']))
        else:
            stem = Path(job['name']).stem.replace('\\', '_').encode('utf-8')[:160].decode('utf-8', errors='ignore')
            output_name = job['id'] + '-' + stem + '.mp4'
            plan = playback_policy.classify(metadata, playback_policy.Upload(job['name']))
        command = conversion_command(source, temporary, progress, plan)
        duration = media_duration(metadata)
        job.update(mode=plan.mode, output=output_name, media_duration=duration)
        write_job(data_dir, job)
        with error_log.open('wb') as errors:
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=errors)
            while process.poll() is None:
                if cancel.exists():
                    raise InterruptedError('已取消处理，并清理服务器上的源文件')
                if not has_room(data_dir, 0, reserve):
                    raise ValueError('转换中空间不足，已停止处理以保留系统余量')
                if duration and progress.exists():
                    with progress.open('rb') as f:
                        f.seek(max(0, progress.stat().st_size - 4096))
                        values = f.read().decode(errors='replace').splitlines()
                    positions = [float(x.split('=', 1)[1]) for x in values if x.startswith('out_time_us=') and x[12:].lstrip('-').isdigit()]
                    # FFmpeg reports `speed=1.23x`, or `speed=N/A` before it can measure.
                    rates = [float(x[6:].strip()[:-1]) for x in values if x.startswith('speed=') and x.endswith('x')]
                    if positions:
                        job['progress'] = max(0, min(99, int(positions[-1] / 1e6 / duration * 100)))
                        if rates:
                            job['speed'] = rates[-1]
                        write_job(data_dir, job)
                time.sleep(.5)
        if process.returncode:
            raise ValueError('转码失败，文件可能损坏或编码不受支持；可清理任务后重新上传')
        if cancel.exists():
            raise InterruptedError(cancelled)
        playback_policy.verify(playback_policy.read(temporary), plan)
        if universal:
            if cancel.exists():
                raise InterruptedError(cancelled)
            job.update(status='verified', progress=100, finished_at=time.time())
            write_job(data_dir, job)
            return
        remove_subtitles(data_dir, output_name)
        subtitle_manifest = extract_subtitles(data_dir, source, output_name, metadata)
        if cancel.exists():
            raise InterruptedError(cancelled)
        temporary.replace(media / output_name)
        job['subtitle_count'] = len(subtitle_manifest['tracks'])
        job['unsupported_subtitle_count'] = subtitle_manifest['unsupported_count']
        job.update(status='done', progress=100, finished_at=time.time())
        write_job(data_dir, job)
        source.unlink(missing_ok=True)
    except (ValueError, OSError, subprocess.TimeoutExpired, InterruptedError) as error:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        job.update(status='cancelled' if isinstance(error, InterruptedError) else 'failed', error=str(error),
                   finished_at=time.time())
        write_job(data_dir, job)
        if isinstance(error, InterruptedError) and not universal:
            source.unlink(missing_ok=True)
    finally:
        if output_name and job['status'] != 'done':
            remove_subtitles(data_dir, output_name)
        # A verified file and any later cancel request now belong to the watch process.
        if job['status'] != 'verified':
            temporary.unlink(missing_ok=True)
            cancel.unlink(missing_ok=True)
        progress.unlink(missing_ok=True)
        # Failure details are the bounded user-facing message, not unbounded codec logs.
        error_log.unlink(missing_ok=True)


def work_once(data_dir, reserve):
    folder = Path(data_dir) / 'conversions'
    for job in reversed(list_jobs(data_dir)):
        cancel = folder / (job['id'] + '.cancel')
        if cancel.exists() and job['status'] in ('queued', 'failed'):
            if job.get('kind') == 'universal':
                job.update(status='cancelled', error='已取消转换，原片保持不变')
            else:
                (Path(data_dir) / 'incoming' / (job['id'] + '.mkv')).unlink(missing_ok=True)
                job.update(status='cancelled', error='已取消并清理服务器源文件')
            cancel.unlink(missing_ok=True)
            write_job(data_dir, job)
        elif job['status'] == 'queued':
            process_job(data_dir, job, reserve)
            return True
    return False


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', default=os.environ.get('DATA_DIR', '/data'))
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    reserve = int(os.environ.get('RESERVE_BYTES', str(2 * 1024**3)))
    # A killed worker retries once, then reports a bounded resource/interruption error.
    for job in list_jobs(args.data_dir):
        if job['status'] == 'running':
            job['status'] = 'queued' if job.get('attempts', 0) < 2 else 'failed'
            job['error'] = '上次转换被中断，可能超出内存限制；请清理后重新上传' if job['status'] == 'failed' else None
            write_job(args.data_dir, job)
    while True:
        work_once(args.data_dir, reserve)
        if args.once:
            break
        time.sleep(1)
