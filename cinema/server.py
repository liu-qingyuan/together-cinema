import asyncio
import base64
import re
from contextlib import suppress
import hashlib
import hmac
import json
import math
import os
import secrets
import logging
import sqlite3
import subprocess
import time
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web
from .parallel_upload import ParallelUploads
from . import playback_policy
from .conversion import CONVERSION_EXTENSIONS, PENDING, enqueue, list_jobs
from .danmaku import DanmakuStore
from .external_danmaku import (Expired, ExternalDanmaku, Unavailable, match_name, page_key, page_keyword, platform,
                               search_keyword)
from . import opensubtitles
from .watch_history import WatchHistory, film_title
from .covers import SharedCovers
from .library import EXTENSIONS, Library
from .external_media import ExternalMedia
from .network_library import NetworkLibrary, pick, shown
from .storage import free_bytes, has_room
from .subtitles import extract_subtitles, list_subtitles, subtitle_path, remove_subtitles
from . import subtitles
from . import site_subtitles
from .site_settings import ENVIRONMENT, SESSION_SECONDS, Rejected, SettingsResolver, SiteSettings

WEB_DIR = Path(__file__).resolve().parent.parent / 'web'
RATES = (.5, .75, 1, 1.25, 1.5, 2)
# Seconds a dropped host keeps the role, and an emptied room its network source, for a reconnect.
RECONNECT_GRACE = 60


def valid_rate(rate):
    return isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate in RATES


def clean_signal(signal):
    """Return the WebRTC offer/answer or ICE candidate fields to relay, or None to drop the signal."""
    if not isinstance(signal, dict) or len(json.dumps(signal)) > 12000:
        return None
    description = signal.get('description')
    if description is not None:
        if (not isinstance(description, dict) or description.get('type') not in ('offer', 'answer') or
                not isinstance(description.get('sdp'), str) or len(description['sdp']) > 10000 or
                'm=video' in description['sdp']):
            return None
        return {'description': {'type': description['type'], 'sdp': description['sdp']}}
    candidate = signal.get('candidate')
    if not isinstance(candidate, dict) or not isinstance(candidate.get('candidate'), str):
        return None
    mid, index, fragment = candidate.get('sdpMid'), candidate.get('sdpMLineIndex'), candidate.get('usernameFragment')
    if (len(candidate['candidate']) > 3000 or
            (mid is not None and (not isinstance(mid, str) or len(mid) > 64)) or
            (index is not None and (isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= 10)) or
            (fragment is not None and (not isinstance(fragment, str) or len(fragment) > 256))):
        return None
    return {'candidate': {k: v for k, v in candidate.items()
                          if k in ('candidate', 'sdpMid', 'sdpMLineIndex', 'usernameFragment')}}


class Room:
    def __init__(self, code="01"):
        self.code = code
        self.members = {}
        self.chat = []
        self.remembered_file = None
        self.last_used = time.monotonic()
        self.clients = {}
        self.host = None
        self.host_away = None  # the nickname of a host who dropped, holding the role until `host_back_by`
        self.host_back_by = 0.0
        self.file = None
        self.library_version = 0
        self.paused = True
        self.position = 0.0
        self.updated = time.monotonic()
        self.playback_rate = 1.0
        self.base_rate = 1.0
        self.boost_until = 0.0
        self.rate_dirty = False

    def expire_boost(self, now=None):
        now = time.monotonic() if now is None else now
        if not self.boost_until or now < self.boost_until:
            return False
        if not self.paused:
            self.position += max(0, self.boost_until - self.updated) * self.playback_rate
        self.updated = self.boost_until
        self.playback_rate, self.boost_until = self.base_rate, 0.0
        self.rate_dirty = True
        return True

    def reset_boost(self):
        now = time.monotonic()
        self.expire_boost(now)
        if not self.paused:
            self.position += max(0, now - self.updated) * self.playback_rate
        self.updated = now
        self.playback_rate, self.boost_until = self.base_rate, 0.0

    def invalidate_source(self, source):
        """Stop only if source is still selected; keep the chosen base rate and room identity.

        The caller owns source cleanup and broadcasting. Repeated or stale notices are no-ops.
        """
        if not source or self.file != source:
            return False
        self.reset_boost()
        self.file, self.paused, self.position = None, True, 0.0
        return True

    def set_boost(self, actor, active, file):
        if actor != self.host or not isinstance(active, bool) or file != self.file or not file:
            return False
        if active and self.paused:
            return False
        self.reset_boost()
        if active:
            self.playback_rate = 2.0
            self.boost_until = time.monotonic() + 3.0
        return True

    def set_rate(self, actor, rate, file):
        if actor != self.host or file != self.file or not file or not valid_rate(rate):
            return False
        self.reset_boost()
        self.base_rate = self.playback_rate = float(rate)
        return True

    def snapshot(self):
        now = time.monotonic()
        self.expire_boost(now)
        return dict(type='state', room=self.code, members=[dict(id=k, **v) for k,v in self.members.items()], host=self.host, file=self.file, paused=self.paused,
                    position=self.position + (0 if self.paused else max(0, now - self.updated) * self.playback_rate),
                    playback_rate=self.playback_rate, boosting=bool(self.boost_until), base_rate=self.base_rate,
                    online=len(self.clients), library_version=self.library_version, server_time=time.time(),
                    host_away=self.host_away)

    def take_host(self, peer, name):
        """Make a joining `peer` host if nobody holds the role or it is the host coming back."""
        if self.host is None and self.host_away in (None, name):
            self.host, self.host_away = peer, None

    def drop_host(self, name):
        """The host left: hold the role for them for `RECONNECT_GRACE` seconds."""
        self.reset_boost()
        self.host, self.host_away, self.host_back_by = None, name, time.monotonic() + RECONNECT_GRACE

    def expire_host_away(self):
        """Past the grace, hand the role to a member as before; True if it changed."""
        if self.host_away is None or time.monotonic() < self.host_back_by:
            return False
        self.host, self.host_away = next(iter(self.clients), None), None
        return True

    def update(self, actor, data, available):
        if actor != self.host:
            return False
        file = data.get('file', self.file)
        position = data.get('position', 0)
        paused = data.get('paused', True)
        if (file not in available or isinstance(position, bool) or
                not isinstance(position, (int, float)) or not math.isfinite(position) or
                not 0 <= position <= 604800 or not isinstance(paused, bool)):
            return False
        self.expire_boost()
        if file != self.file:
            self.remembered_file = None
            self.base_rate = 1.0
        if file != self.file or paused:
            self.playback_rate, self.boost_until = self.base_rate, 0.0
        self.file, self.position, self.paused = file, float(position), paused
        self.updated = time.monotonic()
        return True

    async def broadcast(self, memory=None, network_library=None):
        state = self.snapshot()
        if memory is not None:
            state['memory'] = memory
        if network_library is not None:
            state['network_library'] = network_library
        self.rate_dirty = False
        await self.event(state)

    async def event(self, event):
        for ws in list(self.clients.values()):
            try:
                await ws.send_json(event)
            except (ConnectionError, RuntimeError):
                pass


