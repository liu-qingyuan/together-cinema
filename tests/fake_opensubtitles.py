"""A local stand-in for the OpenSubtitles.com REST API v1, shaped after its documentation and
Subliminal's `opensubtitlescom` provider (not measured against the real service).

Every request needs the `Api-Key` header and a `User-Agent`; `/infos/user` and `/download` also
need the bearer token `/login` hands out. `/subtitles` answers by `moviehash`, else by `query`,
filtered by `languages`. `/download` costs one of `remaining` downloads and answers a `link` on
this fake; past the quota it answers 406 with `remaining` -1. `status` forces an answer for
every request (e.g. 429, 503).
"""
from aiohttp import web

API_KEY = 'fake-opensubtitles-key'
USERNAME, PASSWORD = 'cinema', 'fake-password'
SRT = '1\n00:00:00,000 --> 00:01:00,000\n{}\n'


def result(file_id, release, language, text=None, hash_match=False):
    """One `data` entry of `GET /subtitles`; `text` is the cue of its file."""
    return {'id': str(file_id * 10), 'type': 'subtitle', 'text': text or release, 'attributes': {
        'subtitle_id': str(file_id * 10), 'language': language, 'download_count': 1200, 'hearing_impaired': False,
        'release': release, 'moviehash_match': hash_match, 'uploader': {'name': 'fixture'},
        'feature_details': {'title': release, 'year': 2023},
        'files': [{'file_id': file_id, 'cd_number': 1, 'file_name': release + '.srt'}]}}


class FakeOpenSubtitles:
    def __init__(self):
        self.by_hash = {}     # moviehash -> [result(...)]
        self.by_query = {}    # lower-case query -> [result(...)]
        self.remaining = 20
        self.status = None    # forced HTTP status for every request
        self.requests = []    # (path, params or json, headers)
        self.tokens = set()
        self.app = web.Application()
        for method, path, handler in (('POST', '/api/v1/login', self.login), ('GET', '/api/v1/subtitles', self.search),
                                      ('GET', '/api/v1/infos/user', self.user), ('POST', '/api/v1/download', self.download),
                                      ('GET', '/files/{file_id}.srt', self.file)):
            self.app.router.add_route(method, path, handler)

    def results(self):
        return {int(item['attributes']['files'][0]['file_id']): item
                for items in [*self.by_hash.values(), *self.by_query.values()] for item in items}

    async def check(self, request, authenticated=False):
        body = await request.json() if request.method == 'POST' else dict(request.query)
        self.requests.append((request.path.removeprefix('/api/v1'), body, dict(request.headers)))
        if self.status:
            return web.json_response({'message': f'forced {self.status}'}, status=self.status, headers={'Retry-After': '1'})
        if request.headers.get('Api-Key') != API_KEY or not request.headers.get('User-Agent', '').startswith('TogetherCinema'):
            return web.json_response({'message': 'You cannot consume this service'}, status=403)
        if authenticated and request.headers.get('Authorization', '').removeprefix('Bearer ') not in self.tokens:
            return web.json_response({'message': 'invalid token'}, status=401)
        return body

    async def login(self, request):
        body = await self.check(request)
        if isinstance(body, web.Response):
            return body
        if (body.get('username'), body.get('password')) != (USERNAME, PASSWORD):
            return web.json_response({'message': 'Error, invalid username/password', 'status': 401}, status=401)
        token = f'token-{len(self.tokens) + 1}'
        self.tokens.add(token)
        return web.json_response({'user': {'allowed_downloads': 20, 'level': 'Sub leecher', 'vip': False},
                                  'base_url': 'api.opensubtitles.com', 'token': token, 'status': 200})

    async def search(self, request):
        params = await self.check(request)
        if isinstance(params, web.Response):
            return params
        wanted = set(params['languages'].split(','))
        found = self.by_hash.get(params['moviehash'], []) if 'moviehash' in params else \
            self.by_query.get(params['query'], [])
        data = [{key: value for key, value in item.items() if key != 'text'}
                for item in found if item['attributes']['language'] in wanted]
        return web.json_response({'total_pages': 1, 'total_count': len(data), 'per_page': 60, 'page': 1, 'data': data})

    async def user(self, request):
        body = await self.check(request, authenticated=True)
        if isinstance(body, web.Response):
            return body
        return web.json_response({'data': {'allowed_downloads': 20, 'remaining_downloads': self.remaining,
                                           'downloads_count': 20 - self.remaining, 'vip': False}})

    async def download(self, request):
        body = await self.check(request, authenticated=True)
        if isinstance(body, web.Response):
            return body
        if self.remaining < 1:
            return web.json_response({'requests': 21, 'remaining': -1, 'message': 'You have downloaded your allowed '
                                      '20 subtitles for 24h.', 'reset_time_utc': '2026-12-08T00:00:00.000Z'}, status=406)
        self.remaining -= 1
        file_id = int(body['file_id'])
        return web.json_response({'link': str(request.url.with_path(f'/files/{file_id}.srt').with_query({})),
                                  'file_name': f'{file_id}.srt', 'requests': 20 - self.remaining,
                                  'remaining': self.remaining, 'message': 'Your quota will be renewed in 23 hours',
                                  'reset_time_utc': '2026-12-08T00:00:00.000Z'})

    async def file(self, request):
        item = self.results()[int(request.match_info['file_id'])]
        return web.Response(body=SRT.format(item['text']).encode(), content_type='application/x-subrip')

    def base_url(self, server):
        """`OPENSUBTITLES_API_URL` for this fake."""
        return str(server.make_url('/api/v1'))

    def environ(self, server):
        """The settings that turn OpenSubtitles on against this fake."""
        return {'OPENSUBTITLES_API_KEY': API_KEY, 'OPENSUBTITLES_USERNAME': USERNAME,
                'OPENSUBTITLES_PASSWORD': PASSWORD, 'OPENSUBTITLES_API_URL': self.base_url(server)}
