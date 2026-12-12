"""Subtitles searched and downloaded from OpenSubtitles.com (REST API v1), for subtitle matching.

`OpenSubtitles(api_key, username, password, base_url)` owns everything about the service: its
paths, the `Api-Key` and `User-Agent` headers, the account login whose token downloads need,
timeouts and size limits. Without all three of key, username and password it is disabled and
never sends a request. `configure` swaps the credentials when the administrator saves new ones.

Searching costs no download quota; `download` does, and answers with the account's remaining
downloads, as `quota` does. A 429 or a remaining count of 0 raises `QuotaExhausted`; a refused
key or account `AuthFailed`; anything else outside the contract `Unavailable`.
"""
import asyncio
import json
import os
import struct

import aiohttp

API_URL = 'https://api.opensubtitles.com/api/v1'
USER_AGENT = 'TogetherCinema v1'
TIMEOUT = aiohttp.ClientTimeout(total=20, connect=5)
ANSWER_BYTES = 1024**2
SUBTITLE_BYTES = 2 * 1024**2
RESULTS = 30
# Languages searched unless a member picks others: Chinese (both scripts) and English.
DEFAULT_LANGUAGES = 'en,zh-cn,zh-tw'
_CHUNK = 64 * 1024


class Unavailable(Exception):
    """OpenSubtitles could not be reached or answered outside its contract."""


class AuthFailed(Unavailable):
    """OpenSubtitles refused the API key or the account."""


class QuotaExhausted(Unavailable):
    """The account has no downloads left today (remaining 0, or HTTP 429)."""


def moviehash(path):
    """OpenSubtitles' hash of a film file: its size plus every little-endian uint64 of its first
    and last 64 KiB, modulo 2**64, as 16 hex digits; None for files under 128 KiB."""
    size = os.path.getsize(path)
    if size < 2 * _CHUNK:
        return None
    total = size
    with open(path, 'rb') as f:
        for offset in (0, size - _CHUNK):
            f.seek(offset)
            total += sum(struct.unpack('<8192Q', f.read(_CHUNK)))
    return '%016x' % (total & 0xFFFFFFFFFFFFFFFF)


def languages(text):
    """OpenSubtitles language codes (`zh-cn`, `en`, `pt-br`), comma separated, sorted and
    lower case as the API wants them; ValueError when one is not a code."""
    codes = sorted({code.strip().lower() for code in str(text).split(',') if code.strip()})
    if not 1 <= len(codes) <= 8 or not all(len(code) in (2, 3, 5) and code[:2].isalpha() and
                                           (len(code) != 5 or code[2] == '-' and code[3:].isalpha())
                                           for code in codes):
        raise ValueError('invalid subtitle languages')
    return ','.join(codes)


def track_language(code):
    """A subtitle list language for an OpenSubtitles one: `zh-cn` / `zh-tw` → `zh`, `pt-br` → `pt`."""
    return str(code).lower().split('-')[0]


