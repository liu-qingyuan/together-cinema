"""Python vs Rust entry service on the same machine, same load, same container limits (#92).

    python scripts/gateway_bench.py run --oha <oha linux binary> --output docs/evidence/gateway-bench.json

Runs on a Docker host with this checkout, with the project's Python environment (aiohttp). Each cycle deploys the stack twice through the real
path, `./install.sh --no-gateway` (watch alone) and `./install.sh --gateway` (gateway in front of
watch), with compose.yml's limits (watch 192m / 1 CPU, gateway 64m / 1 CPU), and measures:

- cold start: `docker compose up -d` from no containers until `GET /` answers 200 on the host
  port; and `docker restart` of the entry container until the same;
- idle memory: RSS and PSS of every process in the serving containers (watch; gateway + watch),
  sampled from /proc through a helper container sharing the target's PID namespace;
- under load: oha (pinned, static linux binary, --oha) in a container on the deployment's network
  against the entry service, while the sampler records peak memory and CPU seconds per process:
  versioned asset, page `/`, `/media` 1 MiB Range, relay of a whole MP4, relay of 64 KiB MP4
  ranges, relay of HLS segments.

The relay needs an origin. Like the tests (tests/gateway_fixture.py, GATEWAY_RELAY_TEST_ORIGIN),
an `origin` container (Caddy's file server) serves generated media over plain HTTP and both
implementations fetch it by path instead of the public HTTPS address: watch runs `gateway_bench.py watch`, which replaces only
`ExternalMedia.request`'s transport, then starts cinema.server unchanged. The relay part therefore
adds a bench override (written to a temp dir) on top of the compose files install.sh selected;
cold start and idle memory use the compose files alone. The gateway image is pulled once
before measuring (GATEWAY_PULL_POLICY=missing), so no start includes a registry round trip. Only generated media; never a personal
deployment. The `watch` and `sample` subcommands run inside the app image.
"""
import argparse
import datetime
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = 'tc92bench'
ORIGIN_VOLUME = PROJECT + '_origin'
ORIGIN_IMAGE = 'caddy:2.11.9-alpine'  # The https service's image in compose.yml.
FILM = 'bench-film.mp4'
ROOM = 'BENCH'


# ---- inside containers -------------------------------------------------------------------

def watch_main():
    """cinema.server with the relay's origin requests sent to the bench origin by path."""
    import runpy
    import socket
    from urllib.parse import urlsplit
    from yarl import URL
    sys.path.insert(0, '/app')  # The image's WORKDIR, where cinema/ lives.
    import cinema.external_media as external_media
    origin = {}

    async def request(self, url, method='GET', headers=None):
        external_media.public_url(url)
        if not origin:  # An IP literal: watch's public-only DNS resolver would refuse the name.
            origin['base'] = 'http://%s:8000' % socket.gethostbyname('origin')
        # The same request headers as ExternalMedia.request, which this replaces.
        response = await self.session.request(method, origin['base'] + urlsplit(url).path, allow_redirects=False,
                                              headers={'User-Agent': 'Mozilla/5.0', 'Accept-Encoding': 'identity',
                                                       **(headers or {})})
        response._url = URL(url)
        return response

    external_media.ExternalMedia.request = request
    sys.argv = ['cinema.server']
    runpy.run_module('cinema.server', run_name='__main__')


def sample_main(interval):
    """Every `interval` s one JSON line: RSS, PSS and CPU ticks of each process but init and us."""
    me, tick = os.getpid(), os.sysconf('SC_CLK_TCK')
    while True:
        procs = []
        for entry in os.listdir('/proc'):
            if not entry.isdigit() or int(entry) in (1, me):
                continue
            try:
                cmd = Path('/proc/%s/cmdline' % entry).read_bytes().split(b'\0')
                stat = Path('/proc/%s/stat' % entry).read_text().rsplit(')', 1)[1].split()
                rollup = Path('/proc/%s/smaps_rollup' % entry).read_text().splitlines()
            except OSError:
                continue
            command = b' '.join(cmd[:3]).decode(errors='replace').strip()
            if command.startswith(('python -c', '/gateway health')):  # The Docker health check.
                continue
            fields = {line.split(':')[0]: int(line.split()[1]) for line in rollup[1:]}
            procs.append({'pid': int(entry), 'cmd': command,
                          'rss_kib': fields['Rss'], 'pss_kib': fields['Pss'],
                          'cpu_s': (int(stat[11]) + int(stat[12])) / tick})
        print(json.dumps({'procs': procs}), flush=True)
        time.sleep(interval)


