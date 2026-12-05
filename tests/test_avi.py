import asyncio,json,subprocess,sys,tempfile,unittest
from pathlib import Path
from urllib.parse import quote
from tests.media_fixture import clip
from tests.upload_client import upload
from aiohttp.test_utils import TestClient,TestServer
from cinema.server import create_app
H264_AVI=('avi','-c:v','libx264','-bf','0','-pix_fmt','yuv420p')
class AviUploadTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.client=TestClient(TestServer(create_app(self.tmp.name,'test-password-123456',secure=False)));await self.client.start_server();await self.client.post('/api/login',json={'room':'01'})
 async def asyncTearDown(self):
  await self.client.close();self.tmp.cleanup()
 async def upload(self,name,data):return await upload(self.client,name,data)
 async def worker(self):
  p=await asyncio.create_subprocess_exec(sys.executable,'-m','cinema.conversion','--once','--data-dir',self.tmp.name);self.assertEqual(await p.wait(),0)
 async def finish(self,response):
  self.assertEqual(response.status,202,await response.text());job=await response.json();self.assertEqual((await (await self.client.get('/api/library')).json())['files'],[])
  await self.worker();jobs=(await (await self.client.get('/api/conversions')).json())['jobs'];done=next(j for j in jobs if j['id']==job['id']);self.assertEqual(done['status'],'done',done);self.assertFalse((self.root/'incoming'/(job['id']+'.mkv')).exists());output=self.root/'media'/done['output'];streams=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(output)]))['streams'];self.assertEqual([s['codec_name'] for s in streams],['h264','aac']);self.assertEqual((await self.client.get('/media/'+quote(done['output'],safe=''))).status,200);return done
 async def test_avi_h264_mp3_becomes_mp4_with_only_audio_converted(self):
  done=await self.finish(await self.upload('网页AVI自动处理测试.AVI',clip(*H264_AVI,audio='libmp3lame')));self.assertEqual(done['mode'],'audio')
 async def test_avi_renamed_to_mp4_is_handled_by_its_real_container(self):
  done=await self.finish(await self.upload('renamed.mp4',clip(*H264_AVI,audio='aac')));self.assertEqual(done['mode'],'remux')
  r=await self.upload('renamed-legacy.mp4',clip('avi','-c:v','mpeg4',audio='aac'));self.assertEqual(r.status,422);self.assertEqual(r.headers['X-Cinema-Error'],'upload_needs_reencode')
 async def test_avi_and_mkv_share_queue_cap_and_cancel(self):
  jobs=[]
  for name,data in [('first.mkv',clip('matroska','-c:v','libx264','-pix_fmt','yuv420p')),('second.avi',clip(*H264_AVI)),('third.AVI',clip(*H264_AVI))]:
   response=await self.upload(name,data);self.assertEqual(response.status,202);jobs.append(await response.json())
  self.assertEqual((await self.upload('fourth.avi',clip(*H264_AVI))).status,409)
  for j in jobs:self.assertEqual((await self.client.post('/api/conversions/'+j['id']+'/cancel')).status,202)
  sentinel=self.root/'incoming/keep.txt';sentinel.write_text('keep');await self.worker();self.assertEqual(sentinel.read_text(),'keep');self.assertEqual(list((self.root/'incoming').glob('*.mkv')),[])
