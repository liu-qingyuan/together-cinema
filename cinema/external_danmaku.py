"""External danmaku for library films and network sources, fetched from a self-hosted
danmu_api (ADR 0004).

`ExternalDanmaku(base_url, database, changed)` owns everything about danmu_api: its paths,
the name rewrite and strict match rule, the `p` field and position codes, request timeouts
and response size limits, and the one-at-a-time comment fetches. An empty `base_url`
disables the feature: no request is ever sent.

Every public method works on a record key: the library file name of an uploaded film, or
the normalised page address of a network source (`page_key`), which outlives its random
`net:` ID. A key is `untried` until its background match ends
in `matched` or `unmatched`, or a member chooses an episode. A matched key holds at most one
match per source, the platform of its http link (`tencent`, `iqiyi`, ...); clearing the last
one leaves it `unmatched`. Comments are cached per platform link, never by danmu_api's
episode or anime IDs, which change when it restarts; a link's cache not read for 90 days is
dropped (`expire`) and fetched again on the next play. `changed(key)` is awaited whenever the
matches of a key change, so rooms showing it can reload.
"""
import asyncio
import json
import re
import sqlite3
import time
from contextlib import closing, suppress
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from .watch_history import film_title

# Comments kept per film; longer lists are sampled evenly across the film.
LIMIT = 30000
# Cached comments of a link not read for this long are dropped (GLOSSARY: 缓存数据) and
# fetched again when next played; checked at watch start and then daily.
RETAIN_SECONDS = 90 * 86400
RETAIN_EVERY = 86400
MATCH_TIMEOUT = aiohttp.ClientTimeout(total=20, connect=5)
COMMENT_TIMEOUT = aiohttp.ClientTimeout(total=90, connect=5)
MATCH_BYTES = 1024**2
COMMENT_BYTES = 24 * 1024**2
# danmu_api position codes: 4 bottom, 5 top; 7 (positioned) and 8 (code) cannot be drawn.
MODES = {4: 'bottom', 5: 'top'}
DROPPED = {7, 8}
# Platforms danmu_api recognises by link host (its detectPlatformFromUrl); a match's source.
# Links on any other host are never sent to danmu_api, which would forward them elsewhere.
PLATFORMS = {'qq.com': 'tencent', 'iqiyi.com': 'iqiyi', 'mgtv.com': 'mgtv', 'youku.com': 'youku',
             'bilibili.com': 'bilibili', 'b23.tv': 'bilibili', 'miguvideo.com': 'migu',
             'sohu.com': 'sohu', 'le.com': 'le'}
# Network source pages matched by their own link: Bilibili, Tencent Video, iQIYI, Youku and
# Mango TV, by exact host. Every other page is matched by its title alone.
PAGE_HOSTS = {'www.bilibili.com': 'bilibili', 'm.bilibili.com': 'bilibili', 'bilibili.com': 'bilibili',
              'b23.tv': 'bilibili', 'v.qq.com': 'tencent', 'm.v.qq.com': 'tencent',
              'www.iqiyi.com': 'iqiyi', 'm.iqiyi.com': 'iqiyi', 'v.youku.com': 'youku', 'm.youku.com': 'youku',
              'www.mgtv.com': 'mgtv', 'm.mgtv.com': 'mgtv'}