def create_app(data_dir=None, password=None, secure=None):
    data_dir = Path(data_dir or os.environ.get('DATA_DIR', '/data'))
    media = data_dir / 'media'
    media.mkdir(parents=True, exist_ok=True)
    password = password or os.environ['WATCH_PASSWORD']
    if len(password) < 12:
        raise ValueError('WATCH_PASSWORD must have at least 12 characters')
    key = hashlib.sha256(('watch-session:' + password).encode()).digest()
    secure = secure if secure is not None else os.environ.get('COOKIE_SECURE', 'true') == 'true'
    rooms = {'01': Room('01')}
    cover_members = {}
    site_settings = SiteSettings(data_dir, password)
    site_settings.announce()
    # The wizard, sign-in and forgotten password; every other /api/admin/* needs `admin_session`.
    admin_open = {'/api/admin/setup', '/api/admin/login', '/api/admin/forgot'}

    def room_code(value):
        if not isinstance(value, str):
            raise web.HTTPBadRequest(text='房间码为 2～8 位字母或数字', headers={'X-Cinema-Error': 'room_code_invalid'})
        code = value.strip().upper()
        if not re.fullmatch(r'[A-Z0-9]{2,8}', code):
            raise web.HTTPBadRequest(text='房间码为 2～8 位字母或数字', headers={'X-Cinema-Error': 'room_code_invalid'})
        return code

    def resolve_room(code):
        if code not in rooms:
            if len(rooms) >= 32:
                idle = [r for r in rooms.values() if not r.clients and r.code != '01']
                if not idle:
                    raise web.HTTPServiceUnavailable(text='房间数量已满')
                rooms.pop(min(idle, key=lambda r:r.last_used).code)
            rooms[code] = Room(code)
        return rooms[code]

    network = ExternalMedia(os.environ.get('WATCH_EXTRACTOR_URL','http://extractor:8081'),password)
    comments = DanmakuStore(data_dir)

    def external_record(file):
        """The external danmaku record key of a film or network source, None if unknown: an
        uploaded film's library name; a network source's normalised page address, which
        stays the same when the page is resolved again under a new `net:` ID."""
        if file.startswith('net:'):
            source = network.sources.get(file[4:])
            return page_key(source.page) if source else None
        return file if file in films.files() else None

    def member_danmaku(file, room):
        """`(key, room)` of the member danmaku of `file` shown in `room`: a film's name in
        that room; for a network source `page:<normalised page address>`, shared by every room
        and kept among the default room's (no film name holds the address's `/`)."""
        if file.startswith('net:'):
            return 'page:' + page_key(network.sources[file[4:]].page), '01'
        return file, room

    async def external_changed(key):
        """Tell the rooms showing `key` (a film, or any network source of the page `key`)
        that its external danmaku changed, naming the file each room shows."""
        for room in list(rooms.values()):
            if room.file and external_record(room.file) == key:
                await room.event({'type': 'external_danmaku', 'file': room.file})

    def subtitle_owner(file):
        """The owner of the subtitle list of a film or network source (see `cinema.subtitles`),
        None if unknown: a film's name, or `page:<normalised page address>`."""
        key = external_record(file)
        return 'page:' + key if key and file.startswith('net:') else key

    async def subtitles_changed(owner):
        """Tell the rooms showing `owner`'s film or page that its subtitle list changed."""
        for room in list(rooms.values()):
            if room.file and subtitle_owner(room.file) == owner:
                await room.event({'type': 'subtitles', 'file': room.file})

    external = ExternalDanmaku(os.environ.get('WATCH_DANMU_API_URL', ''), comments.path, external_changed)
    settings = SettingsResolver(site_settings, os.environ)

    def opensubtitles_credentials():
        return [settings.resolve('opensubtitles_' + name).value for name in ('api_key', 'username', 'password')]

    # Configured again whenever the administrator saves or resets its settings.
    subtitle_service = opensubtitles.OpenSubtitles(*opensubtitles_credentials(), os.environ.get('OPENSUBTITLES_API_URL'))
    download_lock = asyncio.Lock()  # one OpenSubtitles download at a time, so none is paid for twice
    history = WatchHistory(data_dir)
    shelf = NetworkLibrary(data_dir)
    last_comment = {}
    upload_lock = asyncio.Lock()
    subtitle_lock = asyncio.Lock()  # one writer of the subtitle lists' manifests at a time
    max_upload = int(os.environ.get('MAX_UPLOAD_BYTES', str(8 * 1024**3)))
    # Optional trusted same-host TLS listener. Never derive it from request headers.
    upload_port = int(os.environ.get('UPLOAD_HTTP1_PORT') or 0)
    if upload_port and not 1024 <= upload_port <= 65535:
        raise ValueError('UPLOAD_HTTP1_PORT must be an unprivileged TCP port')
    # Given the disk reserve again whenever the administrator saves or resets its settings.
    parallel_uploads = ParallelUploads(media, max_upload, settings.reserve())
    covers = SharedCovers(data_dir, settings.reserve())
    films = Library(data_dir)

    def available():
        return set(films.files()) | {'net:'+key for key in network.sources}

    def signed(expiry):
        value = str(expiry)
        return value + '.' + hmac.new(key, value.encode(), hashlib.sha256).hexdigest()

    def authenticated(request):
        token = request.cookies.get('watch_session', '')
        try:
            expiry = int(token.split('.')[0])
            return expiry > time.time() and hmac.compare_digest(token, signed(expiry))
        except (ValueError, IndexError):
            return False

    @web.middleware
    async def identify_errors(request, handler):
        # Keep status and legacy text for old clients; new UIs use the identifier.
        try:
            return await handler(request)
        except web.HTTPException as error:
            if error.status >= 400:
                error.headers.setdefault('X-Cinema-Error', 'http_' + str(error.status))
            raise

    @web.middleware
    async def guard(request, handler):
        origin = request.headers.get('Origin')
        if (request.method not in ('GET', 'HEAD') or request.path == '/ws') and origin:
            scheme = 'https' if secure else request.scheme
            if origin != scheme + '://' + request.host:
                raise web.HTTPForbidden(text='来源不匹配', headers={'X-Cinema-Error': 'origin_mismatch'})
        public_cover_read = request.path == '/api/covers' and request.method in ('GET', 'HEAD')
        if request.path.startswith('/api/admin/'):
            if (request.path not in admin_open and
                    not site_settings.valid_session(request.cookies.get('admin_session', ''))):
                raise web.HTTPUnauthorized(text='请先登录站点设置', headers={'X-Cinema-Error': 'admin_login_required'})
        elif (request.path.startswith('/api/') and request.path != '/api/login' and not public_cover_read or
                request.path.startswith('/media/') or request.path == '/ws'):
            if not authenticated(request):
                raise web.HTTPUnauthorized(text='请先登录', headers={'X-Cinema-Error': 'login_required'})
        return await handler(request)

    async def index(request):
        return web.FileResponse(WEB_DIR / 'index.html', headers={'Cache-Control': 'no-store'})

    async def guide(request):
        name = request.match_info['name']
        if name not in {'zh-CN.html', 'en.html'}:
            raise web.HTTPNotFound()
        return web.FileResponse(WEB_DIR / 'help' / name,
                                headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    async def player_asset(request):
        name = request.match_info['name']
        if name not in {'upload-meter.js', 'guide.css', 'locale.js', 'locale-zh-CN.js', 'locale-en.js', 'appearance.js', 'appearance.css', 'memory-reel.js', 'room-groups.css', 'site-nav.css', 'site-nav.js', 'comfort-motion-1.js', 'room-comfort.css', 'room-atlas-v2.css', 'room-atlas-v2.js', 'libpgs-0.9.0.js', 'libpgs-0.9.0.worker.js', 'danmaku-2.0.10.dom.js', 'artplayer-5.4.0.js', 'hls-1.7.4.js'}:
            raise web.HTTPNotFound()
        return web.FileResponse(WEB_DIR / 'assets' / name, headers={'Cache-Control': 'public, max-age=31536000, immutable'})

    async def scene_asset(request):
        name = request.match_info['name']
        names = {f'v1-{key}-{size}.webp' for key in ('sky', 'galaxy') for size in ('desktop', 'mobile')}
        if name not in names and name not in {'sources.json', 'LICENSE-CC-BY-4.0.txt'}:
            raise web.HTTPNotFound()
        return web.FileResponse(WEB_DIR / 'assets' / 'scenes' / name,
                                headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'public, max-age=3600'})

    async def room_art(request):
        name = request.match_info['name']
        if name != 'anime-opening-v1.mp4' and not re.fullmatch(r'(anime|minimal|cute|portrait|real|cartoon|future|tech)-(wide|compact|thumb|thumb-144)\.webp', name):
            raise web.HTTPNotFound()
        return web.FileResponse(WEB_DIR / 'assets' / 'room-art' / name,
                                headers={'X-Content-Type-Options':'nosniff','Cache-Control':'public, max-age=3600'})

    def require_cover_member(request):
        member = cover_members.get(request.headers.get('X-Room-Member', ''))
        if not member or member[0].closed or member[1] != request.cookies.get('watch_session'):
            raise web.HTTPForbidden(text='请先连接放映室，再修改全站封面')

    async def cover_catalog(request):
        return web.json_response(covers.catalog(), headers={'Cache-Control': 'no-store'})

    async def cover_asset(request):
        path = covers.asset(request.match_info['id'], request.match_info['size'])
        return web.FileResponse(path, headers={'Content-Type': 'image/webp',
                                               'X-Content-Type-Options': 'nosniff',
                                               'Cache-Control': 'no-store'})

    async def cover_select(request):
        require_cover_member(request)
        try:
            body = await request.clone(client_max_size=4096).json()
            ident = body.get('id')
        except (ValueError, AttributeError):
            raise web.HTTPBadRequest(text='封面信息无效')
        return web.json_response(await covers.select(ident))

    async def cover_delete(request):
        require_cover_member(request)
        return web.json_response(await covers.delete(request.match_info['id']))

    async def cover_upload(request):
        require_cover_member(request)
        if request.content_type != 'multipart/form-data':
            raise web.HTTPBadRequest(text='请选择图片文件')
        reader = await request.multipart()
        part = await reader.next()
        if part is None or part.name != 'cover' or not part.filename:
            raise web.HTTPBadRequest(text='请选择图片文件')
        return web.json_response(await covers.upload(part), status=201)

    async def login(request):
        if request.content_length and request.content_length > 4096:
            raise web.HTTPRequestEntityTooLarge(max_size=4096, actual_size=request.content_length)
        try:
            code = room_code((await request.clone(client_max_size=4096).json()).get('room'))
        except (ValueError, AttributeError):
            raise web.HTTPBadRequest(text='无效请求')
        response = web.json_response({'ok': True, 'room': code})
        response.set_cookie('watch_session', signed(int(time.time()) + 7 * 86400),
                            httponly=True, secure=secure, samesite='Strict', max_age=7 * 86400)
        return response

    async def logout(request):
        response = web.json_response({'ok': True})
        response.del_cookie('watch_session')
        return response

    async def admin_page(request):
        return web.FileResponse(WEB_DIR / 'admin.html', headers={'Cache-Control': 'no-store'})

    async def admin_body(request):
        if request.content_length and request.content_length > 4096:
            raise web.HTTPRequestEntityTooLarge(max_size=4096, actual_size=request.content_length)
        try:
            body = await request.clone(client_max_size=4096).json()
        except ValueError:
            raise web.HTTPBadRequest(text='无效请求')
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text='无效请求')
        return body

    def admin_signed_in():
        response = private_json({'ok': True})
        response.set_cookie('admin_session', site_settings.session(),
                            httponly=True, secure=secure, samesite='Strict', max_age=SESSION_SECONDS)
        return response

    async def admin_setup_state(request):
        return private_json({'claimed': site_settings.claimed})

    async def admin_setup(request):
        body = await admin_body(request)
        try:
            site_settings.claim(body.get('code'), body.get('password'))
        except Rejected as error:
            raise web.HTTPBadRequest(text=str(error), headers={'X-Cinema-Error': error.code})
        return admin_signed_in()

    async def admin_login(request):
        if not site_settings.verify((await admin_body(request)).get('password')):
            raise web.HTTPUnauthorized(text='密码错误', headers={'X-Cinema-Error': 'admin_password_invalid'})
        return admin_signed_in()

    async def admin_forgot(request):
        site_settings.new_setup_code()
        return private_json({'ok': True})

    async def admin_logout(request):
        response = private_json({'ok': True})
        response.del_cookie('admin_session')
        return response

    async def admin_session(request):
        return private_json({'ok': True})

    # Deployment status (issue 79): read-only, changed only with ./install.sh and .env on the server.
    # Never includes a secret: danmaku reports only whether its (token-bearing) address is set.
    converter_memory = os.environ.get('CONVERTER_MEMORY', '384m')
    converter_cpus = os.environ.get('CONVERTER_CPUS', '0.25')

    async def extractor_running():
        """Whether the `network` profile's extractor answers its health check. Compose always
        hands watch the extractor's address, so only a running extractor shows the profile is on."""
        try:
            async with ClientSession(timeout=ClientTimeout(total=2), trust_env=False) as session:
                async with session.get(network.extractor_url + '/healthz') as response:
                    return response.status == 200
        except (ClientError, asyncio.TimeoutError):
            return False

    async def admin_status(request):
        return private_json({'https': secure, 'network': await extractor_running(), 'danmaku': external.enabled,
                             'converter_memory': converter_memory,
                             'converter_cpus': converter_cpus})
    # #78: subtitle search, voice and disk reserve settings, saved at /admin over `.env` and in effect at once.
    async def admin_settings(request):
        return private_json(settings.shown())

    def settings_changed():
        subtitle_service.configure(*opensubtitles_credentials())
        parallel_uploads.reserve = covers.reserve = settings.reserve()
        return private_json(settings.shown())

    async def admin_settings_save(request):
        try:
            settings.save(await admin_body(request))
        except Rejected as error:
            raise web.HTTPBadRequest(text=str(error), headers={'X-Cinema-Error': error.code})
        return settings_changed()

    async def admin_settings_reset(request):
        name = request.match_info['name']
        if name not in ENVIRONMENT:
            raise web.HTTPNotFound(text='没有这项设置')
        settings.reset(name)
        return settings_changed()

    async def admin_opensubtitles_test(request):
        """Signs in with the form's credentials (blank ones: those in effect) and answers today's
        remaining downloads; downloads and saves nothing."""
        body = await admin_body(request)
        credentials = [body.get(name) or current for name, current in
                       zip(('api_key', 'username', 'password'), opensubtitles_credentials())]
        if not all(isinstance(value, str) and value for value in credentials):
            raise web.HTTPBadRequest(text='请填写 API key、用户名和密码',
                                     headers={'X-Cinema-Error': 'opensubtitles_incomplete'})
        try:
            return private_json({'remaining': await subtitle_service.trial(*credentials).quota()})
        except opensubtitles.Unavailable as error:
            raise opensubtitles_refused(error)

    async def library_changed(removed=None):
        for room in list(rooms.values()):
            room.invalidate_source(removed)
            room.library_version += 1
            await room.broadcast()

    async def library(request):
        entries = await films.entries()
        if external.enabled:
            names = [entry['name'] for entry in entries]
            external.track(names)
            statuses = external.statuses(names)
            for entry in entries:
                entry['external_status'] = statuses[entry['name']]
        return web.json_response({'files': entries, 'external_danmaku': external.enabled,
                                  'free_bytes': free_bytes(media), 'reserve_bytes': settings.reserve()},
                                 headers={'Cache-Control': 'no-store'})

    def private_json(body):
        return web.json_response(body, headers={'Cache-Control': 'private, no-store'})

    def external_unavailable():
        return web.HTTPBadGateway(text='外部弹幕暂不可用', headers={'X-Cinema-Error': 'external_danmaku_unavailable'})

    def external_key(request):
        """`(file, record key)` of an external danmaku request: an uploaded film of the
        library or a network source still registered (`net:<id>`)."""
        if not external.enabled:
            raise web.HTTPNotFound()
        name = request.match_info['name']
        key = external_record(name)
        if key is None:
            raise web.HTTPNotFound()
        return name, key

    def external_state(file, key):
        title = film_title(file, network)
        keyword = page_keyword(title) if file.startswith('net:') else search_keyword(title)
        return {'enabled': True, **external.matches(key), 'keyword': keyword}

    async def external_danmaku(request):
        if not external.enabled:
            return private_json({'enabled': False})
        try:
            result = await external.comments(external_key(request)[1])
        except Unavailable:
            raise external_unavailable()
        return private_json({'enabled': True, **result})

    async def external_matches(request):
        if not external.enabled:
            return private_json({'enabled': False})
        return private_json(external_state(*external_key(request)))

    async def external_choose(request):
        file, key = external_key(request)
        try:
            body = await request.clone(client_max_size=4096).json()
            url, anime, episode = body['url'], body['anime'], body['episode']
        except (ValueError, TypeError, KeyError):
            raise web.HTTPBadRequest(text='匹配信息无效')
        if not all(isinstance(value, str) and len(value) <= 300 for value in (anime, episode)):
            raise web.HTTPBadRequest(text='匹配信息无效')
        if not isinstance(url, str) or len(url) > 2048 or platform(url) is None:
            raise web.HTTPBadRequest(text='只能选择视频平台的链接', headers={'X-Cinema-Error': 'external_danmaku_link_invalid'})
        await external.choose(key, url, anime, episode)
        return private_json(external_state(file, key))

    async def external_clear(request):
        file, key = external_key(request)
        await external.clear(key, request.match_info['source'])
        return private_json(external_state(file, key))

    async def external_search(request):
        if not external.enabled:
            return private_json({'enabled': False})
        keyword = request.query.get('keyword', '').strip()
        if not 1 <= len(keyword) <= 100:
            raise web.HTTPBadRequest(text='关键词为 1～100 字')
        try:
            return private_json({'enabled': True, 'animes': await external.search(keyword)})
        except Unavailable:
            raise external_unavailable()

    async def external_episodes(request):
        if not external.enabled:
            raise web.HTTPNotFound()
        try:
            return private_json({'enabled': True, 'episodes': await external.episodes(int(request.match_info['anime']))})
        except Expired:
            raise web.HTTPNotFound(text='搜索结果已过期，请重新搜索', headers={'X-Cinema-Error': 'external_danmaku_search_expired'})
        except Unavailable:
            raise external_unavailable()

    async def stream(request):
        name = request.match_info['name']
        p = films.files().get(name)
        if p is None:
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={'Cache-Control': 'private, no-store',
                                            'X-Content-Type-Options': 'nosniff'})

    def requested_owner(request):
        owner = subtitle_owner(request.match_info['name'])
        if owner is None:
            raise web.HTTPNotFound(text='影片不存在')
        return owner

    async def subtitle_list(request):
        return web.json_response(list_subtitles(data_dir, requested_owner(request)), headers={'Cache-Control': 'no-store'})

    def subtitle_refused(error, text):
        return {'text': text, 'headers': {'X-Cinema-Error': error}}

    async def subtitle_upload(request):
        """A member's SRT / ASS / SSA / VTT file (multipart `file`, optional `lang`) joins the
        list as UTF-8 WebVTT; refused with a reason, and nothing kept, when it cannot be read."""
        owner = requested_owner(request)
        kind = subtitle_refused('subtitle_type', '仅支持 SRT / ASS / SSA / VTT 字幕文件')
        if request.content_type != 'multipart/form-data':
            raise web.HTTPBadRequest(**kind)
        reader = await request.multipart()
        raw, filename, lang = None, None, ''
        while (part := await reader.next()) is not None:
            if part.name == 'file' and part.filename:
                filename = part.filename
                if (Path(filename).name != filename or len(filename) > 180 or
                        Path(filename).suffix.lower() not in subtitles.UPLOAD_EXTENSIONS):
                    raise web.HTTPBadRequest(**kind)
                raw = bytearray()
                while chunk := await part.read_chunk():
                    raw.extend(chunk)
                    if len(raw) > subtitles.MAX_UPLOAD:
                        raise web.HTTPRequestEntityTooLarge(
                            subtitles.MAX_UPLOAD, len(raw), **subtitle_refused('subtitle_too_large', '字幕文件不能超过 2 MB'))
            elif part.name == 'lang':
                lang = await part.text()
        if raw is None:
            raise web.HTTPBadRequest(**kind)
        if lang and not re.fullmatch(r'[a-z]{2,3}', lang):
            raise web.HTTPBadRequest(text='无效字幕语言')
        try:
            vtt = await asyncio.to_thread(subtitles.to_vtt, bytes(raw), filename)
        except subtitles.Invalid as error:
            raise web.HTTPUnprocessableEntity(**subtitle_refused(error.code, str(error)))
        async with subtitle_lock:
            requested_owner(request)  # a film deleted while its subtitle was converted
            subtitles.add_track(data_dir, owner, vtt, lang or subtitles.guess_language(filename), 'upload', filename)
        await subtitles_changed(owner)
        return web.json_response(list_subtitles(data_dir, owner), status=201, headers={'Cache-Control': 'no-store'})

    async def subtitle_delete(request):
        """Removes an external subtitle; embedded ones stay. The page shows a local film's
        delete buttons only while "manage" is on, as for films."""
        owner = requested_owner(request)
        try:
            async with subtitle_lock:
                subtitles.remove_track(data_dir, owner, request.match_info['track'])
        except KeyError:
            raise web.HTTPNotFound(text='字幕不存在或已经删除')
        except PermissionError:
            raise web.HTTPForbidden(**subtitle_refused('subtitle_embedded', '内嵌字幕不能删除'))
        await subtitles_changed(owner)
        return web.json_response(list_subtitles(data_dir, owner), headers={'Cache-Control': 'no-store'})

    def opensubtitles_owner(request):
        if not subtitle_service.enabled:
            raise web.HTTPNotFound(text='未配置 OpenSubtitles', headers={'X-Cinema-Error': 'opensubtitles_disabled'})
        return request.match_info['name'], requested_owner(request)

    def opensubtitles_keyword(file):
        """The search prefill: a film's name as external danmaku matches it, a page's tidied title."""
        title = film_title(file, network)
        return page_keyword(title) if file.startswith('net:') else match_name(file)[0]

    def opensubtitles_refused(error):
        """Nothing was kept; the page shows the reason (the service's own words, untranslated)."""
        if isinstance(error, opensubtitles.QuotaExhausted):
            return web.HTTPTooManyRequests(**subtitle_refused('opensubtitles_quota', '今日额度已用完，可以改用上传字幕'))
        code = 'opensubtitles_auth' if isinstance(error, opensubtitles.AuthFailed) else 'opensubtitles_unavailable'
        return web.HTTPBadGateway(**subtitle_refused(code, str(error)[:300]))

    async def opensubtitles_state(request):
        if not subtitle_service.enabled:
            return private_json({'enabled': False})
        file, _ = opensubtitles_owner(request)
        return private_json({'enabled': True, 'keyword': opensubtitles_keyword(file),
                             'languages': opensubtitles.DEFAULT_LANGUAGES})

    async def opensubtitles_quota(request):
        opensubtitles_owner(request)
        try:
            return private_json({'remaining': await subtitle_service.quota()})
        except opensubtitles.Unavailable as error:
            raise opensubtitles_refused(error)

    async def opensubtitles_search(request):
        """Results for the keyword in the languages; a local film searched by its prefilled name is
        first looked up by its file hash, and by name only when the hash finds nothing."""
        file, owner = opensubtitles_owner(request)
        keyword = request.query.get('keyword', '').strip()
        if not 1 <= len(keyword) <= 100:
            raise web.HTTPBadRequest(text='关键词为 1～100 字')
        try:
            languages = opensubtitles.languages(request.query.get('languages', opensubtitles.DEFAULT_LANGUAGES))
        except ValueError:
            raise web.HTTPBadRequest(text='无效字幕语言')
        path = None if file.startswith('net:') else films.files().get(file)
        found, by = [], 'query'
        try:
            if path and keyword == opensubtitles_keyword(file):
                film_hash = await asyncio.to_thread(opensubtitles.moviehash, path)
                if film_hash:
                    found, by = await subtitle_service.search(languages, moviehash=film_hash), 'hash'
            if not found:
                found, by = await subtitle_service.search(languages, query=keyword), 'query'
        except opensubtitles.Unavailable as error:
            raise opensubtitles_refused(error)
        kept = subtitles.downloaded(data_dir, owner)
        return private_json({'by': by, 'results': [{**row, 'lang': opensubtitles.track_language(row['language']),
                                                    'downloaded': row['file_id'] in kept} for row in found]})

    async def opensubtitles_download(request):
        """A chosen result joins the list as `<language> · OpenSubtitles · <release>`. A result the
        list already holds is not downloaded again; a failure keeps nothing."""
        _, owner = opensubtitles_owner(request)
        try:
            body = await request.clone(client_max_size=4096).json()
            file_id, lang, release = body['file_id'], opensubtitles.track_language(body['language']), body['release']
        except (ValueError, TypeError, KeyError, AttributeError):
            raise web.HTTPBadRequest(text='字幕信息无效')
        if (isinstance(file_id, bool) or not isinstance(file_id, int) or not 0 < file_id < 2**53 or
                not re.fullmatch(r'[a-z]{2,3}', lang) or not isinstance(release, str) or not 1 <= len(release) <= 200):
            raise web.HTTPBadRequest(text='字幕信息无效')
        async with download_lock:
            if file_id in subtitles.downloaded(data_dir, owner):
                return private_json({**list_subtitles(data_dir, owner), 'reused': True})
            try:
                raw, remaining = await subtitle_service.download(file_id)
            except opensubtitles.Unavailable as error:
                raise opensubtitles_refused(error)
            try:
                vtt = await asyncio.to_thread(subtitles.to_vtt, raw, 'opensubtitles.srt')
            except subtitles.Invalid as error:
                raise web.HTTPUnprocessableEntity(**subtitle_refused(error.code, str(error)))
            async with subtitle_lock:
                requested_owner(request)  # a film deleted while its subtitle was downloaded
                subtitles.add_track(data_dir, owner, vtt, lang, 'opensubtitles', release, file_id=file_id)
        await subtitles_changed(owner)
        return web.json_response({**list_subtitles(data_dir, owner), 'reused': False, 'remaining': remaining},
                                 status=201, headers={'Cache-Control': 'private, no-store'})

    async def subtitle_track(request):
        path = subtitle_path(data_dir, requested_owner(request), request.match_info['track'])
        if path is None or path.suffix != '.' + request.match_info['extension']:
            raise web.HTTPNotFound()
        content_type = 'application/octet-stream' if path.suffix == '.sup' else 'text/vtt; charset=utf-8'
        return web.FileResponse(path, headers={'Content-Type': content_type,
                                               'Cache-Control': 'private, no-store',
                                               'X-Content-Type-Options': 'nosniff'})

    async def danmaku_history(request):
        name = request.match_info['name']
        if name not in available():
            raise web.HTTPNotFound()
        return web.json_response({'comments': comments.list(*member_danmaku(name, room_code(request.query.get('room','01'))))}, headers={'Cache-Control': 'private, no-store'})

    async def delete_video(request):
        name = request.match_info['name']
        path = films.files().get(name)
        if path is None:
            raise web.HTTPNotFound(text='影片不存在或已经删除')
        try:
            path.unlink()
        except FileNotFoundError:
            raise web.HTTPNotFound(text='影片不存在或已经删除')
        remove_subtitles(data_dir, name)
        comments.remove(name)
        external.forget(name)
        await library_changed(removed=name)
        return web.json_response({'ok': True, 'deleted': name})

    def validate_upload_name(original):
        """Reject unsupported names, and MKV/AVI while the conversion queue is full."""
        if not isinstance(original, str):
            raise web.HTTPBadRequest(text='请选择视频文件')
        if (Path(original).name != original or '\\' in original or
                Path(original).suffix.lower() not in EXTENSIONS | CONVERSION_EXTENSIONS or len(original) > 180):
            raise web.HTTPBadRequest(text='仅支持 MP4 / M4V / WebM / MKV / AVI 文件')
        if Path(original).suffix.lower() in CONVERSION_EXTENSIONS:
            check_conversion_capacity()

    def check_conversion_capacity():
        if sum(j['status'] in PENDING for j in list_jobs(data_dir)) >= 3:
            raise web.HTTPConflict(text='已有 3 个待处理任务，请等待处理完成')

    async def publish_upload(temporary, original, total):
        try:
            metadata = await asyncio.to_thread(playback_policy.read, temporary)
            plan = playback_policy.classify(metadata, playback_policy.Upload(original))
        except playback_policy.Rejected as error:
            # The caller's upload session removes the temporary file; no job is created.
            raise web.HTTPUnprocessableEntity(text=str(error), headers={'X-Cinema-Error': error.code}) from error
        name = secrets.token_hex(4) + '-' + original
        if plan.mode != 'keep':
            check_conversion_capacity()
            if not has_room(media, total * 1.25, settings.reserve()):
                raise web.HTTPInsufficientStorage(text='空间不足：视频处理需同时容纳原文件和输出文件，并保留磁盘余量')
            return web.json_response(enqueue(data_dir, temporary, original), status=202)
        if any(s.get('codec_type') == 'subtitle' for s in metadata.get('streams', [])):
            try:
                await asyncio.to_thread(extract_subtitles, data_dir, temporary, name, metadata)
            except (ValueError, OSError, subprocess.TimeoutExpired):
                # Embedded subtitles are extra; the video still joins the library without them.
                logging.exception('Could not extract embedded subtitles')
        temporary.chmod(0o644)
        temporary.replace(media / name)
        await library_changed()
        return web.json_response({'name': name, 'bytes': total}, status=201)

    async def upload_start(request):
        if upload_lock.locked():
            raise web.HTTPConflict(text='已有上传任务，请稍后再试')
        try:
            raw = bytearray()
            async with asyncio.timeout(15):
                async for block in request.content.iter_chunked(1024):
                    if len(raw) + len(block) > 4096:
                        raise web.HTTPRequestEntityTooLarge(max_size=4096, actual_size=len(raw)+len(block))
                    raw.extend(block)
            body = json.loads(raw)
            if not isinstance(body, dict): raise ValueError()
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text='上传信息无效')
        except TimeoutError:
            raise web.HTTPRequestTimeout(text='上传信息读取超时')
        original = body.get('filename')
        validate_upload_name(original)
        async with upload_lock:
            meta = parallel_uploads.start(original, body.get('size'))
            if upload_port:
                meta['upload_port'] = upload_port
            return web.json_response(meta, status=201)

    async def upload_chunk(request):
        try: index = int(request.match_info['index'])
        except ValueError: raise web.HTTPBadRequest(text='分片编号无效')
        return web.json_response(await parallel_uploads.write(request.match_info['id'], index, request,
                                                             request.headers.get('X-Chunk-SHA256')))

    async def upload_complete(request):
        async with upload_lock:
            session = parallel_uploads.ready(request.match_info['id'])
            try:
                return await publish_upload(session.path, session.name, session.size)
            finally:
                parallel_uploads.cancel(session.ident)

    async def upload_cancel(request):
        async with upload_lock:
            parallel_uploads.cancel(request.match_info['id'])
        return web.json_response({'ok': True})

    def conversion_jobs():
        """The latest conversion jobs as members see them."""
        jobs = list_jobs(data_dir)[:30]
        for job in jobs:
            if job.get('error'):
                job['error_code'] = 'conversion_failed'
        return jobs

    async def conversions(request):
        return web.json_response({'jobs': conversion_jobs()}, headers={'Cache-Control': 'no-store'})

    async def conversion_watch(app):
        """Push the jobs to every member when the converter (another process) changes one. Job
        records are replaced atomically, so the folder's mtime moves on every write; the
        records are read only then, and pushed only when what members see differs."""
        folder = data_dir / 'conversions'

        def stamp():
            return folder.stat().st_mtime_ns if folder.exists() else None

        async def run():
            seen, shown = stamp(), conversion_jobs()
            while True:
                await asyncio.sleep(1)
                current = stamp()
                if current == seen:
                    continue
                seen, jobs = current, conversion_jobs()
                if jobs != shown:
                    shown = jobs
                    for room in list(rooms.values()):
                        await room.event({'type': 'conversions', 'jobs': jobs})
        task = asyncio.create_task(run())
        yield
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def cancel_conversion(request):
        job = next((j for j in list_jobs(data_dir) if j['id'] == request.match_info['id']), None)
        if job is None:
            raise web.HTTPNotFound(text='任务不存在')
        if job['status'] not in ('queued', 'running', 'failed'):
            raise web.HTTPConflict(text='已完成或已清理的任务不能取消')
        (data_dir / 'conversions' / (job['id'] + '.cancel')).write_text('cancel')
        return web.json_response({'ok': True}, status=202)

    async def voice_config(request):
        secret = settings.resolve('turn_secret').value
        urls = [u.strip() for u in settings.resolve('turn_urls').value.split(',') if u.strip()]
        if not secret or not urls:
            return web.json_response({'enabled':False,'iceServers':[]},headers={'Cache-Control':'private, no-store'})
        username = str(int(time.time())+43200)+':'+secrets.token_hex(6)
        credential = base64.b64encode(hmac.new(secret.encode(),username.encode(),hashlib.sha1).digest()).decode()
        return web.json_response({'enabled':True,'iceServers':[{'urls':urls,'username':username,'credential':credential}]},headers={'Cache-Control':'private, no-store'})

    async def websocket(request):
        room = resolve_room(room_code(request.query.get('room','01')))
        if len(room.clients) >= 8:
            raise web.HTTPServiceUnavailable(text='房间已满')
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=16384)
        await ws.prepare(request)
        peer = secrets.token_hex(8)
        room.clients[peer] = ws
        room.last_used = time.monotonic()
        name = ' '.join(request.query.get('name','朋友').split())[:20] or '朋友'
        room.members[peer] = dict(name=name,voice=False,muted=False)
        last_chat = -1000.0
        signal_times = []
        room.take_host(peer, name)
        member_token = secrets.token_urlsafe(32)
        cover_members[member_token] = (ws, request.cookies.get('watch_session'))
        try:
            try:
                memories = history.list(room.code)
            except sqlite3.Error:
                logging.exception('Could not read screening history')
                memories = []
            await ws.send_json({'memories':memories,'type':'hello','id':peer,'room':room.code,'chat':room.chat,'member_token':member_token,
                                'network_library':shown(shelf.get(room.code)),'conversions':conversion_jobs()})
            await room.broadcast()
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                    if not isinstance(data, dict):
                        continue
                    if data.get('type') == 'control':
                        previous = room.file
                        if room.update(peer, data, available()):
                            entry = None
                            if not room.paused and room.file != room.remembered_file:
                                try:
                                    entry = history.record(room.code, film_title(room.file, network))
                                    room.remembered_file = room.file
                                except sqlite3.Error:
                                    logging.exception('Could not save screening history')
                            shelved = None
                            if room.file != previous and room.file.startswith('net:'):
                                try:
                                    shelved = shelf.save(room.code, network.sources[room.file[4:]], film_title(room.file, network))
                                except sqlite3.Error:
                                    logging.exception('Could not save the network library')
                            await room.broadcast(entry, shelved)
                            if room.file.startswith('net:'):
                                source = network.sources[room.file[4:]]
                                external.track_page(page_key(source.page), film_title(room.file, network))
                    elif data.get('type') == 'danmaku':
                        name = data.get('file')
                        now = time.monotonic()
                        try:
                            if name != room.file or name not in available():
                                raise ValueError('请先选择正在观看的影片')
                            if now - last_comment.get(peer, -1000) < 1.0:
                                raise ValueError('弹幕发送太快，每秒最多一条')
                            key, store_room = member_danmaku(name, room.code)
                            comment = comments.add(key, data.get('text'), room.snapshot()['position'], store_room,
                                                   room.members[peer]['name'])
                            last_comment[peer] = now
                            # A page's comments reach every room showing it, under the room's own `net:` ID.
                            showing = [r for r in list(rooms.values()) if r.file and r.file.startswith('net:')
                                       and r.file[4:] in network.sources and member_danmaku(r.file, r.code)[0] == key
                                       ] if name.startswith('net:') else [room]
                            for viewing in showing:
                                await viewing.event(dict(type='danmaku', file=viewing.file, comment=comment, sender=peer))
                        except ValueError as error:
                            await ws.send_json({'type': 'error', 'code': 'danmaku_invalid', 'error': str(error)})
                    elif data.get('type') == 'chat':
                        text = data.get('text')
                        now = time.monotonic()
                        if not isinstance(text,str) or not 1<=len(text.strip())<=300 or now-last_chat<.5:
                            await ws.send_json({'type':'error','code':'chat_invalid','error':'消息为1～300字，请勿连续刷屏'})
                            continue
                        last_chat = now
                        row = dict(id=secrets.token_hex(8),sender=peer,name=room.members[peer]['name'],text=text.strip(),time=time.time())
                        room.chat.append(row)
                        del room.chat[:-100]
                        await room.event(dict(type='chat',message=row))
                    elif data.get('type') in ('voice_join','voice_leave','voice_state'):
                        member = room.members[peer]
                        if data['type']=='voice_join':
                            member['voice'],member['muted'] = True,False
                        elif data['type']=='voice_leave':
                            member['voice'],member['muted'] = False,False
                        elif member['voice'] and isinstance(data.get('muted'),bool):
                            member['muted'] = data['muted']
                        await room.broadcast()
                    elif data.get('type') == 'signal':
                        target = data.get('to')
                        now = time.monotonic()
                        signal_times = [t for t in signal_times if now-t<10]
                        if (not isinstance(target,str) or target==peer or target not in room.clients or
                            not room.members[peer]['voice'] or not room.members[target]['voice'] or
                            len(signal_times)>=100):
                            continue
                        signal = clean_signal(data.get('signal'))
                        if signal is None:
                            continue
                        signal_times.append(now)
                        await room.clients[target].send_json(dict(type='signal',sender=peer,signal=signal))
                    elif data.get('type') == 'rate':
                        if room.set_rate(peer,data.get('rate'),data.get('file')):
                            await room.broadcast()
                    elif data.get('type') == 'boost':
                        if room.set_boost(peer, data.get('active'), data.get('file')):
                            await room.broadcast()
                    elif data.get('type') == 'claim':
                        room.reset_boost()
                        room.host, room.host_away = peer, None
                        await room.broadcast()
                    elif data.get('type') == 'ping':
                        await ws.send_json(room.snapshot())
                except (ValueError, TypeError):
                    continue
        finally:
            cover_members.pop(member_token, None)
            room.clients.pop(peer, None)
            room.members.pop(peer,None)
            room.last_used = time.monotonic()
            last_comment.pop(peer, None)
            if room.host == peer:
                room.drop_host(name)
            if not room.clients:
                room.remembered_file = None
                room.position = room.snapshot()['position']
                room.updated = time.monotonic()
                room.paused = True
            await room.broadcast()
        return ws

    async def resolving(request, work):
        """Await `work`, a resolution, while its client stays; errors as HTTP 400/502."""
        job = None
        try:
            job = asyncio.create_task(work)
            while not job.done():
                await asyncio.wait({job}, timeout=.25)
                if request.transport is None or request.transport.is_closing():
                    raise ConnectionResetError('解析客户端已断开')
            return await job
        except (ValueError, TypeError, AttributeError) as e:
            raise web.HTTPBadRequest(text=str(e), headers={'X-Cinema-Error': 'network_invalid'})
        except (RuntimeError, asyncio.TimeoutError, ConnectionError, ClientError) as e:
            raise web.HTTPBadGateway(text=str(e)[:1600], headers={'X-Cinema-Error': 'network_resolve_failed'})
        finally:
            if job and not job.done():
                job.cancel()
                with suppress(asyncio.CancelledError):
                    await job

    site_jobs = {}  # page owner -> the task adding its site subtitles

    async def resolve_network(url, mode):
        """`network.resolve`, then add the page's own subtitles to its list in the background."""
        choices = await network.resolve(url, mode)
        source = next((network.sources[c['file'][4:]] for c in choices if c['file'][4:] in network.sources), None)
        tracks = source.info.get('subtitles') if source else None
        owner = source and 'page:' + page_key(source.page)
        if tracks and owner not in site_jobs:
            async def add():
                try:
                    if await site_subtitles.store(data_dir, owner, tracks, network.subtitle_file, subtitle_lock):
                        await subtitles_changed(owner)
                except Exception:  # site subtitles are extra; the source plays without them
                    logging.exception('Could not add the site subtitles of %s', owner)
            site_jobs[owner] = asyncio.create_task(add())
            site_jobs[owner].add_done_callback(lambda _: site_jobs.pop(owner, None))
        return choices

    async def network_resolve(request):
        async def work():
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get('url'), str) or len(body['url']) > 4096:
                raise ValueError('无效网址')
            return await resolve_network(body['url'], body.get('mode', 'relay'))
        return web.json_response({'choices': await resolving(request, work()), 'resources': network.stats()})

    async def network_library_play(request):
        """Resolve the room's network library entry again; returns the candidate chosen last
        time for the host to select. A failure keeps the entry."""
        entry = shelf.get(room_code(request.match_info['room']))
        if entry is None:
            raise web.HTTPNotFound(text='这个房间还没有网络片源', headers={'X-Cinema-Error': 'network_library_empty'})

        async def work():
            choices = await resolve_network(entry['page'], entry['mode'])
            sources = [network.sources[choice['file'][4:]] for choice in choices]
            chosen = pick(sources, entry)
            for source in sources:
                if source is not chosen:
                    await network.release(source.id)
            return network.describe(chosen.id)
        return web.json_response({'choice': await resolving(request, work()), 'resources': network.stats()})

    async def network_describe(request):
        return web.json_response(network.describe(request.match_info['source_id']))

    async def network_complete(request):
        source = network.sources.get(request.match_info['source_id'])
        if source:
            source.completed = True
        return web.json_response({'ok': True})

    async def network_stats(request):
        return web.json_response(network.stats())

    app = web.Application(middlewares=[identify_errors, guard], client_max_size=max_upload + 1024**2)
    async def boost_watchdog(app):
        async def run():
            while True:
                await asyncio.sleep(0.2)
                for room in list(rooms.values()):
                    handed = room.expire_host_away()
                    if room.expire_boost() or handed or room.rate_dirty:
                        await room.broadcast()
                active = set()
                for room in list(rooms.values()):
                    if not room.file or not room.file.startswith('net:'):
                        continue
                    source = network.sources.get(room.file[4:])
                    if source:
                        duration = source.info.get('duration')
                        ended = source.completed or (room.paused and isinstance(duration,(int,float)) and duration>0 and room.snapshot()['position']>=duration-.5)
                        # An emptied room keeps its source for a reconnect.
                        present = room.clients or time.monotonic() - room.last_used < RECONNECT_GRACE
                        if present and not ended:
                            active.add(room.file)
                await network.sweep(active)
                for room in list(rooms.values()):
                    source = room.file
                    if (source and source.startswith('net:') and source[4:] not in network.sources
                            and room.invalidate_source(source)):
                        await room.broadcast()
        task = asyncio.create_task(run())
        yield
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def network_lifecycle(app):
        await network.start()
        try:
            yield
        finally:
            for job in list(site_jobs.values()):
                job.cancel()
            await asyncio.gather(*site_jobs.values(), return_exceptions=True)
            await network.close()

    app.cleanup_ctx.append(parallel_uploads.lifecycle)
    app.cleanup_ctx.append(films.lifecycle)
    app.cleanup_ctx.append(network_lifecycle)
    app.cleanup_ctx.append(external.lifecycle)
    app.cleanup_ctx.append(subtitle_service.lifecycle)
    app.cleanup_ctx.append(boost_watchdog)
    app.cleanup_ctx.append(conversion_watch)
    app.router.add_get('/', index)
    app.router.add_get('/help/{name}', guide)
    async def health(request):
        return web.json_response({'ok': True})

    app.router.add_get('/healthz', health)
    app.router.add_get('/scenes/{name}', scene_asset)
    app.router.add_get('/room-art/{name}', room_art)
    app.router.add_get('/api/covers', cover_catalog)
    app.router.add_post('/api/covers', cover_upload)
    app.router.add_put('/api/covers/current', cover_select)
    app.router.add_delete('/api/covers/{id}', cover_delete)
    app.router.add_get('/covers/{id}/{size}.webp', cover_asset)
    app.router.add_post('/api/network/resolve', network_resolve)
    app.router.add_get('/api/network/stats', network_stats)
    app.router.add_post('/api/network/library/{room}', network_library_play)
    app.router.add_get('/api/network/{source_id}/source', network_describe)
    app.router.add_post('/api/network/{source_id}/complete', network_complete)
    app.router.add_get('/api/network/{source_id}/play', network.play)
    app.router.add_post('/internal/relay/{source_id}/open', network.gateway_open)
    app.router.add_post('/internal/relay/{source_id}/lease', network.gateway_lease)
    app.router.add_get('/assets/{name}', player_asset)
    app.router.add_post('/api/login', login)
    app.router.add_post('/api/logout', logout)
    app.router.add_get('/admin', admin_page)
    app.router.add_get('/api/admin/setup', admin_setup_state)
    app.router.add_post('/api/admin/setup', admin_setup)
    app.router.add_post('/api/admin/login', admin_login)
    app.router.add_post('/api/admin/forgot', admin_forgot)
    app.router.add_post('/api/admin/logout', admin_logout)
    app.router.add_get('/api/admin/session', admin_session)
    app.router.add_get('/api/admin/status', admin_status)
    app.router.add_get('/api/admin/settings', admin_settings)
    app.router.add_post('/api/admin/settings', admin_settings_save)
    app.router.add_delete('/api/admin/settings/{name}', admin_settings_reset)
    app.router.add_post('/api/admin/settings/opensubtitles/test', admin_opensubtitles_test)
    app.router.add_get('/api/library', library)
    app.router.add_get('/api/subtitles/{name}', subtitle_list)
    app.router.add_get('/api/subtitles/{name}/{track}.{extension}', subtitle_track)
    app.router.add_post('/api/subtitles/{name}', subtitle_upload)
    app.router.add_delete('/api/subtitles/{name}/{track}', subtitle_delete)
    app.router.add_get('/api/subtitles/{name}/opensubtitles', opensubtitles_state)
    app.router.add_get('/api/subtitles/{name}/opensubtitles/quota', opensubtitles_quota)
    app.router.add_get('/api/subtitles/{name}/opensubtitles/search', opensubtitles_search)
    app.router.add_post('/api/subtitles/{name}/opensubtitles', opensubtitles_download)
    app.router.add_get('/api/danmaku/{name}', danmaku_history)
    app.router.add_get('/api/external-danmaku/{name}', external_danmaku)
    app.router.add_get('/api/external-danmaku/{name}/matches', external_matches)
    app.router.add_post('/api/external-danmaku/{name}/matches', external_choose)
    app.router.add_delete('/api/external-danmaku/{name}/matches/{source}', external_clear)
    app.router.add_get('/api/external-danmaku-search', external_search)
    app.router.add_get(r'/api/external-danmaku-search/{anime:\d{1,12}}', external_episodes)
    app.router.add_delete('/api/library/{name}', delete_video)
    app.router.add_post('/api/uploads', upload_start)
    app.router.add_put('/api/uploads/{id}/{index}', upload_chunk)
    app.router.add_post('/api/uploads/{id}/complete', upload_complete)
    app.router.add_delete('/api/uploads/{id}', upload_cancel)
    app.router.add_get('/api/conversions', conversions)
    app.router.add_post('/api/conversions/{id}/cancel', cancel_conversion)
    app.router.add_get('/media/{name}', stream)
    app.router.add_get('/ws', websocket)
    app.router.add_get('/api/voice-config',voice_config)
    return app


if __name__ == '__main__':
    # INFO reaches `docker compose logs watch`, where the owner finds the setup code.
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    web.run_app(create_app(), host='0.0.0.0', port=8080, access_log=None)
