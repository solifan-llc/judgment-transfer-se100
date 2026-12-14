"""Run acceptance against the candidate on a throwaway store and private socket."""
import argparse
import os
from pathlib import Path
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time

from device_acceptance import Browser, require


ROOT = Path(__file__).resolve().parent
VERSION = '1.0.98-se100.54'
PYTHON = sys.executable


def environment(tmp, app, offline):
    # Never inherit production data, keys, Gunicorn configuration, or listeners.
    env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(tmp), 'TMPDIR': str(tmp),
           'LANG': 'C.UTF-8', 'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
           'PYTHONUNBUFFERED': '1', 'JT_DATA': str(tmp / 'workspace'), 'JT_MODE': 'LOCAL_OV',
           'JT_STORE': 'local', 'JT_BUCKET': '', 'JT_CODE_HASH': (app/'CODE_HASH').read_text().strip()}
    if not offline:
        require({n for _, n in socket.if_nameindex()} == {'lo'}, 'PrivateNetwork=yes is required for SE100 model acceptance.')
        for key in ('JT_OV_MODEL_DIR', 'JT_OV_WHISPER_DIR', 'JT_OV_VISION_DIR'):
            if key in os.environ:
                require(Path(os.environ[key]).is_absolute(), f'{key} must be absolute.')
                env[key] = os.environ[key]
        require('JT_OV_MODEL_DIR' in env, 'JT_OV_MODEL_DIR is required.')
        for name in ('openvino_model.xml', 'openvino_model.bin'):
            path = Path(env['JT_OV_MODEL_DIR']) / name
            require(path.is_file() and path.stat().st_size > 0, f'Missing model file: {name}')
    return env


def wait_ready(server, sock, fingerprint):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        require(server.poll() is None, 'The isolated candidate stopped before acceptance.')
        try:
            info = Browser(sock).json('/api/v1/health', timeout=3)
        except (OSError, RuntimeError):
            time.sleep(.3)
            continue
        require((info.get('mode'), info.get('status'), info.get('package_version'), info.get('code_hash'))
                == ('LOCAL_OV', 'ok', VERSION, fingerprint), 'Unexpected candidate identity.')
        return
    raise RuntimeError('The isolated candidate did not become healthy.')


def stop(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=12)
        except subprocess.TimeoutExpired:
            pass
    # The master, worker and CPU inference subprocess share this private group.
    try:
        os.killpg(server.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    server.wait(timeout=10)


def development(app, env):
    """Exercise the socket clients in-process when the development host cannot bind sockets."""
    from unittest.mock import patch
    import device_acceptance
    sys.path.insert(0, str(app/'app'))
    with patch.dict(os.environ, env, clear=True):
        from main import create_app
        candidate = create_app(testing=True)
        fixture = runpy.run_path(str(ROOT/'verify-reliability-51.py'))
        originals = runpy.run_path(str(ROOT/'verify-original-cases-51.py'))
        product = fixture['product']
        with patch.object(device_acceptance, 'LocalConnection', fixture['isolated_transport'](candidate)):
            owner = product.live_client(None)
            info = owner('/health')
            require((info['status'], info['package_version'], info['code_hash']) ==
                    ('ok', VERSION, env['JT_CODE_HASH']), 'Unexpected development candidate.')
            product.test_flow(owner, product.live_client(None))
            fixture['live'](None)
            originals['live'](None)


def run(app, tmp, offline):
    require((app / 'VERSION').read_text().strip() == VERSION, 'Unexpected candidate version.')
    sock = tmp / 'jt.sock'
    env = environment(tmp, app, offline)
    subprocess.run([PYTHON, '-B', str(app/'app/storage/workspace_guard.py'), 'init',
                    '--data', env['JT_DATA']], cwd=tmp, env=env, check=True, timeout=30)
    if offline:
        development(app, env)
        return
    server = subprocess.Popen([PYTHON, '-B', '-m', 'gunicorn', '--no-control-socket', '--umask', '077',
                              '--workers', '1', '--threads', '4', '--timeout', '240', '--log-level', 'warning',
                              '--graceful-timeout', '8', '--bind', 'unix:'+str(sock), 'main:app'],
                              stdin=subprocess.DEVNULL, cwd=app/'app', env=env, start_new_session=True)
    try:
        wait_ready(server, sock, env['JT_CODE_HASH'])
        def check(label, filename, limit):
            print('SE100_JT_STAGE_' + label + '=CHECKING', flush=True)
            subprocess.run([PYTHON, '-B', str(ROOT/filename), '--application', str(app), '--socket', str(sock)],
                           cwd=tmp, env=env, check=True, timeout=limit)
        check('PRODUCT', 'verify-product-51.py', 120)
        check('RELIABILITY', 'verify-reliability-51.py', 180)
        check('ORIGINAL_CASES', 'verify-original-cases-51.py', 180)
        check('LIVE_REVIEW_QUALITY', 'verify-mixed-51.py', 1450)
        check('QUALITY_GATES', 'verify-gates-51.py', 1000)
        print('SE100_JT_QUALITY_GATES=PASS', flush=True)
        wait_ready(server, sock, env['JT_CODE_HASH'])
    finally:
        stop(server)


def interrupted(signum, _frame):
    raise InterruptedError(f'Candidate acceptance interrupted ({signum})')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--application', type=Path, required=True)
    parser.add_argument('--skip-model', action='store_true', help='Offline development tests only')
    args = parser.parse_args()
    os.umask(0o077)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
    with tempfile.TemporaryDirectory(prefix='jt51-', dir='/tmp') as tmp:
        run(args.application.resolve(strict=True), Path(tmp), args.skip_model)
    print('SE100_JT_STAGED_BUILD=' + ('DEV_ONLY (model skipped)' if args.skip_model else 'PASS'), flush=True)
