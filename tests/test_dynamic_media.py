import asyncio,unittest,tempfile,json,sys
from pathlib import Path
from aiohttp import web
from aiohttp.test_utils import TestServer
from yarl import URL
from cinema.external_media import ExternalMedia

class DynamicFallback(unittest.IsolatedAsyncioTestCase):
 async def test_html_without_static_video_uses_generic_fixed_worker(self):
  calls=[]
  async def dynamic(request):
   calls.append((request.path,await request.json(),request.headers.get('X-Extractor-Token')))
   return web.json_response({'choices':[{'url':'https://cdn.example/video.m3u8','kind':'hls','title':'dynamic','headers':{'User-Agent':'fixture-browser','Origin':'https://page.example'}}]})
  app=web.Application();app.router.add_post('/resolve-page',dynamic);worker=TestServer(app);await worker.start_server()
  class HTMLMedia(ExternalMedia):
   async def request(self,url,method='GET',headers=None):
    class Response:
     status=200;headers={'Content-Type':'text/html'};url=URL('https://page.example/watch')
     class Content:
      async def iter_chunked(self,n):yield b'<html><script>loadPlayer()</script><div id="player"></div></html>'
     content=Content()
     def release(self):pass
    return Response()
  media=HTMLMedia(str(worker.make_url('')).rstrip('/'),'fixture-token');await media.start()
  try:
   choices=await media.resolve('https://page.example/watch','relay');self.assertEqual(choices[0]['kind'],'hls');self.assertEqual(calls,[('/resolve-page',{'url':'https://page.example/watch'},'fixture-token')]);self.assertFalse(media.resolve_busy)
  finally:await media.close();await worker.close()