# ---- orchestration on the Docker host ----------------------------------------------------

def sh(*command, env=None, check=True):
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError('%s failed (%d): %s' % (' '.join(command), result.returncode,
                                                   (result.stderr or result.stdout)[-2000:]))
    return result.stdout


class RoomKeeper:
    """A member in each room (aiohttp WebSocket, on its own thread) playing the given film."""

    def __init__(self, port, cookie, films):
        import asyncio
        self.loop, self.ready = asyncio.new_event_loop(), threading.Event()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.task = asyncio.run_coroutine_threadsafe(self.keep(port, cookie, films), self.loop)
        if not self.ready.wait(15):
            raise RuntimeError('could not start playing the network sources: %s' % self.task)

    async def keep(self, port, cookie, films):
        import asyncio
        import aiohttp
        async with aiohttp.ClientSession(headers={'Cookie': cookie}) as session:
            sockets = []
            for room, film in films.items():
                ws = await session.ws_connect('http://127.0.0.1:%d/ws?room=%s&name=bench' % (port, room))
                while (await ws.receive_json()).get('type') != 'hello':
                    pass
                await ws.send_json({'type': 'control', 'file': film, 'position': 0, 'paused': False})
                sockets.append(ws)
            self.ready.set()

            async def drain(ws):
                async for _ in ws:
                    pass

            await asyncio.gather(*(drain(ws) for ws in sockets))

    def stop(self):
        self.task.cancel()


