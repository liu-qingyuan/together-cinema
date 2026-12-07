"""A network source's own subtitles (#74): the human-made ones yt-dlp lists under `subtitles`,
never `automatic_captions`, added to the page's shared subtitle list as `site` tracks.

The extractor picks them (`choose`); the server downloads each through the public-address
request path, converts it as an upload is converted and adds it (`store`). A page's site
tracks are fetched once: a page that already has them is left alone when resolved again."""
import asyncio
import logging
import re

import aiohttp

from . import subtitles

# Formats in order of preference; all of them convert to WebVTT as an upload does.
FORMATS = ('vtt', 'srt', 'ass', 'ssa')
LIMIT = 8  # tracks kept of a page: one per language the site names
PREFERRED = ('zh', 'en')  # first among them when a site offers more than LIMIT languages


def language(key):
    """The subtitle list's language of a yt-dlp language key (`en`, `en-US`, `zh-Hans`)."""
    lang = key.split('-')[0].lower()
    return lang if re.fullmatch(r'[a-z]{2,3}', lang) else 'und'


def choose(info):
    """`[{key, ext, url}]` of the human-made subtitles of yt-dlp's `info`: one per language
    key in its most convertible format, at most LIMIT, Chinese and English first."""
    found = []
    for key, formats in (info.get('subtitles') or {}).items():
        if not isinstance(key, str) or key == 'live_chat' or not isinstance(formats, list):
            continue
        usable = [f for f in formats if isinstance(f, dict) and f.get('ext') in FORMATS
                  and isinstance(f.get('url'), str) and f['url'].startswith('https://')]
        if usable:
            best = min(usable, key=lambda f: FORMATS.index(f['ext']))
            found.append({'key': key[:40], 'ext': best['ext'], 'url': best['url']})
    order = lambda t: PREFERRED.index(language(t['key'])) if language(t['key']) in PREFERRED else len(PREFERRED)
    return sorted(found, key=order)[:LIMIT]


async def store(data_dir, owner, tracks, fetch, lock):
    """Download, convert and add the page `owner`'s site `tracks` unless it has some already;
    `fetch(url)` returns a file's bytes. True when tracks were added. A track that fails is
    skipped; the others still join."""
    if any(t['source'] == 'site' for t in subtitles.list_subtitles(data_dir, owner)['tracks']):
        return False
    converted = []
    for track in tracks[:LIMIT]:
        try:
            raw = await fetch(track['url'])
            vtt = await asyncio.to_thread(subtitles.to_vtt, raw, 'site.' + track['ext'])
        except (ValueError, OSError, aiohttp.ClientError, asyncio.TimeoutError) as error:
            logging.warning('Skipped a site subtitle of %s: %s', owner, error)
            continue
        converted.append((vtt, track['key']))
    async with lock:
        if not converted or any(t['source'] == 'site' for t in subtitles.list_subtitles(data_dir, owner)['tracks']):
            return False
        for vtt, key in converted:
            subtitles.add_track(data_dir, owner, vtt, language(key), 'site', key)
    return True