class OpenSubtitles:
    def __init__(self, api_key, username, password, base_url=None):
        self.base_url = (base_url or API_URL).rstrip('/')
        self._login_lock = asyncio.Lock()
        self._session = None
        self.configure(api_key, username, password)

    def configure(self, api_key, username, password):
        """Use these credentials from now on (saved at /admin); the older account's login is dropped."""
        self.api_key, self.username, self.password = api_key or '', username or '', password or ''
        self.enabled = bool(self.api_key and self.username and self.password)
        self._token = None

    def trial(self, api_key, username, password):
        """A client for other credentials on this one's connections, to test them before saving."""
        other = OpenSubtitles(api_key, username, password, self.base_url)
        other._session = self._session
        return other

    async def search(self, languages, query=None, moviehash=None):
        """`[{file_id, file_name, release, language, downloads, hash_match}]` for a query or a
        film hash in the given languages (see `languages`); at most RESULTS, by the service's order."""
        params = {'languages': languages, **({'moviehash': moviehash} if moviehash else {'query': query.lower()})}
        answer = await self._request('GET', '/subtitles', params=params)
        found = []
        try:
            for item in answer['data']:
                attributes = item['attributes']
                if not attributes.get('files'):
                    continue
                file = attributes['files'][0]
                found.append({'file_id': int(file['file_id']), 'file_name': str(file.get('file_name') or ''),
                              'release': str(attributes.get('release') or file.get('file_name') or file['file_id']),
                              'language': str(attributes['language']),
                              'downloads': int(attributes.get('download_count') or 0),
                              'hash_match': bool(attributes.get('moviehash_match'))})
        except (KeyError, TypeError, ValueError) as error:
            raise Unavailable('OpenSubtitles search is malformed') from error
        return found[:RESULTS]

    async def quota(self):
        """Downloads the account has left today."""
        answer = await self._request('GET', '/infos/user', authenticated=True)
        try:
            return int(answer['data']['remaining_downloads'])
        except (KeyError, TypeError, ValueError) as error:
            raise Unavailable('OpenSubtitles user info is malformed') from error

    async def download(self, file_id):
        """`(SRT bytes, remaining downloads)` of a search result's file; uses one download."""
        answer = await self._request('POST', '/download', authenticated=True,
                                     json={'file_id': int(file_id), 'sub_format': 'srt'})
        try:
            link, remaining = answer['link'], int(answer['remaining'])
        except (KeyError, TypeError, ValueError) as error:
            raise Unavailable('OpenSubtitles download is malformed') from error
        try:
            async with self._session.get(link, timeout=TIMEOUT, headers={'User-Agent': USER_AGENT}) as response:
                body = await self._read(response, SUBTITLE_BYTES)
                if response.status != 200:
                    raise Unavailable('OpenSubtitles file answered ' + str(response.status))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise Unavailable(str(error)) from error
        return bytes(body), remaining

    async def _login(self, stale):
        """The account's token, logging in again when it is still `stale` (refused)."""
        async with self._login_lock:
            if self._token is None or self._token == stale:
                answer = await self._send('POST', '/login', {}, json={'username': self.username,
                                                                     'password': self.password})
                if not isinstance(answer, dict) or not answer.get('token'):
                    raise Unavailable('OpenSubtitles login is malformed')
                self._token = str(answer['token'])
            return self._token

    async def _request(self, method, path, authenticated=False, **options):
        if not authenticated:
            return await self._send(method, path, {}, **options)
        token = await self._login(None)
        try:
            return await self._send(method, path, {'Authorization': 'Bearer ' + token}, **options)
        except AuthFailed:
            # A token lasts about a day: log in once more before giving up.
            token = await self._login(token)
            return await self._send(method, path, {'Authorization': 'Bearer ' + token}, **options)

    async def _send(self, method, path, headers, **options):
        headers = {'Api-Key': self.api_key, 'User-Agent': USER_AGENT, 'Accept': 'application/json', **headers}
        try:
            async with self._session.request(method, self.base_url + path, headers=headers, timeout=TIMEOUT,
                                             **options) as response:
                body = await self._read(response, ANSWER_BYTES)
                answer = json.loads(body) if body.strip() else {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise Unavailable(str(error) or type(error).__name__) from error
        if response.status == 200:
            return answer
        details = answer if isinstance(answer, dict) else {}
        reason = f'OpenSubtitles answered {response.status}' + (f': {details["message"]}' if details.get('message') else '')
        # Past the quota /download answers an error with `remaining` below 1 (#73: not checked on the real API).
        if response.status == 429 or isinstance(details.get('remaining'), int) and details['remaining'] < 1:
            raise QuotaExhausted(reason)
        raise (AuthFailed if response.status in (401, 403) else Unavailable)(reason)

    @staticmethod
    async def _read(response, limit):
        body = bytearray()
        async for block in response.content.iter_chunked(65536):
            body += block
            if len(body) > limit:
                raise Unavailable('OpenSubtitles answer is too large')
        return body

    async def lifecycle(self, app):
        """cleanup_ctx: the HTTP session (credentials may be set at /admin at any time)."""
        self._session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=2), trust_env=False)
        yield
        await self._session.close()