_DIGITS = dict(zip('零一二两三四五六七八九', (0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))


class Unavailable(Exception):
    """danmu_api could not be reached or answered outside its contract."""


class Expired(Unavailable):
    """danmu_api no longer knows a searched anime ID (it restarted): search again."""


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
_TECHNICAL = re.compile(r'[\s._-](?:(?:19|20)\d{2}|\d{3,4}p|WEB|BluRay|HDTV|[xh]\.?26[45])', re.I)


def _rewrite(title):
    """`(剧名 SxxEyy, True)`, or `(title, False)` when it names no episode."""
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


def match_name(film):
    """`(name, has_episode)` to send to danmu_api, which only understands `SxxEyy`.

    The film title (`film_title`: no random prefix, no extension) has Chinese episode
    numbers (`第N集`, `第N话`, `EN`) and season names (`第二季`) rewritten to `剧名 SxxEyy`.
    """
    return _rewrite(film_title(film, None))


def search_keyword(title):
    """The show name of a film title, to prefill a manual search: no season, episode or
    technical fields (year, resolution, source), dots and underscores as spaces."""
    name = _SXXEYY.split(_rewrite(title)[0])[0]
    name = _TECHNICAL.split(name)[0]
    return ' '.join(re.sub(r'[._]+', ' ', name).split()).strip(' -[]【】()（）') or title


def platform(url):
    """The source name of a platform http link, or None for any other link."""
    if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
        return None
    host = urlsplit(url).hostname or ''
    return next((name for domain, name in PLATFORMS.items() if host == domain or host.endswith('.' + domain)), None)


def page_key(url):
    """The record key of a network source: its page address with scheme and host in lower
    case and without `#` fragment; the query stays (Bilibili tells episodes by `?p=`)."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ''))


def page_platform(url):
    """The source of a page on one of the five platforms whose page links danmu_api reads
    (an exact host list), or None: any other page is only matched by its title."""
    return PAGE_HOSTS.get(urlsplit(url).hostname or '')


_PLACEHOLDER = re.compile(r'(网页视频 \d+|网络影片)')
_SITE_SUFFIX = re.compile(r'_|\s*[|｜]\s*|\s+[-–—]\s+')
_WATCH_SUFFIX = re.compile(r'[\s_\-–—]*(?:高清|免费|全集|完整版)*在线(?:观看|播放|看).*$')
_TAGS = re.compile(r'^(?:\s*【[^】]*】)+')
_VIDEO_EXTENSION = re.compile(r'\.(?:mp4|m4v|webm|mkv|m3u8)$', re.I)


def page_name(title):
    """`(name, has_episode)` for a network source's page title, or None for a resolver
    placeholder (`网页视频 N`, an empty title shown as `网络影片`), which is never sent.

    Drops the resolver's ` · 片源N`, site names after `_`, `|` or ` - `, `在线观看`-style
    endings, leading `【…】` tags and a video extension, then rewrites like a film name."""
    title = re.sub(r'\s*·\s*片源\d+$', '', ' '.join(str(title).split()))
    if _PLACEHOLDER.fullmatch(title):
        return None
    title = next((part for part in _SITE_SUFFIX.split(title) if part.strip()), title)
    title = _TAGS.sub('', _WATCH_SUFFIX.sub('', title)).strip()
    return _rewrite(_VIDEO_EXTENSION.sub('', title))


def page_keyword(title):
    """`search_keyword` for a network source's page title; empty for a placeholder."""
    name = page_name(title)
    return search_keyword(name[0]) if name else ''


def _accepted(answer, has_episode):
    """The `matches[0]` entry we trust (its `url` is a platform http link), or None.

    `isMatched` carries no confidence: without an episode number danmu_api takes episode 1
    of a series, so only a named episode or a film is accepted.
    """
    if not answer.get('isMatched') or not answer.get('matches'):
        return None
    found = answer['matches'][0]
    kind = str(found.get('type') or '') + str(found.get('typeDescription') or '')
    if not platform(found.get('url')):
        return None
    if not has_episode and '电影' not in kind:
        return None
    return found


def _sampled(rows):
    rows.sort(key=lambda row: row['time'])
    if len(rows) > LIMIT:
        rows = [rows[i * len(rows) // LIMIT] for i in range(LIMIT)]
    return rows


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
    return _sampled(rows)


def merge(sources):
    """Comments of several sources as one list: a comment whose text another source already
    has at the same time to 0.1 s is dropped; by time, at most LIMIT."""
    rows, seen = [], set()
    for comments in sources:
        keys = [(round(row['time'], 1), row['text']) for row in comments]
        rows += [row for row, key in zip(comments, keys) if key not in seen]
        seen.update(keys)
    return _sampled(rows)


class ExternalDanmaku:
    def __init__(self, base_url, database, changed):
        self.base_url = (base_url or '').rstrip('/')
        self.enabled = bool(self.base_url)
        self.database = database
        self.changed = changed
        self._queue = []
        self._pages = {}  # network source page key -> its raw title
        self._worker = None
        self._fetching = asyncio.Lock()
        self._session = None
        with closing(sqlite3.connect(self.database, timeout=3)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS external_status (key TEXT PRIMARY KEY, status TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS external_sources (key TEXT NOT NULL, source TEXT NOT NULL, '
                       'url TEXT NOT NULL, anime_title TEXT, episode_title TEXT, PRIMARY KEY (key, source))')
            db.execute('CREATE TABLE IF NOT EXISTS external_comments (url TEXT PRIMARY KEY, comments TEXT NOT NULL, '
                       'used_at REAL NOT NULL)')
            # Caches from before retention (#88) count as used at the upgrade.
            if 'used_at' not in {column[1] for column in db.execute('PRAGMA table_info(external_comments)')}:
                db.execute(f'ALTER TABLE external_comments ADD COLUMN used_at REAL NOT NULL DEFAULT {time.time()!r}')
            # The first version kept one match per film in external_matches(file PRIMARY KEY, ...).
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_matches'").fetchone():
                rows = db.execute('SELECT file,status,url,anime_title,episode_title FROM external_matches').fetchall()
                db.executemany('INSERT OR IGNORE INTO external_status(key,status) VALUES(?,?)',
                               [(file, status) for file, status, *_ in rows])
                db.executemany('INSERT OR IGNORE INTO external_sources VALUES(?,?,?,?,?)',
                               [(file, platform(url) or urlsplit(url).hostname, url, anime, episode)
                                for file, status, url, anime, episode in rows if status == 'matched'])
                db.execute('DROP TABLE external_matches')

    def _db(self):
        return closing(sqlite3.connect(self.database, timeout=3))

    def track(self, keys):
        """Match, in the background and one at a time, every key of `keys` still untried.

        When danmu_api is unavailable nothing is recorded; a later call tries again.
        """
        if not self.enabled:
            return
        with self._db() as db:
            known = {row[0] for row in db.execute('SELECT key FROM external_status')}
        self._queue += [key for key in keys if key not in known and key not in self._queue]
        if self._queue and (self._worker is None or self._worker.done()):
            self._worker = asyncio.create_task(self._match_queue())

    def track_page(self, key, title):
        """Like `track`, for the network source page `key` (see `page_key`) titled `title`:
        a page of a recognised platform is matched by its own link, any other page by its
        tidied title (`page_name`); its link is never sent to danmu_api."""
        if self.enabled:
            self._pages[key] = title
            self.track([key])

    def statuses(self, keys):
        """`{key: 'untried' | 'matched' | 'unmatched'}` for every key of `keys`."""
        with self._db() as db:
            known = dict(db.execute('SELECT key,status FROM external_status'))
        return {key: known.get(key, 'untried') for key in keys}

    async def _match_queue(self):
        while self._queue:
            key = self._queue[0]
            try:
                await self._match(key)
            except Unavailable:
                self._queue.clear()
                return
            self._queue.remove(key)

    async def _match(self, key):
        title = self._pages.get(key)
        if title is None:
            found = await self._ask(*match_name(key))
        elif page_platform(key):
            found = {'url': key, 'animeTitle': title, 'episodeTitle': key}
        else:
            name = page_name(title)
            found = name and await self._ask(*name)
        with self._db() as db, db:
            # A member may have chosen a match while this one was running: theirs stays.
            if not db.execute('INSERT OR IGNORE INTO external_status(key,status) VALUES(?,?)',
                              (key, 'matched' if found else 'unmatched')).rowcount or not found:
                return
            db.execute('INSERT INTO external_sources VALUES(?,?,?,?,?)', (
                key, platform(found['url']), found['url'], found.get('animeTitle'), found.get('episodeTitle')))
        await self.changed(key)

    async def _ask(self, name, has_episode):
        """danmu_api's match for `name` if the strict rule accepts it, else None."""
        answer = await self._request('POST', '/api/v2/match', MATCH_TIMEOUT, MATCH_BYTES, json={'fileName': name})
        if not isinstance(answer, dict) or not answer.get('success'):
            raise Unavailable('danmu_api match failed')
        return _accepted(answer, has_episode)

    def matches(self, key):
        """`{'status', 'matches': [{source, anime, episode}]}` of a key, by source."""
        with self._db() as db:
            status = db.execute('SELECT status FROM external_status WHERE key=?', (key,)).fetchone()
            rows = db.execute('SELECT source,anime_title,episode_title FROM external_sources WHERE key=? '
                              'ORDER BY source', (key,)).fetchall()
        return {'status': status[0] if status else 'untried',
                'matches': [{'source': source, 'anime': anime, 'episode': episode} for source, anime, episode in rows]}

    async def choose(self, key, url, anime, episode):
        """Set the match of the link's source to this episode, replacing that source's
        previous match and keeping other sources. `url` must be a platform http link."""
        source = platform(url)
        if source is None:
            raise ValueError('not a recognised platform link')
        with self._db() as db, db:
            db.execute('INSERT OR REPLACE INTO external_status(key,status) VALUES(?,?)', (key, 'matched'))
            db.execute('INSERT OR REPLACE INTO external_sources VALUES(?,?,?,?,?)', (key, source, url, anime, episode))
        await self.changed(key)
        return self.matches(key)

    async def clear(self, key, source):
        """Remove the match of one source; without any left the key is `unmatched`."""
        with self._db() as db, db:
            db.execute('DELETE FROM external_sources WHERE key=? AND source=?', (key, source))
            if not db.execute('SELECT 1 FROM external_sources WHERE key=?', (key,)).fetchone():
                db.execute('INSERT OR REPLACE INTO external_status(key,status) VALUES(?,?)', (key, 'unmatched'))
            self._drop_unused_comments(db)
        await self.changed(key)
        return self.matches(key)

    async def search(self, keyword):
        """Candidate works for a keyword: `[{id, title, source, type, episodes}]`. Their IDs
        only last while the current danmu_api process runs. Raises Unavailable."""
        answer = await self._request('GET', '/api/v2/search/anime', MATCH_TIMEOUT, MATCH_BYTES,
                                     params={'keyword': keyword})
        try:
            return [{'id': int(item['animeId']), 'title': str(item['animeTitle']), 'source': str(item.get('source') or ''),
                     'type': str(item.get('typeDescription') or item.get('type') or ''),
                     'episodes': int(item.get('episodeCount') or 0)} for item in answer['animes']]
        except (KeyError, TypeError, ValueError) as error:
            raise Unavailable('danmu_api search is malformed') from error

    async def episodes(self, anime_id):
        """Episodes of a searched work that have a platform http link:
        `[{title, number, url, source}]`. Raises Expired when danmu_api forgot the ID."""
        answer = await self._request('GET', f'/api/v2/bangumi/{anime_id}', MATCH_TIMEOUT, MATCH_BYTES)
        try:
            return [{'title': str(item['episodeTitle']), 'number': str(item.get('episodeNumber') or ''),
                     'url': item['url'], 'source': platform(item['url'])}
                    for item in answer['bangumi']['episodes'] if platform(item.get('url'))]
        except (KeyError, TypeError, AttributeError) as error:
            raise Unavailable('danmu_api episodes are malformed') from error

    async def comments(self, key):
        """`{'status', 'matches', 'comments'}` of a key; the comments of every matched source,
        merged (see `merge`).

        Comments are fetched by platform link, one fetch at a time across the site, and
        cached unless danmu_api returned none. Raises Unavailable.
        """
        result = self.matches(key)
        with self._db() as db:
            urls = [row[0] for row in db.execute('SELECT url FROM external_sources WHERE key=? ORDER BY source', (key,))]
        return {**result, 'comments': merge([await self._cached(url) for url in urls])}

    async def _cached(self, url):
        async with self._fetching:
            with self._db() as db, db:
                row = db.execute('SELECT comments FROM external_comments WHERE url=?', (url,)).fetchone()
                if row:
                    db.execute('UPDATE external_comments SET used_at=? WHERE url=?', (time.time(), url))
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
                    db.execute('INSERT OR REPLACE INTO external_comments(url,comments,used_at) VALUES(?,?,?)',
                               (url, json.dumps(rows, ensure_ascii=False), time.time()))
            return rows

    def forget(self, key):
        """Drop the matches of a deleted film, and cached comments no other match uses."""
        with self._db() as db, db:
            db.execute('DELETE FROM external_status WHERE key=?', (key,))
            db.execute('DELETE FROM external_sources WHERE key=?', (key,))
            self._drop_unused_comments(db)

    def expire(self, now):
        """Drop cached comments last read more than RETAIN_SECONDS before `now`. Matches stay:
        they are members' choices or cheap to redo, and the comments are fetched again."""
        with self._db() as db, db:
            db.execute('DELETE FROM external_comments WHERE used_at < ?', (now - RETAIN_SECONDS,))

    @staticmethod
    def _drop_unused_comments(db):
        db.execute('DELETE FROM external_comments WHERE url NOT IN (SELECT url FROM external_sources)')

    async def _request(self, method, path, timeout, limit, **options):
        try:
            async with self._session.request(method, self.base_url + path, timeout=timeout, **options) as response:
                body = bytearray()
                async for block in response.content.iter_chunked(65536):
                    body += block
                    if len(body) > limit:
                        raise Unavailable('danmu_api response is too large')
                if response.status == 404 and path.startswith('/api/v2/bangumi/'):
                    raise Expired('danmu_api no longer knows this anime')
                if response.status != 200:
                    raise Unavailable('danmu_api answered ' + str(response.status))
                return json.loads(body)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise Unavailable(str(error)) from error

    async def lifecycle(self, app):
        """cleanup_ctx: opens the HTTP session and expires the comment cache now and daily;
        stops both and background matching at shutdown."""
        self._session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=2), trust_env=False)
        self.expire(time.time())
        retention = asyncio.create_task(self._expire_daily())
        yield
        for task in (self._worker, retention):
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await self._session.close()

    async def _expire_daily(self):
        while True:
            await asyncio.sleep(RETAIN_EVERY)
            self.expire(time.time())
