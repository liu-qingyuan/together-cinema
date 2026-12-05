"""Shared film library of the watch process: published films, their browser format, and
replacing an original with its universal version."""
import asyncio
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress

from . import playback_policy
from .subtitles import rename_subtitles

# Containers a published film may have.
EXTENSIONS = {'.mp4', '.m4v', '.webm'}


class Library:
    """Films published in `data_dir/media`.

    `entries()` lists every film with its playback policy `format`, or None when the file
    cannot be read as playable media (the film is still listed). Formats are probed one at a
    time on the library's own thread and kept in memory per (name, size, mtime), so a changed
    file is probed again; nothing is persisted. Add `lifecycle` to the app's cleanup context:
    it warms the cache at startup and stops the probe thread at shutdown.

    `replace_original()` is the only way an original becomes its universal version; it moves
    the film's subtitles and danmaku (`comments`, a DanmakuStore) along when the name changes.
    """

    def __init__(self, data_dir, comments):
        self.data_dir = data_dir
        self.media = data_dir / 'media'
        self.comments = comments
        self._formats = {}
        self._probing = asyncio.Lock()
        self._thread = ThreadPoolExecutor(1, thread_name_prefix='library-format')

    def files(self):
        """Published films by name: visible regular files with a library extension."""
        return {p.name: p for p in self.media.iterdir()
                if p.is_file() and not p.is_symlink() and not p.name.startswith('.')
                and p.suffix.lower() in EXTENSIONS}

    async def entries(self):
        """`[{'name', 'bytes', 'format'}]` sorted by name; waits for films not yet probed."""
        films = [(name, path, path.stat()) for name, path in sorted(self.files().items())]
        keys = [(name, stat.st_size, stat.st_mtime_ns) for name, _, stat in films]
        loop = asyncio.get_running_loop()
        async with self._probing:
            for key, (_, path, _) in zip(keys, films):
                if key not in self._formats:
                    self._formats[key] = await loop.run_in_executor(self._thread, _format, path)
            self._formats = {key: self._formats[key] for key in keys}
            return [{'name': name, 'bytes': size, 'format': self._formats[(name, size, mtime)]}
                    for name, size, mtime in keys]

    def replace_original(self, job, universal):
        """Replace the original of universal job `job` with the MP4 at `universal`; return its name.

        Only while the original `job['source']` is still the file that was queued (same size and
        mtime). An `.mp4` keeps its name; `.webm`/`.m4v` become the same name with `.mp4`, and
        their subtitles and danmaku move to the new name (renaming rooms is the caller's job).
        Raises ValueError and leaves the library unchanged when the original is gone or changed,
        or when the new name already belongs to another film.
        """
        path = self.files().get(job['source'])
        stat = path.stat() if path else None
        if stat is None or (stat.st_size, stat.st_mtime_ns) != (job['source_size'], job['source_mtime']):
            raise ValueError('原片已删除或已变化，转换结果已丢弃')
        if path.suffix.lower() == '.mp4':
            universal.replace(path)
            return path.name
        target = path.with_suffix('.mp4')
        try:
            os.link(universal, target)  # never overwrites another film
        except FileExistsError:
            raise ValueError('片库已有同名 MP4 影片，转换结果已丢弃') from None
        path.unlink()
        universal.unlink()
        rename_subtitles(self.data_dir, path.name, target.name)
        self.comments.rename(path.name, target.name)
        return target.name

    async def lifecycle(self, app):
        warmup = asyncio.create_task(self.entries())
        yield
        warmup.cancel()
        with suppress(asyncio.CancelledError):
            await warmup
        self._thread.shutdown(wait=False, cancel_futures=True)


def _format(path):
    try:
        return playback_policy.describe(playback_policy.read(path))
    except (ValueError, subprocess.TimeoutExpired):
        return None
