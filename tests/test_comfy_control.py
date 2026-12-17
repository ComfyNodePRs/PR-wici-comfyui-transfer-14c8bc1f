import sys
import concurrent.futures
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy'))
import comfy_control as control


class ControlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        self.unit = root / 'units' / control.SERVICE
        for path in ('transfer', 'runtime/voice-lab'):
            (root / path).mkdir(parents=True)
        for name in ('start-box-comfy.sh', 'managed_comfy.py', 'app_backend.py',
                     'request_control.py', 'scheduler_env.sh', 'comfy_cpu_stats.py'):
            (root / 'runtime/voice-lab' / name).touch()
        (root / 'transfer/receiver.key').touch()
        self.identity = 'c' * 32
        (root / 'transfer/instance.env').write_text('WICI_TRANSFER_INSTANCE=' + self.identity)
        self.request = 'wici-comfy install 0.49.0 ' + self.identity
        self.busy = False

        def prop(unit, key):
            if key == 'ActiveState':
                return 'active' if self.busy else 'inactive'
            return 'loaded' if self.unit.is_symlink() else 'not-found'

        config = patch.multiple(control, ROOT=root, UNIT=self.unit, PORT=0, prop=prop)
        config.start()
        self.addCleanup(config.stop)

    def test_only_exact_commands_match(self):
        with patch.object(control.subprocess, 'run') as run:
            for cmd in ('', '--worker', self.request + '; ls', self.request.replace('49', '48'),
                        self.request[:-1] + 'a', 'wici-comfy install latest'):
                self.assertEqual(control.dispatch(cmd), control.UNKNOWN)
            self.assertEqual(control.dispatch(self.request.replace('install', 'status')), control.MISSING)
            run.assert_not_called()
            self.assertEqual(control.dispatch(self.request), control.INSTALLING)
            self.busy = True
            self.assertEqual(control.dispatch(self.request), control.INSTALLING)
            run.assert_called_once()
            self.assertIn('--worker', run.call_args.args[0])

    def test_parallel_start_requests_share_one_activating_service(self):
        state = 'inactive'

        def start(command, **kwargs):
            nonlocal state
            self.assertEqual(command, control.START.split())
            time.sleep(0.01)
            state = 'activating'
            return 0

        with patch.object(control, 'status', return_value=control.INSTALLED), \
                patch.object(control, 'prop', side_effect=lambda *_: state), \
                patch.object(control.subprocess, 'call', side_effect=start) as invoke:
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                self.assertEqual(list(pool.map(control.dispatch, [control.START]*16)), [0]*16)
            state = 'active'
            self.assertEqual(control.dispatch(control.START), 0)
            invoke.assert_called_once()
            state = 'deactivating'
            self.assertEqual(control.dispatch(control.START), control.UNKNOWN)

    def test_parallel_installs_submit_one_job(self):
        def submit(*args, **kwargs):
            time.sleep(0.01)
            self.busy = True

        with patch.object(control.subprocess, 'run', side_effect=submit) as run:
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                self.assertEqual(list(pool.map(control.dispatch, [self.request]*16)), [control.INSTALLING]*16)
            run.assert_called_once()

    def test_conflict_and_incomplete_pairing_fail_closed(self):
        app = self.root / 'app'
        app.mkdir()
        self.assertEqual(control.dispatch(self.request), control.UNKNOWN)
        app.rmdir()
        (self.root / 'transfer/receiver.key').unlink()
        self.assertEqual(control.dispatch(self.request), control.UNKNOWN)

    def test_reject_corrupt_archive(self):
        packages = self.root / 'packages'
        packages.mkdir()
        (packages / 'comfyui-0.49.0.tar.gz').write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'digest'):
            control.install()
        self.assertEqual(control.status(), control.FAILED)
        self.assertFalse((self.root / 'app').exists())

    def test_rollback_retry_and_preserve_stopped_installation(self):
        def source(stage):
            (stage / 'app/custom_nodes').mkdir(parents=True)
            (stage / 'app/main.py').touch()
            return stage / 'app'

        def dependencies(app, venv):
            (app / '.venv').symlink_to(venv)

        with patch.object(control, 'source', source), patch.object(control, 'dependencies', dependencies), \
                patch.object(control.subprocess, 'run') as run:
            run.side_effect = [RuntimeError('reload'), None]
            with self.assertRaisesRegex(RuntimeError, 'reload'):
                control.install()
            self.assertFalse(self.unit.is_symlink())
            self.assertFalse((self.root / 'app').exists())
            self.assertEqual(control.status(), control.FAILED)
            run.side_effect = None
            control.install()
            self.assertEqual(control.dispatch(self.request), control.INSTALLED)
            self.assertTrue((self.root / 'app/custom_nodes/ComfyUI-WiCi-Transfer/web').is_dir())
            with self.assertRaises(RuntimeError):
                control.install()
