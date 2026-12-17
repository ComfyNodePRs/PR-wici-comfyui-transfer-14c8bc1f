"""Restricted paired Box command. Run as the unprivileged service user."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

VERSION = '0.49.0'
COMMIT = '81ede5430d11d1b4020e8bf0d84fbf990896696e'
DIGEST = '0ac4575f58f26ae2243329e38cc03bb96fbbbe27e3ad7c8e51a5ba2ead459aba'
SERVICE = 'wici-comfy.service'
JOB = 'wici-comfy-install.service'
PORT = 8189
ROOT = Path.home() / 'wici-fusion'
DEPLOY = Path(__file__).resolve().parent
UNIT = Path.home() / '.config/systemd/user' / SERVICE
START = 'systemctl --user start --no-block ' + SERVICE
INSTALLED, MISSING, INSTALLING, FAILED, UNKNOWN = range(40, 45)


def prop(unit, key):
    return subprocess.check_output(
        ['systemctl', '--user', 'show', unit, '--property=' + key, '--value'],
        text=True, timeout=8).strip()


def status(worker=False):
    if not worker and prop(JOB, 'ActiveState') in ('active', 'activating', 'deactivating'):
        return INSTALLING
    load = prop(SERVICE, 'LoadState')
    app = ROOT / 'app'
    if load == 'loaded' and (app / 'main.py').is_file():
        return INSTALLED
    if load != 'not-found' or os.path.lexists(app) or os.path.lexists(UNIT):
        return UNKNOWN
    with socket.socket() as probe:
        try:
            probe.bind(('127.0.0.1', PORT))
        except OSError:
            return UNKNOWN
    helpers = ROOT / 'runtime/voice-lab'
    if not all((helpers / name).is_file() for name in (
            'start-box-comfy.sh', 'managed_comfy.py', 'comfy_cpu_stats.py',
            'scheduler_env.sh', 'app_backend.py', 'request_control.py')):
        return UNKNOWN
    if not (DEPLOY / SERVICE).is_file() or not (ROOT / 'transfer/receiver.key').is_file():
        return UNKNOWN
    return FAILED if (ROOT / '.install-failed').exists() else MISSING


def dispatch(command):
    # Serialize the short check-and-submit operation across SSH sessions.
    # The background installer and service each have a single fixed unit.
    with (ROOT / '.comfy-control.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return dispatch_locked(command)


def dispatch_locked(command):
    if command == START:
        if status() != INSTALLED:
            return UNKNOWN
        active = prop(SERVICE, 'ActiveState')
        if active in ('active', 'activating', 'reloading'):
            return 0
        if active not in ('inactive', 'failed'):
            return UNKNOWN
        # A different listener must not cause a second GPU process to start.
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1', PORT))
            except OSError:
                return UNKNOWN
        return subprocess.call(START.split(), timeout=10)
    match = re.fullmatch(r'wici-comfy (status|install) ([0-9.]+) ([a-f0-9]{32})', command)
    if not match or match[2] != VERSION:
        return UNKNOWN
    identity = (ROOT / 'transfer/instance.env').read_text().strip()
    if identity != 'WICI_TRANSFER_INSTANCE=' + match[3]:
        return UNKNOWN
    state = status()
    if match[1] == 'status' or state not in (MISSING, FAILED):
        return state
    # A unique transient unit prevents duplicate installs and survives SSH exit.
    subprocess.run(['systemd-run', '--user', '--quiet', '--collect', '--unit=' + JOB,
                    '--property=RuntimeMaxSec=1h', '--property=UMask=0077',
                    '/usr/bin/python3.12', '-I', str(Path(__file__).resolve()), '--worker'],
                   check=True, timeout=10)
    return INSTALLING


def source(stage):
    archive = ROOT / 'packages' / ('comfyui-' + VERSION + '.tar.gz')
    if not archive.is_file():
        archive = stage / 'source.tar.gz'
        url = 'https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/' + COMMIT
        with urllib.request.urlopen(url, timeout=90) as response, archive.open('xb') as out:
            shutil.copyfileobj(response, out)
    with archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != DIGEST:
            raise ValueError('Unexpected ComfyUI archive digest')
    with tarfile.open(archive) as bundle:
        bundle.extractall(stage, filter='data')
    app = stage / ('ComfyUI-' + COMMIT)
    if not (app / 'main.py').is_file():
        raise ValueError('Missing ComfyUI entry point')
    return app


def dependencies(app, venv):
    # Keep absolute entry point paths stable across atomic publication.
    subprocess.run(['/usr/bin/python3.12', '-I', '-m', 'venv', venv], check=True)
    python = venv / 'bin/python'
    pip = [python, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check']
    wheels = ROOT / 'packages/wheels'
    indexes = ['--no-index', '--find-links', wheels] if wheels.is_dir() else []
    subprocess.run([*pip, 'install', '--only-binary=:all:', *indexes, 'torch==2.14.1',
                    'torchvision==0.29.1', '-r', app / 'requirements.txt'], check=True)
    subprocess.run([*pip, 'check'], check=True)
    subprocess.run([python, '-I', '-c', 'import torch, torchvision, comfyui_frontend_package; '
                    'assert torch.version.cuda is not None'], check=True)
    (app / '.venv').symlink_to(venv)


def configure(app):
    node = app / 'custom_nodes/ComfyUI-WiCi-Transfer'
    node.mkdir()
    for name in ('__init__.py', 'outbox.py', 'uploads.py', 'upload_api.py'):
        shutil.copyfile(DEPLOY.parent / name, node / name)
    shutil.copytree(DEPLOY.parent / 'web', node / 'web')
    samsung = ROOT / 'packages/samsung_ad_nodes.py'
    if samsung.is_file():
        shutil.copyfile(samsung, node.parent / samsung.name)
    # A provisioned model library uses the native ComfyUI category layout.
    models = ROOT / 'models'
    if models.is_dir():
        for category in models.iterdir():
            target = app / 'models' / category.name
            if target.is_dir() and category.is_dir():
                for item in category.iterdir():
                    if not item.name.startswith('put_'):
                        (target / item.name).symlink_to(item.resolve(strict=True))
    for folder in ('input', 'output', 'temp', 'user'):
        (ROOT / 'workspace' / folder).mkdir(parents=True, exist_ok=True)


def install():
    if status(worker=True) not in (MISSING, FAILED):
        raise RuntimeError('Cannot replace existing service or workspace')
    marker = ROOT / '.install-failed'
    marker.touch()
    venv = Path(tempfile.mkdtemp(prefix='.venv-comfy-', dir=ROOT))
    app = ROOT / 'app'
    published = linked = False
    try:
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            candidate = source(Path(temp))
            configure(candidate)
            dependencies(candidate, venv)
            UNIT.parent.mkdir(parents=True, exist_ok=True)
            if status(worker=True) != FAILED:
                raise RuntimeError('Service state changed during installation')
            candidate.rename(app)
            published = True
            UNIT.symlink_to(DEPLOY / SERVICE)
            linked = True
            subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
            if status(worker=True) != INSTALLED:
                raise RuntimeError('Service registration failed')
            marker.unlink()
    except BaseException:
        if linked:
            UNIT.unlink()
            subprocess.run(['systemctl', '--user', 'daemon-reload'])
        if published:
            shutil.rmtree(app)
        if venv.is_dir():
            shutil.rmtree(venv)
        raise


if __name__ == '__main__':
    os.umask(0o077)
    if sys.argv[1:] == ['--worker']:
        install()
    else:
        try:
            sys.exit(dispatch(os.environ.get('SSH_ORIGINAL_COMMAND', '')))
        except (OSError, subprocess.SubprocessError):
            sys.exit(UNKNOWN)
