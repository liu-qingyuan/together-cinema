"""Chromium vs Lightpanda on the extractor's dynamic-resolve path (#91). Evaluation only.

Runs cinema.browser_resolver.BrowserResolver unchanged against real pages, once with the image's
chromium-headless-shell and once with a Lightpanda CDP server swapped in at launch(). Linux only
(peak PSS is read from /proc): run it inside the extractor image with the production limits,
as in docs/performance-baseline.md.
"""
import argparse,asyncio,json,os,platform,socket,subprocess,time
from pathlib import Path
import aiohttp
from cinema import browser_resolver
from cinema.browser_resolver import BrowserResolver,CDP,CDPError

LIGHTPANDA_ARGS=('--http-proxy','http://127.0.0.1:9','--load-resources','iframe','--load-resources','media',
                 '--load-resources','worker','--load-resources','stylesheet','--log-level','error')

def tree_pss(root):
    """Proportional set size of root and all its descendants (shared pages counted once overall)."""
    parents={}
    for stat in Path('/proc').glob('[0-9]*/stat'):
        try:fields=stat.read_text().rsplit(')',1)[1].split()
        except OSError:continue
        parents[int(stat.parent.name)]=int(fields[1])
    pids={root};grown=True
    while grown:
        more={pid for pid,ppid in parents.items() if ppid in pids}-pids;grown=bool(more);pids|=more
    total=0
    for pid in pids:
        try:total+=next(int(line.split()[1])*1024 for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines() if line.startswith('Pss:'))
        except (OSError,StopIteration):pass
    return total

class Probe(BrowserResolver):
    """BrowserResolver that records refused CDP commands, paused requests, attached targets and peak browser PSS."""
    lightpanda=None
    def __init__(self):
        super().__init__();self.refused={};self.targets=[];self.peak=0;self.sampler=None;self.requests=[];self.started=time.monotonic();self.found=None

    async def launch(self,profile):
        if self.lightpanda:
            with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
            # Best case for Lightpanda: load the sub-resources it skips by default (iframes are off unless
            # asked), and a dead proxy as Chromium has, so only Fetch-fulfilled requests succeed.
            process=await asyncio.create_subprocess_exec(self.lightpanda,'serve','--host','127.0.0.1','--port',str(port),*LIGHTPANDA_ARGS,
                stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE,
                env={**os.environ,'LIGHTPANDA_DISABLE_TELEMETRY':'true'})
            for _ in range(100):
                try:
                    async with aiohttp.ClientSession() as s,s.get(f'http://127.0.0.1:{port}/json/version') as r:
                        endpoint=(await r.json())['webSocketDebuggerUrl']
                    break
                except (aiohttp.ClientError,OSError):await asyncio.sleep(.1)
            else:raise RuntimeError('Lightpanda did not start')
        else:process,endpoint=await super().launch(profile)
        self.sampler=asyncio.create_task(self.sample(process.pid))
        return process,endpoint

    async def sample(self,pid):
        while True:self.peak=max(self.peak,tree_pss(pid));await asyncio.sleep(.1)

    def record(self,url,kind,headers):
        if self.found is None:self.found=round(time.monotonic()-self.started,1)
        super().record(url,kind,headers)

    def event(self,method,params,session):
        if method=='Fetch.requestPaused':self.requests.append(params['resourceType']+' '+params['request']['url'][:120])
        if method=='Target.attachedToTarget':self.targets.append(params['targetInfo']['type'])
        super().event(method,params,session)

    async def discover(self,url):
        original=CDP.send
        async def send(cdp,method,params=None,session=None):
            try:return await original(cdp,method,params,session)
            except CDPError as e:
                if '连接已关闭' not in str(e):self.refused[method]=str(e)[:200]
                raise
        CDP.send=send
        try:return await super().discover(url)
        finally:
            CDP.send=original
            if self.sampler:self.sampler.cancel()

async def run(browser,url,lightpanda):
    Probe.lightpanda=lightpanda if browser=='lightpanda' else None
    probe=Probe();result={'browser':browser,'url':url}
    try:
        found=await probe.discover(url)
        result.update(success=True,candidates=[{'kind':c['kind'],'url':c['url'][:200]} for c in found['choices']],discovery=found['discovery'])
    except Exception as e:
        result.update(success=False,error=str(e)[:300])
    result.update(seconds_to_media=probe.found,seconds_total=round(time.monotonic()-probe.started,1),peak_pss_mib=round(probe.peak/1024**2,1),
                  page_requests=probe.count,requests=probe.requests[:60],refused_cdp=probe.refused,attached_targets=sorted(set(probe.targets)))
    return result

async def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('urls',nargs='+');parser.add_argument('--lightpanda',required=True)
    parser.add_argument('--output',required=True);parser.add_argument('--runs',type=int,default=2)
    args=parser.parse_args()
    out={'machine':f'{platform.system()} {platform.machine()} (extractor image)',
         'chromium':subprocess.run(['chromium-headless-shell','--version'],capture_output=True,text=True).stdout.strip(),
         'lightpanda':subprocess.run([args.lightpanda,'version'],capture_output=True,text=True).stdout.strip(),
         'lightpanda_args':LIGHTPANDA_ARGS,'media_wait_seconds':browser_resolver.MEDIA_WAIT,'runs':[]}
    for url in args.urls:
        for n in range(args.runs):
            for browser in ('chromium','lightpanda'):
                result=await run(browser,url,args.lightpanda);result['run']=n+1;out['runs'].append(result)
                print(json.dumps(result,ensure_ascii=False),flush=True)
                Path(args.output).write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n')

if __name__=='__main__':asyncio.run(main())
