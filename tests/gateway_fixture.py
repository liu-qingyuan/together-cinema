"""The Rust entry service (gateway/) as a local process in front of a test Python app, so a
black-box check can run against both deployments. Its relay requests go to `origin`, a plain-HTTP
fixture standing in for every public HTTPS origin (as the Python tests' fixture transports do).
"""
import os
import socket
import subprocess
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / 'web'


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def start_gateway(binary, app_port, data_dir, password, origin):
    """Start `binary` in front of the app on `app_port`; returns `(process, base URL)`."""
    port = free_port()
    environment = {**os.environ, 'WATCH_PASSWORD': password, 'GATEWAY_LISTEN': '127.0.0.1:%d' % port,
                   'GATEWAY_UPSTREAM': '127.0.0.1:%d' % app_port, 'WEB_DIR': str(WEB),
                   'DATA_DIR': str(data_dir), 'GATEWAY_RELAY_TEST_ORIGIN': origin}
    process = subprocess.Popen([str(binary)], env=environment)
    for _ in range(100):
        try:
            socket.create_connection(('127.0.0.1', port), timeout=1).close()
            return process, 'http://127.0.0.1:%d' % port
        except OSError:
            if process.poll() is not None:
                raise RuntimeError('gateway exited with %s' % process.returncode)
            time.sleep(.05)
    process.kill()
    raise RuntimeError('gateway did not start listening')
