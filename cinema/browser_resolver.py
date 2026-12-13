"""Ephemeral, budgeted public-page media discovery. No site-specific adapters."""
import asyncio,base64,json,sys,tempfile
from urllib.parse import urljoin,urlsplit
from pathlib import Path
import aiohttp
from yarl import URL
from .external_media import public_url,PublicResolver
MAX_REQUESTS=120
MAX_TOTAL=16*1024**2
MAX_RESPONSE=2*1024**2
MAX_POST=16384
MEDIA_WAIT=28
# Request headers never forwarded: credentials, the target host and transport-level headers.
# Anything else a page sets is forwarded, so sites that sign API calls (web-sign, x-client) work.
WITHHELD=frozenset(('cookie','authorization','proxy-authorization','host','connection','content-length','accept-encoding',
                    'transfer-encoding','te','upgrade','keep-alive','expect','proxy-connection','forwarded','x-forwarded-for','x-real-ip'))
MAX_HEADERS=32
# Every page request is paused over CDP and answered by the resolver; the dead proxy and the
# resolver rules make anything Chromium sends on its own fail instead of reaching the network.
BROWSER_ARGS=('--proxy-server=http://127.0.0.1:9','--proxy-bypass-list=<-loopback>','--host-resolver-rules=MAP * ~NOTFOUND',
              '--disable-quic','--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
              '--disable-gpu','--disable-software-rasterizer','--renderer-process-limit=2',
              '--disable-dev-shm-usage','--autoplay-policy=no-user-gesture-required','--js-flags=--max-old-space-size=64',
              '--no-first-run','--disable-background-networking','--disable-component-update','--disable-default-apps',
              '--disable-extensions','--disable-breakpad','--disable-sync','--metrics-recording-only','--password-store=basic',
              '--use-mock-keychain','--mute-audio','--hide-scrollbars','--window-size=1280,720','--remote-debugging-port=0')
INIT_SCRIPT="""(()=>{for(const n of ['RTCPeerConnection','webkitRTCPeerConnection','WebTransport'])try{Object.defineProperty(window,n,{value:undefined})}catch{};document.addEventListener('DOMContentLoaded',()=>{document.querySelectorAll('video').forEach(v=>{v.muted=true})})})()"""

class CDPError(ConnectionError):
    """A refused CDP command or a closed browser connection."""

class CDP:
    """Minimal Chrome DevTools Protocol client over one flat-session WebSocket."""
    def __init__(self,ws,on_event):
        self.ws=ws;self.on_event=on_event;self.calls={};self.last=0
        self.reader=asyncio.create_task(self.read())

    async def read(self):
        try:
            async for message in self.ws:
                data=json.loads(message.data)
                if 'id' not in data:self.on_event(data['method'],data.get('params',{}),data.get('sessionId'));continue
                future=self.calls.pop(data['id'])
                if future.done():continue
                if 'error' in data:future.set_exception(CDPError(data['error'].get('message','CDP error')))
                else:future.set_result(data.get('result',{}))
        finally:
            for future in self.calls.values():
                if not future.done():future.set_exception(CDPError('浏览器连接已关闭'))

    async def send(self,method,params=None,session=None):
        if self.reader.done():raise CDPError('浏览器连接已关闭')
        self.last+=1;message={'id':self.last,'method':method,'params':params or {}}
        if session:message['sessionId']=session
        future=asyncio.get_running_loop().create_future();self.calls[self.last]=future
        await self.ws.send_str(json.dumps(message))
        return await future

class Paused:
    """A Fetch.requestPaused event with the route surface BrowserResolver.route uses."""
    def __init__(self,cdp,session,event):
        request=event['request'];entries=request.get('postDataEntries')
        self.cdp=cdp;self.session=session;self.id=event['requestId'];self.request=self
        self.url=request['url']+request.get('urlFragment','')
        self.method=request['method'];self.resource_type=event['resourceType'].lower()
        self.post_data_buffer=b''.join(base64.b64decode(e.get('bytes','')) for e in entries) if entries else None
        self.headers={k.lower():v for k,v in request['headers'].items()}

    async def all_headers(self):return self.headers

    async def abort(self):
        await self.cdp.send('Fetch.failRequest',{'requestId':self.id,'errorReason':'Failed'},self.session)

    async def fulfill(self,status,headers,body):
        await self.cdp.send('Fetch.fulfillRequest',{'requestId':self.id,'responseCode':status,'body':base64.b64encode(body).decode(),
                                                    'responseHeaders':[{'name':k,'value':v} for k,v in headers.items()]},self.session)

