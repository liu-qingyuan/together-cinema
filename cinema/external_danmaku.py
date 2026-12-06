"""External danmaku for library films, fetched from a self-hosted danmu_api (ADR 0004).

`ExternalDanmaku(base_url, database)` owns everything about danmu_api: its paths, the
name rewrite and strict match rule, the `p` field and position codes, request timeouts and
response size limits, and the one-at-a-time comment fetches. An empty `base_url` disables
the feature: no request is ever sent.

A film is `untried` until its background match ends in `matched` (a platform http link is
kept) or `unmatched`. Records are keyed by library file name in `database` (the member
danmaku SQLite file); comments are cached per platform link, never by danmu_api's episode
or anime IDs, which change when it restarts.
"""
import asyncio
import json
import re
import sqlite3
from contextlib import closing, suppress

import aiohttp

from .watch_history import film_title

# Comments kept per film; longer lists are sampled evenly across the film.
LIMIT = 30000
MATCH_TIMEOUT = aiohttp.ClientTimeout(total=20, connect=5)
COMMENT_TIMEOUT = aiohttp.ClientTimeout(total=90, connect=5)
MATCH_BYTES = 1024**2
COMMENT_BYTES = 24 * 1024**2
# danmu_api position codes: 4 bottom, 5 top; 7 (positioned) and 8 (code) cannot be drawn.
MODES = {4: 'bottom', 5: 'top'}
DROPPED = {7, 8}