class GatewayPolicy(unittest.IsolatedAsyncioTestCase):
 async def test_private_urls_and_credentials_never_reach_transport(self):
  from cinema.browser_resolver import BrowserResolver
  from types import SimpleNamespace
  class Request:
   resource_type='xhr';method='GET';post_data_buffer=None
   async def all_headers(self):return {'cookie':'SECRET','authorization':'SECRET','referer':'https://page.example','user-agent':'browser'}
  class Route:
   def __init__(self,url):self.request=Request();self.request.url=url;self.aborted=False;self.result=None
   async def abort(self):self.aborted=True
   async def fulfill(self,**kwargs):self.result=kwargs
  class Content:
   async def read(self,n):raise AssertionError('media body must not be read')
  response=SimpleNamespace(status=200,headers={'Content-Type':'application/vnd.apple.mpegurl'},content=Content(),release=lambda:None)
  class Session:
   def __init__(self):self.calls=[]
   async def request(self,*args,**kwargs):self.calls.append((args,kwargs));return response
  session=Session();resolver=BrowserResolver(session)
  for url in ['https://127.0.0.1/a','https://169.254.169.254/a','https://localhost/a','http://example.com/a','https://user:pass@example.com/a']:
   route=Route(url);await resolver.route(route);self.assertTrue(route.aborted)
  self.assertEqual(session.calls,[])
  route=Route('https://cdn.example/a%3Bb%3D1/index.m3u8');await resolver.route(route)
  self.assertTrue(route.aborted);self.assertEqual(resolver.received,0);self.assertEqual(len(resolver.choices),1)
  args,kwargs=session.calls[0];self.assertEqual(str(args[1]),route.request.url);self.assertNotIn('cookie',kwargs['headers']);self.assertNotIn('authorization',kwargs['headers']);self.assertEqual(resolver.choices[0]['headers']['Referer'],'https://page.example')
 async def test_headers_a_page_script_sets_reach_the_site_but_credentials_do_not(self):
  # Sites such as SPA video portals sign their API calls with custom headers (web-sign, x-client).
  from cinema.browser_resolver import BrowserResolver
  from types import SimpleNamespace
  sent={':path':'/api','cookie':'SECRET','authorization':'SECRET','proxy-authorization':'SECRET','host':'evil.example',
        'accept-encoding':'gzip','web-sign':'sig','x-client':'client','referer':'https://page.example','x-long':'x'*5000}
  class Request:
   resource_type='xhr';method='GET';post_data_buffer=None;url='https://page.example/api'
   async def all_headers(self):return sent
  class Route:
   request=Request()
   async def abort(self):raise AssertionError('json api must be fulfilled')
   async def fulfill(self,**kwargs):self.result=kwargs
  class Content:
   def __init__(self):self.body=[b'{}',b'']
   async def read(self,n):return self.body.pop(0)
  response=SimpleNamespace(status=200,headers={'Content-Type':'application/json'},content=Content(),release=lambda:None)
  class Session:
   async def request(self,*args,**kwargs):self.headers=kwargs['headers'];return response
  session=Session();await BrowserResolver(session).route(Route())
  self.assertEqual((session.headers['web-sign'],session.headers['x-client'],session.headers['referer']),('sig','client','https://page.example'))
  for key in [':path','cookie','authorization','proxy-authorization','host','x-long','accept-encoding']:self.assertNotIn(key,session.headers)
  self.assertEqual(session.headers['Accept-Encoding'],'identity')
 async def test_script_request_redirects_are_followed_to_public_media_only(self):
  # A fulfilled 3xx is not followed by the page's XHR, so the resolver follows it itself.
  from cinema.browser_resolver import BrowserResolver
  from types import SimpleNamespace
  class Request:
   resource_type='xhr';method='GET';post_data_buffer=None
   def __init__(self,url):self.url=url
   async def all_headers(self):return {'referer':'https://page.example'}
  class Route:
   def __init__(self,url):self.request=Request(url);self.aborted=False
   async def abort(self):self.aborted=True
   async def fulfill(self,**kwargs):raise AssertionError('media must not be fulfilled')
  def answer(status,headers):return SimpleNamespace(status=status,headers=headers,release=lambda:None,content=None)
  hops={'https://cdn.example/a':answer(302,{'Location':'/b'}),'https://cdn.example/b':answer(200,{'Content-Type':'application/vnd.apple.mpegurl'}),
        'https://cdn.example/private':answer(302,{'Location':'https://127.0.0.1/x'})}
  class Session:
   def __init__(self):self.urls=[]
   async def request(self,method,url,**kwargs):self.urls.append(str(url));return hops[str(url)]
  session=Session();resolver=BrowserResolver(session)
  await resolver.route(Route('https://cdn.example/a'))
  self.assertEqual([choice['url'] for choice in resolver.choices],['https://cdn.example/b'])
  route=Route('https://cdn.example/private');await resolver.route(route)
  self.assertTrue(route.aborted);self.assertEqual(len(resolver.choices),1);self.assertNotIn('https://127.0.0.1/x',session.urls)

 async def test_body_and_total_budget_are_bounded(self):
  from cinema.browser_resolver import BrowserResolver,MAX_RESPONSE,MAX_TOTAL
  from types import SimpleNamespace
  class Content:
   async def read(self,n):return b'x'*n
  resolver=BrowserResolver(object());response=SimpleNamespace(content=Content())
  with self.assertRaises(ValueError):await resolver.read(response)
  self.assertLessEqual(resolver.received,MAX_RESPONSE+1);self.assertLessEqual(resolver.spent,MAX_TOTAL)

class ExtractorPageLifecycle(unittest.IsolatedAsyncioTestCase):
 async def test_worker_page_job_timeout_and_secret_not_inherited(self):
  from cinema.extractor import Extractor
  from unittest.mock import patch
  with tempfile.TemporaryDirectory() as root:
   engine=Extractor(timeout=5,temp_root=root)
   with patch.dict('os.environ',{'WATCH_PASSWORD':'NEVER-PASS-TO-CHILD','PYTHONPATH':'/untrusted-search-path'}):
    result=await engine.execute([sys.executable,'-c','from cinema.browser_resolver import BrowserResolver; import os,json; print(json.dumps({"secret":os.getenv("WATCH_PASSWORD"),"cwd":os.getcwd(),"path":os.getenv("PYTHONPATH")}))'],'https://example.com')
   self.assertIsNone(result['secret'])
   self.assertEqual(Path(result['cwd']).parent,Path(root).resolve())
   self.assertEqual(Path(result['path']),Path(__file__).resolve().parents[1])
   engine.timeout=.05
   with self.assertRaises(RuntimeError):await engine.execute([sys.executable,'-c','import time;time.sleep(20)'],'https://example.com')
   self.assertFalse(engine.busy);self.assertIsNone(engine.pid);self.assertEqual(list(Path(root).iterdir()),[])