MEDIA_HEADERS=('user-agent','referer','origin')
class BrowserResolver:
    def __init__(self,session=None):
        self.session=session
        self.count=0;self.spent=0;self.received=0;self.blocked=0
        self.choices=[];self.seen=set();self.ready=asyncio.Event();self.failure=None
        self.sem=asyncio.Semaphore(4)

    def fail(self,message):
        self.failure=message;self.ready.set()

    def record(self,url,kind,headers):
        public_url(url)
        if url in self.seen or len(self.choices)>=5:return
        self.seen.add(url)
        selected={key.title():headers[key] for key in MEDIA_HEADERS if key in headers}
        self.choices.append({'url':url,'kind':kind,'title':'网页动态视频 '+str(len(self.choices)+1),'headers':selected})
        self.ready.set()

    async def read(self,response):
        size=0;chunks=[]
        while True:
            take=min(32768,MAX_TOTAL-self.spent,MAX_RESPONSE+1-size)
            if take<=0:raise ValueError('动态页面超过传输预算')
            self.spent+=take
            chunk=b''
            try:chunk=await response.content.read(take)
            finally:self.spent-=take-len(chunk)
            self.received+=len(chunk);size+=len(chunk)
            if size>MAX_RESPONSE:raise ValueError('动态页面单个响应超过2MiB')
            if not chunk:return b''.join(chunks)
            chunks.append(chunk)

    async def route(self,route):
        request=route.request;response=None
        try:
            self.count+=1
            if self.count>MAX_REQUESTS:raise ValueError('动态页面请求次数超过120次')
            public_url(request.url)
            if request.resource_type in ('image','font'):
                self.blocked+=1;return await route.abort()
            if request.method not in ('GET','HEAD','POST'):
                self.blocked+=1;return await route.abort()
            post=request.post_data_buffer
            if post and len(post)>MAX_POST:raise ValueError('动态页面请求正文超过16KiB')
            incoming=await request.all_headers()
            headers=dict([(k,v) for k,v in incoming.items() if not k.startswith(':') and k.lower() not in WITHHELD and len(v)<=4096][:MAX_HEADERS])
            headers['Accept-Encoding']='identity'
            async with self.sem:
                # A navigation's redirect returns to the browser as a new routed request, but a
                # script request does not follow a fulfilled 3xx: follow those here, public hops only.
                target=request.url;method=request.method
                for hop in range(5):
                    response=await self.session.request(method,URL(target,encoded=True),headers=headers,data=post,allow_redirects=False)
                    location=response.headers.get('Location')
                    if request.resource_type=='document' or response.status not in (301,302,303,307,308) or not location:break
                    if hop==4:raise ValueError('动态页面跳转次数超出限制')
                    if response.status==303 or method=='POST' and response.status in (301,302):method,post='GET',None
                    response.release();response=None
                    target=urljoin(target,location);public_url(target)
                content=response.headers.get('Content-Type','').lower()
                path=urlsplit(target).path.lower()
                if response.status in (200,206):
                    if 'mpegurl' in content or path.endswith('.m3u8'):
                        self.record(target,'hls',incoming);return await route.abort()
                    if path.endswith(('.mp4','.webm','.mov')) or content.startswith(('video/','audio/')) or request.resource_type=='media':
                        self.record(target,'mp4',incoming);return await route.abort()
                    if path.endswith('.mpd') or 'dash+xml' in content:
                        self.blocked+=1;return await route.abort()
                body=await self.read(response)
                if response.status==200 and body.lstrip().startswith(b'#EXTM3U'):
                    self.record(target,'hls',incoming);return await route.abort()
                outgoing={k:v for k,v in response.headers.items() if k.lower() not in ('content-length','transfer-encoding','connection','content-encoding')}
                # Accept-Encoding identity; do not silently corrupt an unexpectedly compressed body.
                if response.headers.get('Content-Encoding'):
                    outgoing['Content-Encoding']=response.headers['Content-Encoding']
                await route.fulfill(status=response.status,headers=outgoing,body=body)
        except asyncio.CancelledError:raise
        except ValueError as e:
            # A private/subnet attempt is denied but does not grant or expand access.
            self.blocked+=1
            if '超过' in str(e):self.fail(str(e))
            try:await route.abort()
            except Exception:pass
        except (aiohttp.ClientError,OSError,asyncio.TimeoutError):
            self.blocked+=1
            try:await route.abort()
            except Exception:pass
        finally:
            if response is not None:response.release()

    def spawn(self,coroutine):
        task=asyncio.create_task(coroutine);self.tasks.add(task);task.add_done_callback(self.tasks.discard)

    def event(self,method,params,session):
        if method=='Fetch.requestPaused':self.spawn(self.route(Paused(self.cdp,session,params)))
        # Frames in other processes and workers attach paused until interception covers them; a worker's
        # requests pause on its page's session.
        elif method=='Target.attachedToTarget' and session:self.spawn(self.attach(params['sessionId'],params['targetInfo']['type']))
        elif method=='Target.targetCreated' and params['targetInfo']['type']=='page' and params['targetInfo'].get('openerId'):
            self.spawn(self.cdp.send('Target.closeTarget',{'targetId':params['targetInfo']['targetId']}))

    async def attach(self,session,kind):
        try:
            if kind in ('page','iframe'):
                await self.cdp.send('Fetch.enable',{},session)
                await self.cdp.send('Network.enable',{},session)
                await self.cdp.send('Network.setBypassServiceWorker',{'bypass':True},session)
                await self.cdp.send('Page.enable',{},session)
                await self.cdp.send('Page.addScriptToEvaluateOnNewDocument',{'source':INIT_SCRIPT,'runImmediately':True},session)
                await self.cdp.send('Target.setAutoAttach',{'autoAttach':True,'waitForDebuggerOnStart':True,'flatten':True},session)
            if kind!='page':await self.cdp.send('Runtime.runIfWaitingForDebugger',{},session)
        except CDPError:pass  # the frame went away while attaching

    async def launch(self,profile):
        process=await asyncio.create_subprocess_exec('chromium-headless-shell',*BROWSER_ARGS,'--user-data-dir='+profile,'about:blank',
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
        lines=[]
        while not lines or not lines[-1].startswith(b'DevTools listening on '):
            line=await process.stderr.readline()
            if not line:
                await process.wait()
                raise RuntimeError('浏览器启动失败：'+b''.join(lines[-5:]).decode(errors='replace'))
            lines.append(line)
        return process,lines[-1].split(b' on ',1)[1].strip().decode()

    async def discover(self,url):
        public_url(url)
        if sys.platform=='linux':
            available=next(int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))
            if available<384*1024**2:raise RuntimeError('当前可用内存不足，已保留现有播放，请稍后解析动态网页')
        owned=self.session is None
        if owned:
            self.session=aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver(),limit=4,use_dns_cache=False),timeout=aiohttp.ClientTimeout(total=12,connect=6,sock_read=8),auto_decompress=False,trust_env=False)
        self.tasks=set()
        try:
            with tempfile.TemporaryDirectory(prefix='browser-') as profile:
                process,endpoint=await self.launch(profile)
                drain=asyncio.create_task(process.stderr.read())
                try:
                    async with aiohttp.ClientSession() as devtools,devtools.ws_connect(endpoint) as ws:
                        self.cdp=CDP(ws,self.event)
                        try:
                            await self.cdp.send('Browser.setDownloadBehavior',{'behavior':'deny'})
                            await self.cdp.send('Target.setDiscoverTargets',{'discover':True})
                            target=(await self.cdp.send('Target.createTarget',{'url':'about:blank'}))['targetId']
                            page=(await self.cdp.send('Target.attachToTarget',{'targetId':target,'flatten':True}))['sessionId']
                            await self.attach(page,'page')
                            navigation=asyncio.create_task(self.cdp.send('Page.navigate',{'url':url},page))
                            try:
                                await asyncio.wait_for(self.ready.wait(),MEDIA_WAIT)
                                await asyncio.sleep(.5)
                                if self.failure:raise RuntimeError(self.failure)
                                if not self.choices:raise RuntimeError('未发现公开可用片源；不处理登录、DRM或验证码绕过')
                                title=str((await self.cdp.send('Runtime.evaluate',{'expression':'document.title','returnByValue':True},page))['result'].get('value',''))[:160]
                                if title:
                                    for i,choice in enumerate(self.choices):choice['title']=title+' · 片源'+str(i+1)
                                return {'choices':self.choices,'discovery':{'requests':self.count,'bytes':self.received,'blocked':self.blocked,'browser_persistent':False,'media_downloaded':False}}
                            except asyncio.TimeoutError:raise RuntimeError(f'动态页面{MEDIA_WAIT}秒内未发现可用媒体；浏览器已关闭')
                            finally:
                                navigation.cancel()
                                for task in list(self.tasks):task.cancel()
                                await asyncio.gather(navigation,*self.tasks,return_exceptions=True)
                                try:await self.cdp.send('Browser.close')
                                except CDPError:pass  # the browser may drop the connection before answering
                        finally:
                            self.cdp.reader.cancel()
                            await asyncio.gather(self.cdp.reader,return_exceptions=True)
                finally:
                    try:await asyncio.wait_for(process.wait(),5)
                    except asyncio.TimeoutError:process.kill();await process.wait()
                    drain.cancel();await asyncio.gather(drain,return_exceptions=True)
        finally:
            if owned and self.session:await self.session.close();self.session=None

async def main():
    try:print(json.dumps(await BrowserResolver().discover(sys.argv[1]),ensure_ascii=False))
    except Exception as e:
        print(str(e)[:12000],file=sys.stderr);raise SystemExit(1)
if __name__=='__main__':asyncio.run(main())