class Bench:
    def __init__(self, args):
        self.args = args
        self.port = args.port
        # The gateway image is pulled once up front, so that no cold start includes a registry round trip.
        sh('docker', 'pull', '-q', args.gateway_image)
        self.env = dict(os.environ, COMPOSE_PROJECT_NAME=PROJECT, GATEWAY_IMAGE=args.gateway_image,
                        GATEWAY_PULL_POLICY='missing')
        self.app_image = PROJECT + '-app:local'
        self.oha_bin = Path(args.oha).expanduser().resolve()
        self.work = Path(tempfile.mkdtemp(prefix='gateway-bench-'))
        self.samplers = 0

    # -- deployment
    def compose(self, *command, override=False):
        files = self.compose_files + ([str(self.work / 'override.yml')] if override else [])
        flags = [part for name in files for part in ('-f', name)]
        return sh('docker', 'compose', *flags, *command, env=self.env)

    def install(self, deployment):
        sh('./install.sh', '--port', str(self.port), '--gateway' if deployment == 'gateway' else '--no-gateway',
           env=self.env)
        self.deployment = deployment
        self.compose_files = ['compose.yml'] + (['compose.gateway.yml'] if deployment == 'gateway' else [])
        self.entry = 'gateway' if deployment == 'gateway' else 'watch'
        self.containers = ['watch'] + (['gateway'] if deployment == 'gateway' else [])
        override = {'services': {
            'watch': {'command': ['python', '/bench/gateway_bench.py', 'watch'],
                      'volumes': ['%s:/bench/gateway_bench.py:ro' % Path(__file__).resolve()]},
            # Multi-threaded and sendfile-backed, so the origin is not what limits either relay.
            'origin': {'image': ORIGIN_IMAGE, 'pull_policy': 'missing',
                       'command': ['caddy', 'file-server', '--root', '/srv', '--listen', ':8000'],
                       'volumes': ['origin:/srv:ro']}},
            'volumes': {'origin': {'external': True, 'name': ORIGIN_VOLUME}}}
        if deployment == 'gateway':
            override['services']['gateway'] = {'environment': {'GATEWAY_RELAY_TEST_ORIGIN': 'http://origin:8000'}}
        (self.work / 'override.yml').write_text(json.dumps(override))

    def get(self, path, headers=None, body=None):
        request = urllib.request.Request('http://127.0.0.1:%d%s' % (self.port, path), headers=headers or {},
                                         data=body and json.dumps(body).encode())
        if body:
            request.add_header('Content-Type', 'application/json')
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.headers, response.read()

    def first_ok(self, started, limit=120):
        while True:
            try:
                if self.get('/')[0] == 200:
                    return time.monotonic() - started
            except OSError:
                pass
            if time.monotonic() - started > limit:
                raise RuntimeError('no 200 on / within %d s' % limit)
            time.sleep(.02)

    def cold_start(self):
        """Seconds from `docker compose up -d` (no containers) to the first 200 on `/`, polled while
        compose is still starting the rest (it waits for watch's health check to start the converter)."""
        self.compose('down')
        flags = [part for name in self.compose_files for part in ('-f', name)]
        started = time.monotonic()
        up = subprocess.Popen(['docker', 'compose', *flags, 'up', '-d', '--no-build'], cwd=ROOT, env=self.env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        seconds = self.first_ok(started)
        if up.wait():
            raise RuntimeError('compose up failed: ' + up.stderr.read())
        return round(seconds, 3)

    def restart(self):
        started = time.monotonic()
        sh('docker', 'restart', '%s-%s-1' % (PROJECT, self.entry))
        return round(self.first_ok(started), 3)

    # -- fixtures
    def media_fixtures(self):
        """The film in the deployment's media volume and the origin's media, generated once."""
        ffmpeg = ['docker', 'run', '--rm', '--user', '10001:10001', '--entrypoint', 'ffmpeg']
        sh(*ffmpeg, '-v', PROJECT + '_media:/data', self.app_image, '-v', 'error', '-y', '-f', 'lavfi', '-i',
           'testsrc2=s=1280x720:r=24', '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '75', '-c:v', 'libx264',
           '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart',
           '/data/media/' + FILM)
        # Written as root into the bench's own volume; the origin (uid 10001) only reads it.
        sh('docker', 'run', '--rm', '--user', '0', '-w', '/srv', '--entrypoint', 'sh', '-v', ORIGIN_VOLUME + ':/srv',
           self.app_image, '-c',
           'test -s hls/index.m3u8 && exit; rm -rf big.mp4 hls; mkdir hls && '
           'ffmpeg -v error -f lavfi -i testsrc2=s=1920x1080:r=30 -t 45 -c:v libx264 -preset ultrafast -b:v 6M '
           '-maxrate 6M -bufsize 12M -pix_fmt yuv420p -movflags +faststart big.mp4 && '
           'ffmpeg -v error -f lavfi -i testsrc2=s=1280x720:r=24 -f lavfi -i sine=frequency=440 '
           '-t 60 -c:v libx264 -preset veryfast -b:v 2M -pix_fmt yuv420p -g 48 -c:a aac -f hls -hls_time 2 '
           '-hls_playlist_type vod -hls_segment_filename hls/seg%03d.ts hls/index.m3u8')
        sizes = sh('docker', 'run', '--rm', '--entrypoint', 'sh', '-v', ORIGIN_VOLUME + ':/srv:ro', '-v',
                   PROJECT + '_media:/data:ro', self.app_image, '-c',
                   'stat -c "%n %s" /srv/big.mp4 /data/media/' + FILM + '; ls /srv/hls/*.ts | wc -l; du -sb /srv/hls')
        return sizes.split('\n')

    # -- sampling and load
    def sampler(self, container):
        self.samplers += 1
        name = '%s-sample-%d' % (PROJECT, self.samplers)
        process = subprocess.Popen(
            ['docker', 'run', '--rm', '--name', name, '--pid', 'container:%s-%s-1' % (PROJECT, container), '--cap-add', 'SYS_PTRACE',
             '--user', '0', '--entrypoint', 'python', '-v', '%s:/bench.py:ro' % Path(__file__).resolve(),
             self.app_image, '/bench.py', 'sample', '0.25'], stdout=subprocess.PIPE, text=True)
        lines = []

        def read():
            for line in process.stdout:
                lines.append((time.monotonic(), json.loads(line)))

        threading.Thread(target=read, daemon=True).start()
        while not lines:
            time.sleep(.05)
        return name, lines

    def stop_samplers(self, samplers):
        sh('docker', 'rm', '-f', *(name for name, _ in samplers.values()))

    def window(self, samplers, started, ended):
        """Per container: each process's peak RSS/PSS and CPU seconds between two instants."""
        result = {}
        for container, (_, lines) in samplers.items():
            inside = [data for at, data in lines if started <= at <= ended]
            before = [data for at, data in lines if at < started][-1:] or inside[:1]
            after = inside[-1:]
            procs = {}
            for data in before + inside:
                for proc in data['procs']:
                    entry = procs.setdefault(proc['pid'], {'cmd': proc['cmd'], 'rss_kib_peak': 0, 'pss_kib_peak': 0,
                                                           'rss_kib': [], 'pss_kib': []})
                    entry['rss_kib_peak'] = max(entry['rss_kib_peak'], proc['rss_kib'])
                    entry['pss_kib_peak'] = max(entry['pss_kib_peak'], proc['pss_kib'])
                    entry['rss_kib'].append(proc['rss_kib'])
                    entry['pss_kib'].append(proc['pss_kib'])
            start_cpu = {p['pid']: p['cpu_s'] for data in before for p in data['procs']}
            for data in after:
                for proc in data['procs']:
                    procs[proc['pid']]['cpu_s'] = round(proc['cpu_s'] - start_cpu.get(proc['pid'], 0), 2)
            for entry in procs.values():
                entry['rss_kib_mean'] = round(statistics.mean(entry.pop('rss_kib')))
                entry['pss_kib_mean'] = round(statistics.mean(entry.pop('pss_kib')))
            result[container] = {'samples': len(inside), 'processes': list(procs.values())}
        return result

    def oha(self, url, *options, urls=None):
        mounts = ['-v', '%s:/oha:ro' % self.oha_bin.parent]
        if urls:
            (self.work / 'urls.txt').write_text('\n'.join(urls) + '\n')
            mounts += ['-v', '%s:/urls.txt:ro' % (self.work / 'urls.txt')]
        output = sh('docker', 'run', '--rm', '--network', PROJECT + '_default', '--cpus', '4', *mounts,
                    '--entrypoint', '/oha/' + self.oha_bin.name, 'python:3.13-slim', '--no-tui', '--output-format',
                    'json', *options, *(['--urls-from-file', '/urls.txt'] if urls else [url]))
        report = json.loads(output)
        summary, latency = report['summary'], report['latencyPercentiles']
        return {'requests': sum(report['statusCodeDistribution'].values()),
                'status': report['statusCodeDistribution'], 'errors': report.get('errorDistribution', {}),
                'requests_per_s': round(summary['requestsPerSec'], 1),
                'bytes_per_s': round(summary.get('sizePerSec') or 0),
                'total_bytes': summary.get('totalData'),
                'p50_ms': round(latency['p50'] * 1000, 3), 'p99_ms': round(latency['p99'] * 1000, 3),
                'max_ms': round(summary['slowest'] * 1000, 3)}

    def loads(self):
        base = 'http://%s:8080' % self.entry
        _, headers, _ = self.get('/api/login', body={'room': ROOM})
        cookie = next(part.strip() for part in headers['Set-Cookie'].split(';') if part.strip().startswith('watch_session='))
        member = {'Cookie': cookie}

        def resolve(url):
            _, _, body = self.get('/api/network/resolve', member, {'url': url, 'mode': 'relay'})
            return json.loads(body)['choices'][0]

        asset = '/assets/' + sorted(name for name in os.listdir(ROOT / 'web/assets') if name.endswith('.js'))[0]
        session = ['-H', 'Cookie: ' + cookie]
        relay = {}

        def start_relay():
            """Two network sources, each the playing film of a room a connected member keeps, as
            when people watch them; watch releases a played source no room is showing any more."""
            relay['mp4'] = resolve('https://media.bench/big.mp4')
            relay['hls'] = resolve('https://media.bench/hls/index.m3u8')
            relay['keeper'] = RoomKeeper(self.port, cookie, {'BENCHM': relay['mp4']['file'],
                                                             'BENCHH': relay['hls']['file']})
            manifest = self.get(relay['hls']['url'], member)[2].decode()
            relay['segments'] = [base + line for line in manifest.splitlines() if line.startswith('/api/network/')]
            return {'hls_segments': len(relay['segments'])}

        plan = [
            ('static_asset', lambda: self.oha(base + asset, '-c', '32', '-z', '10s')),
            ('page', lambda: self.oha(base + '/', '-c', '32', '-z', '10s')),
            ('media_range_1mib', lambda: self.oha(base + '/media/' + FILM, '-c', '16', '-z', '10s', *session,
                                                  '-H', 'Range: bytes=0-1048575')),
            ('relay_sources', start_relay),
            # Request counts, not durations: watch's 24-hour relay quota (5 GiB, in memory, fresh in
            # every cycle) must cover all three relay loads, about 4 GB together.
            ('relay_mp4_whole', lambda: self.oha(base + relay['mp4']['url'], '-c', '6', '-n', '90', *session)),
            ('relay_mp4_range_64kib', lambda: self.oha(base + relay['mp4']['url'], '-c', '6', '-n', '9000',
                                                       *session, '-H', 'Range: bytes=1048576-1114111')),
            ('relay_hls_segments', lambda: self.oha('', '-c', '6', '-n', str(20 * len(relay['segments'])),
                                                    *session, urls=relay['segments'])),
        ]
        samplers = {name: self.sampler(name) for name in self.containers}
        try:
            time.sleep(1)
            results = {'asset': asset}
            for name, run in plan:
                started = time.monotonic()
                results[name] = run()
                time.sleep(.5)
                results[name]['serving'] = self.window(samplers, started, time.monotonic())
                time.sleep(2)
            _, _, stats = self.get('/api/network/stats', member)
            results['network_stats_after'] = json.loads(stats)
        finally:
            self.stop_samplers(samplers)
            if 'keeper' in relay:
                relay['keeper'].stop()
        return results

    def idle(self, seconds):
        samplers = {name: self.sampler(name) for name in self.containers}
        try:
            started = time.monotonic()
            time.sleep(seconds)
            return self.window(samplers, started, time.monotonic())
        finally:
            self.stop_samplers(samplers)

    def cycle(self, deployment):
        self.install(deployment)
        result = {'deployment': deployment, 'compose_files': self.compose_files,
                  'cold_start_s': [self.cold_start() for _ in range(self.args.starts)]}
        time.sleep(15)  # Let start-up work settle before calling it idle.
        result['idle'] = self.idle(10)
        result['restart_entry_s'] = [self.restart() for _ in range(self.args.starts)]
        self.compose('up', '-d', '--no-build', '--wait', override=True)
        self.first_ok(time.monotonic())
        result['load'] = self.loads()
        self.compose('down', override=True)
        return result

    def images(self):
        result = {}
        for name in [self.app_image, self.args.gateway_image]:
            layers = [int(size) for size in sh('docker', 'history', '--human=false', '--format', '{{.Size}}',
                                               name).split()]
            saved = subprocess.run('docker save %s | gzip -6 | wc -c' % name, shell=True, capture_output=True,
                                   text=True, check=True).stdout
            result[name] = {'layers_total_bytes': sum(layers),
                            'inspect_size_bytes': int(sh('docker', 'image', 'inspect', '-f', '{{.Size}}', name)),
                            'saved_gzip_bytes': int(saved)}
        return result


def run_main(args):
    bench = Bench(args)
    result = {'measured_at': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
              'commit': sh('git', 'rev-parse', '--short', 'HEAD').strip(),
              'machine': '%s; Docker %s, %s CPUs / %.1f GiB for the VM' % (
                  sh('sysctl', '-n', 'machdep.cpu.brand_string', check=False).strip() or sys.platform,
                  sh('docker', 'version', '--format', '{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}').strip(),
                  *(lambda cpus, mem: (cpus, int(mem) / 2**30))(*sh('docker', 'info', '--format',
                                                                    '{{.NCPU}} {{.MemTotal}}').split())),
              'gateway_image': args.gateway_image,
              'oha': sh('docker', 'run', '--rm', '-v', '%s:/oha:ro' % bench.oha_bin.parent, '--entrypoint',
                        '/oha/' + bench.oha_bin.name, 'python:3.13-slim', '--version').strip(),
              'cycles': []}
    try:
        bench.install('python')
        result['fixtures'] = bench.media_fixtures()
        for number in range(args.cycles):
            for deployment in (['python', 'gateway'] if number % 2 == 0 else ['gateway', 'python']):
                print('cycle %d: %s' % (number + 1, deployment), file=sys.stderr, flush=True)
                result['cycles'].append(bench.cycle(deployment))
                Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=1) + '\n')
        result['images'] = bench.images()
    finally:
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=1) + '\n')
        if not args.keep:
            sh('docker', 'compose', '-f', 'compose.yml', '-f', 'compose.gateway.yml', 'down', '--volumes',
               '--remove-orphans', env=bench.env, check=False)
            sh('docker', 'volume', 'rm', ORIGIN_VOLUME, check=False)
        shutil.rmtree(bench.work, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', help='measure both deployments on this Docker host')
    run.add_argument('--output', required=True)
    run.add_argument('--cycles', type=int, default=3, help='alternating python/gateway rounds')
    run.add_argument('--starts', type=int, default=3, help='cold starts and restarts per round')
    run.add_argument('--port', type=int, default=18092)
    run.add_argument('--oha', required=True, help='static linux oha binary for the Docker host architecture')
    run.add_argument('--gateway-image', default='ghcr.io/liu-qingyuan/together-cinema-gateway:latest')
    run.add_argument('--keep', action='store_true', help='leave the deployment and volumes for inspection')
    commands.add_parser('watch')
    commands.add_parser('sample').add_argument('interval', type=float)
    args = parser.parse_args()
    if args.command == 'run':
        run_main(args)
    elif args.command == 'watch':
        watch_main()
    else:
        sample_main(args.interval)


if __name__ == '__main__':
    main()