@unittest.skipUnless(__import__('shutil').which('chromium-headless-shell'),'chromium-headless-shell not on PATH')
class RealBrowserDiscovery(unittest.IsolatedAsyncioTestCase):
 # The real headless shell over CDP. Every request the browser makes is served by the resolver's
 # session, here a fixture mapping https://<host>/<path> to a loopback server, so nothing leaves the host.
 PAGES={'page.example/page':('text/html','<title>Fixture Page</title><img src="/a.png"><iframe src="https://frame.example/frame"></iframe>'),
        'frame.example/frame':('text/html','<video src="https://cdn.example/frame.m3u8" autoplay muted></video>'),
        'page.example/worker-page':('text/html','<title>Worker Page</title><script>new Worker("/worker.js")</script>'),
        'page.example/worker.js':('text/javascript','fetch("https://cdn.example/worker/index.m3u8")'),
        'cdn.example/frame.m3u8':('application/vnd.apple.mpegurl','#EXTM3U\n'),
        'cdn.example/worker/index.m3u8':('application/vnd.apple.mpegurl','#EXTM3U\n'),
        'page.example/empty':('text/html','<title>Empty</title>')}
 async def asyncSetUp(self):
  import aiohttp
  self.requested=[]
  async def serve(request):
   key=request.match_info['host']+'/'+request.match_info['path'];self.requested.append(key)
   if key not in self.PAGES:return web.Response(status=404)
   kind,body=self.PAGES[key];return web.Response(text=body,content_type=kind)
  app=web.Application();app.router.add_get('/{host}/{path:.*}',serve)
  self.server=TestServer(app,host='127.0.0.1');await self.server.start_server()
  server=self.server;self.client=aiohttp.ClientSession(auto_decompress=False)
  class Session:
   async def request(_,method,url,**kwargs):
    return await self.client.request(method,server.make_url('/'+url.host+url.path),headers=kwargs['headers'],allow_redirects=False)
  self.session=Session()
 async def asyncTearDown(self):
  await self.client.close();await self.server.close()
 async def test_media_requested_inside_a_cross_site_iframe_is_a_candidate(self):
  from cinema.browser_resolver import BrowserResolver
  from unittest.mock import patch
  with patch.dict(sys.modules,{'playwright':None,'playwright.async_api':None}):  # the image ships no Playwright
   result=await BrowserResolver(self.session).discover('https://page.example/page')
  choice=result['choices'][0]
  self.assertEqual((choice['url'],choice['kind'],choice['title']),('https://cdn.example/frame.m3u8','hls','Fixture Page · 片源1'))
  self.assertEqual(choice['headers']['Referer'],'https://frame.example/')
  self.assertNotIn('page.example/a.png',self.requested)
  self.assertGreaterEqual(result['discovery']['blocked'],1)
 async def test_media_fetched_by_a_dedicated_worker_is_a_candidate(self):
  from cinema.browser_resolver import BrowserResolver
  result=await BrowserResolver(self.session).discover('https://page.example/worker-page')
  self.assertEqual([c['url'] for c in result['choices']],['https://cdn.example/worker/index.m3u8'])
 async def test_page_without_media_reports_the_timeout_and_closes_the_browser(self):
  import cinema.browser_resolver as module
  from unittest.mock import patch
  with patch.object(module,'MEDIA_WAIT',1):
   with self.assertRaisesRegex(RuntimeError,'未发现可用媒体；浏览器已关闭'):await module.BrowserResolver(self.session).discover('https://page.example/empty')
