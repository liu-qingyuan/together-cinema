"""A local stand-in for danmu_api 1.22.2, shaped after the measurements in issue #37.

Paths carry the access token (`/<token>/api/v2/...`), as the real service does. `match`
answers by the exact `fileName` it receives; `comment?url=` answers by platform URL.
Unknown names are `isMatched: false`; unknown URLs return `count: 0`, as risk control does.
`search/anime` answers by exact keyword; `bangumi/:animeId` only knows IDs searched since
the last `restart()` and otherwise answers 404 `Anime not found`, as the real service does.
"""
import asyncio

from aiohttp import web

TOKEN = 'fake-danmu-token'


def match(title, url, kind='国产剧', episode='第1集'):
    """One `matches[0]` entry of `POST /api/v2/match`."""
    return {'episodeId': 10001, 'animeId': 2000001, 'animeTitle': title + '(2023)【' + kind + '】from tencent',
            'episodeTitle': '【qq】 ' + title + ' ' + episode, 'type': kind, 'typeDescription': kind,
            'shift': 0, 'imageUrl': 'https://img.example/poster.jpg', 'url': url}


def comment(time, mode, color, text, source='qq'):
    """One entry of `comments`: `p` is `time,mode,decimal colour,[source]`."""
    return {'cid': 0, 'p': f'{time:.2f},{mode},{color},[{source}]', 'm': text, 't': round(time, 2), 'like': 3}


def anime(anime_id, title, source='tencent', kind='国产剧', count=1):
    """One entry of `animes` in `GET /api/v2/search/anime`."""
    return {'animeId': anime_id, 'bangumiId': str(anime_id), 'animeTitle': f'{title}(2023)【{kind}】from {source}',
            'type': kind, 'typeDescription': kind, 'imageUrl': 'https://img.example/poster.jpg',
            'startDate': '2023-01-01T00:00:00Z', 'episodeCount': count, 'rating': 0, 'isFavorited': True,
            'source': source, 'aliases': [title]}


def episode(episode_id, title, number, url):
    """One entry of `bangumi.episodes` in `GET /api/v2/bangumi/:animeId`."""
    return {'seasonId': 'season-1', 'episodeId': episode_id, 'episodeTitle': title, 'episodeNumber': str(number),
            'airDate': '2023-01-01T00:00:00Z', 'url': url}


class FakeDanmuApi:
    """`bangumi/:animeId` only knows anime IDs returned by a search since the last `restart()`,
    as danmu_api keeps them in process memory; other IDs are 404 `Anime not found`."""

    def __init__(self):
        self.matches = {}    # fileName -> matches[0] entry
        self.comments = {}   # platform url -> [comment(...)]
        self.animes = {}     # search keyword -> [anime(...)]
        self.episodes = {}   # animeId -> [episode(...)]
        self.requests = []   # ('match', fileName) / ('comment', url) / ('search', keyword) / ('bangumi', animeId)
        self.available = True
        self.match_delay = 0
        self.comment_delay = 0
        self.active_comment_requests = 0
        self.max_comment_requests = 0
        self.searched = set()
        self.app = web.Application()
        self.app.router.add_post('/{token}/api/v2/match', self.match)
        self.app.router.add_get('/{token}/api/v2/comment', self.comment)
        self.app.router.add_get('/{token}/api/v2/search/anime', self.search)
        self.app.router.add_get('/{token}/api/v2/bangumi/{anime}', self.bangumi)

    def restart(self):
        """Forget every anime ID, as a restarted danmu_api does."""
        self.searched.clear()

    def check(self, request):
        if request.match_info['token'] != TOKEN:
            raise web.HTTPUnauthorized(text='{"errorCode":401,"success":false,"errorMessage":"Unauthorized"}')
        if not self.available:
            raise web.HTTPServiceUnavailable()

    async def match(self, request):
        name = (await request.json())['fileName']
        self.requests.append(('match', name))
        self.check(request)
        await asyncio.sleep(self.match_delay)
        found = self.matches.get(name)
        return web.json_response({'errorCode': 0, 'success': True, 'errorMessage': '',
                                  'isMatched': found is not None, 'matches': [found] if found else []})

    async def comment(self, request):
        url = request.query['url']
        self.requests.append(('comment', url))
        self.check(request)
        self.active_comment_requests += 1
        self.max_comment_requests = max(self.max_comment_requests, self.active_comment_requests)
        try:
            await asyncio.sleep(self.comment_delay)
        finally:
            self.active_comment_requests -= 1
        rows = self.comments.get(url, [])
        return web.json_response({'count': len(rows), 'comments': rows})

    async def search(self, request):
        keyword = request.query['keyword']
        self.requests.append(('search', keyword))
        self.check(request)
        found = self.animes.get(keyword, [])
        self.searched |= {item['animeId'] for item in found}
        return web.json_response({'errorCode': 0, 'success': True, 'errorMessage': '',
                                  'tmdbSeasonBoundaries': None, 'animes': found})

    async def bangumi(self, request):
        anime_id = int(request.match_info['anime'])
        self.requests.append(('bangumi', anime_id))
        self.check(request)
        if anime_id not in self.searched:
            return web.json_response({'errorCode': 404, 'success': False, 'errorMessage': 'Anime not found',
                                      'bangumi': None}, status=404)
        return web.json_response({'errorCode': 0, 'success': True, 'errorMessage': '', 'bangumi': {
            'animeId': anime_id, 'bangumiId': str(anime_id), 'animeTitle': 'fake', 'type': '国产剧',
            'typeDescription': '国产剧', 'seasons': [], 'episodes': self.episodes.get(anime_id, [])}})

    def base_url(self, server):
        """`WATCH_DANMU_API_URL` for this fake: the service root plus its token path."""
        return str(server.make_url('/' + TOKEN))
