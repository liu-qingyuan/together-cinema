"""A local stand-in for danmu_api 1.22.2, shaped after the measurements in issue #37.

Paths carry the access token (`/<token>/api/v2/...`), as the real service does. `match`
answers by the exact `fileName` it receives; `comment?url=` answers by platform URL.
Unknown names are `isMatched: false`; unknown URLs return `count: 0`, as risk control does.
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


class FakeDanmuApi:
    def __init__(self):
        self.matches = {}    # fileName -> matches[0] entry
        self.comments = {}   # platform url -> [comment(...)]
        self.requests = []   # ('match', fileName) / ('comment', url)
        self.available = True
        self.comment_delay = 0
        self.active_comment_requests = 0
        self.max_comment_requests = 0
        self.app = web.Application()
        self.app.router.add_post('/{token}/api/v2/match', self.match)
        self.app.router.add_get('/{token}/api/v2/comment', self.comment)

    def check(self, request):
        if request.match_info['token'] != TOKEN:
            raise web.HTTPUnauthorized(text='{"errorCode":401,"success":false,"errorMessage":"Unauthorized"}')
        if not self.available:
            raise web.HTTPServiceUnavailable()

    async def match(self, request):
        name = (await request.json())['fileName']
        self.requests.append(('match', name))
        self.check(request)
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

    def base_url(self, server):
        """`WATCH_DANMU_API_URL` for this fake: the service root plus its token path."""
        return str(server.make_url('/' + TOKEN))