_DIGITS = dict(zip('零一二两三四五六七八九', (0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))


class Unavailable(Exception):
    """danmu_api could not be reached or answered outside its contract."""


def _number(text):
    """`12`, `十二`, `二十` → int; Chinese numerals up to 99."""
    if text.isdigit():
        return int(text)
    if '十' not in text:
        return _DIGITS[text] if len(text) == 1 else None
    tens, _, ones = text.partition('十')
    return (_DIGITS[tens] if tens else 1) * 10 + (_DIGITS[ones] if ones else 0)


_NUMBER = r'([0-9]+|[零一二两三四五六七八九十]+)'
_SXXEYY = re.compile(r'S\d{1,2}E\d{1,4}', re.I)
_SEASON = re.compile(r'\s*第' + _NUMBER + r'季')
_EPISODE = re.compile(r'第' + _NUMBER + r'[集话話]|(?<![A-Za-z])EP?(\d{1,4})(?!\d)', re.I)


def match_name(film):
    """`(name, has_episode)` to send to danmu_api, which only understands `SxxEyy`.

    The film title (`film_title`: no random prefix, no extension) has Chinese episode
    numbers (`第N集`, `第N话`, `EN`) and season names (`第二季`) rewritten to `剧名 SxxEyy`.
    """
    title = film_title(film, None)
    if _SXXEYY.search(title):
        return title, True
    season = 1
    found = _SEASON.search(title)
    if found:
        season = _number(found[1]) or 1
        title = title[:found.start()] + title[found.end():]
    found = _EPISODE.search(title)
    if not found:
        return title.strip(), False
    episode = int(found[2]) if found[2] else _number(found[1])
    show = title[:found.start()].strip(' -_.[]【】()（）')
    return f'{show} S{season:02d}E{episode:02d}', True


def _accepted(answer, has_episode):
    """The `matches[0]` entry we trust (its `url` is a platform http link), or None.

    `isMatched` carries no confidence: without an episode number danmu_api takes episode 1
    of a series, so only a named episode or a film is accepted.
    """
    if not answer.get('isMatched') or not answer.get('matches'):
        return None
    found = answer['matches'][0]
    url = found.get('url')
    kind = str(found.get('type') or '') + str(found.get('typeDescription') or '')
    if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
        return None
    if not has_episode and '电影' not in kind:
        return None
    return found


def convert(raw):
    """danmu_api `comments` → `[{time, mode, color, text}]` by time, at most LIMIT."""
    rows = []
    for item in raw:
        time, mode, color = item['p'].split(',')[:3]
        mode = int(mode)
        if mode in DROPPED:
            continue
        rows.append({'time': float(time), 'mode': MODES.get(mode, 'scroll'),
                     'color': '#%06x' % (int(color) & 0xffffff), 'text': str(item['m'])})
    rows.sort(key=lambda row: row['time'])
    if len(rows) > LIMIT:
        rows = [rows[i * len(rows) // LIMIT] for i in range(LIMIT)]
    return rows


class ExternalDanmaku:
    def __init__(self, base_url, database):
        self.base_url = (base_url or '').rstrip('/')
        self.enabled = bool(self.base_url)
        self.database = database
        self._queue = []
        self._worker = None
        self._fetching = asyncio.Lock()
        self._session = None
        with closing(sqlite3.connect(self.database, timeout=3)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS external_matches (file TEXT PRIMARY KEY, status TEXT NOT NULL, '
                       'url TEXT, anime_title TEXT, episode_title TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS external_comments (url TEXT PRIMARY KEY, comments TEXT NOT NULL)')

    def _db(self):
        return closing(sqlite3.connect(self.database, timeout=3))

    def track(self, films):
        """Match, in the background and one at a time, every film of `films` still untried.

        When danmu_api is unavailable nothing is recorded; a later call tries again.
        """
        if not self.enabled:
            return
        with self._db() as db:
            known = {row[0] for row in db.execute('SELECT file FROM external_matches')}
        self._queue += [film for film in films if film not in known and film not in self._queue]
        if self._queue and (self._worker is None or self._worker.done()):
            self._worker = asyncio.create_task(self._match_queue())

    async def _match_queue(self):
        while self._queue:
            film = self._queue[0]
            try:
                await self._match(film)
            except Unavailable:
                self._queue.clear()
                return
            self._queue.remove(film)

    async def _match(self, film):
        name, has_episode = match_name(film)
        answer = await self._request('POST', '/api/v2/match', MATCH_TIMEOUT, MATCH_BYTES, json={'fileName': name})
        if not isinstance(answer, dict) or not answer.get('success'):
            raise Unavailable('danmu_api match failed')
        found = _accepted(answer, has_episode)
        with self._db() as db, db:
            db.execute('INSERT OR REPLACE INTO external_matches(file,status,url,anime_title,episode_title) VALUES(?,?,?,?,?)',
                       (film, 'matched', found['url'], found.get('animeTitle'), found.get('episodeTitle')) if found
                       else (film, 'unmatched', None, None, None))

    async def comments(self, film):
        """`{'status', 'comments'}` of a library film; matched films also carry `title`.

        Comments of a matched film are fetched by platform link, one fetch at a time across
        the site, and cached unless danmu_api returned none. Raises Unavailable.
        """
        with self._db() as db:
            row = db.execute('SELECT status,url,anime_title,episode_title FROM external_matches WHERE file=?',
                             (film,)).fetchone()
        if row is None:
            return {'status': 'untried', 'comments': []}
        status, url, anime, episode = row
        if status != 'matched':
            return {'status': status, 'comments': []}
        return {'status': status, 'title': {'anime': anime, 'episode': episode}, 'comments': await self._cached(url)}

    async def _cached(self, url):
        async with self._fetching:
            with self._db() as db:
                row = db.execute('SELECT comments FROM external_comments WHERE url=?', (url,)).fetchone()
            if row:
                return json.loads(row[0])
            answer = await self._request('GET', '/api/v2/comment', COMMENT_TIMEOUT, COMMENT_BYTES,
                                         params={'url': url, 'format': 'json'})
            try:
                rows = convert(answer['comments'])
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise Unavailable('danmu_api comments are malformed') from error
            if rows:
                with self._db() as db, db:
                    db.execute('INSERT OR REPLACE INTO external_comments(url,comments) VALUES(?,?)',
                               (url, json.dumps(rows, ensure_ascii=False)))
            return rows

    def forget(self, film):
        """Drop the match of a deleted film, and its cached comments unless another film shares them."""
        with self._db() as db, db:
            db.execute('DELETE FROM external_matches WHERE file=?', (film,))
            db.execute('DELETE FROM external_comments WHERE url NOT IN '
                       '(SELECT url FROM external_matches WHERE url IS NOT NULL)')

    async def _request(self, method, path, timeout, limit, **options):
        try:
            async with self._session.request(method, self.base_url + path, timeout=timeout, **options) as response:
                body = bytearray()
                async for block in response.content.iter_chunked(65536):
                    body += block
                    if len(body) > limit:
                        raise Unavailable('danmu_api response is too large')
                if response.status != 200:
                    raise Unavailable('danmu_api answered ' + str(response.status))
                return json.loads(body)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise Unavailable(str(error)) from error

    async def lifecycle(self, app):
        """cleanup_ctx: opens the HTTP session and stops background matching at shutdown."""
        self._session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=2), trust_env=False)
        yield
        if self._worker:
            self._worker.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker
        await self._session.close()
