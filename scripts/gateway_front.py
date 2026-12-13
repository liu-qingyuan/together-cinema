"""Run an in-process browser smoke with the Rust entry service in front of its Python app.

    python -m scripts.gateway_front gateway/target/release/gateway scripts/locale_smoke.py [smoke args]

The smokes that start their own app (`create_app` + aiohttp `TestServer`) only ever talk to
it through `server.make_url()`. This runner starts the given gateway binary in front of every
`TestServer` that serves a cinema app (same data directory and WATCH_PASSWORD, as in
compose.gateway.yml) and makes `make_url()` return the gateway's address, so the browser's every
request goes through the entry service. Other `TestServer`s (fake origins, fake APIs) are left
alone; the most recently started one is the gateway's relay origin, as tests/gateway_fixture.py
does for the HTTP contract. Nothing in the smoke itself changes.
"""
import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import TestServer  # noqa: E402
from yarl import URL  # noqa: E402

import cinema.server  # noqa: E402
from tests.gateway_fixture import start_gateway  # noqa: E402

binary, smoke, *arguments = sys.argv[1:]
binary = Path(binary).resolve()
apps = {}  # id(app) -> (data_dir, password) of every cinema app the smoke creates
others = []  # base URLs of the smoke's other TestServers, newest last
real_create_app, real_start, real_close = cinema.server.create_app, TestServer.start_server, TestServer.close


def create_app(data_dir=None, password=None, secure=None):
    app = real_create_app(data_dir, password, secure)
    apps[id(app)] = (str(data_dir or os.environ.get('DATA_DIR', '/data')), password or os.environ['WATCH_PASSWORD'])
    return app


async def start_server(self, **kwargs):
    await real_start(self, **kwargs)
    if id(self.app) not in apps:
        others.append('http://127.0.0.1:%d' % self.port)
        return
    data_dir, password = apps[id(self.app)]
    self.gateway, base = start_gateway(binary, self.port, data_dir, password,
                                       others[-1] if others else 'http://127.0.0.1:9')
    self._root = URL(base)
    print('gateway_front: %s in front of the app on port %d' % (base, self.port), flush=True)


async def close(self):
    gateway = getattr(self, 'gateway', None)
    if gateway:
        gateway.terminate()
        gateway.wait()
        self.gateway = None
    await real_close(self)


cinema.server.create_app = create_app
TestServer.start_server = start_server
TestServer.close = close
sys.argv = [smoke, *arguments]
runpy.run_path(smoke, run_name='__main__')
