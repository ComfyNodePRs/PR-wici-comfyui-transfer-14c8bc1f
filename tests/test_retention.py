import json
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from aiohttp import web

from outbox import Outbox
from retention import Storage
from uploads import Uploads


class StorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.owner = 'a' * 32
        self.state = root / 'transfer' / 'clients' / self.owner
        self.state.mkdir(parents=True)
        (self.state / "input").mkdir()
        self.folder = root / 'output' / 'wici-client' / self.owner / uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.file = self.folder / 'fixture_00001_.png'
        Image.new('RGB', (12, 12)).save(self.file)
        self.busy = False
        self.storage = self.restart()
        self.gate = root / '.maintenance'
        self.gate.write_text('test')
        self.marker = self.state / 'drained'

    def restart(self):
        self.queue = Outbox(self.folder.parents[2], self.state/'queue.db', self.owner)
        return Storage(self.state, self.queue, Uploads(self.state/'input', self.state),
                       SimpleNamespace(get_tasks_remaining=lambda: self.busy))

    async def test_drain_is_withheld_on_error_and_retried(self):
        history = {'job': {'prompt': [None, None, {}], 'status': {'completed': True}, 'outputs': {
            '1': {'images': [{'type':'output', 'subfolder': str(self.folder.relative_to(self.queue.root)),
                               'filename': self.file.name}]}}}}
        with patch('outbox.hashlib.file_digest', side_effect=OSError('read error')):
            with self.assertRaises(OSError):
                await self.storage.poll(history, True, 'test', True)
        self.assertFalse(self.marker.exists())
        self.assertTrue(self.storage.status()['registrationFailed'])
        await self.storage.poll(history, True, 'test', True)
        self.assertEqual(self.marker.read_text(), 'test')
        self.assertEqual(self.storage.status()['pending'], 1)
        self.assertFalse(self.storage.status()['registrationFailed'])

    async def test_recover_only_complete_owned_output_once(self):
        sibling = self.folder.parents[1] / ('b'*32) / self.folder.name
        sibling.mkdir(parents=True)
        (sibling/'private.png').write_bytes(self.file.read_bytes())
        (self.folder/'linked.png').symlink_to(sibling/'private.png')
        broken = self.folder/'broken.png'
        broken.write_bytes(self.file.read_bytes()[:20])
        await self.storage.poll({}, True, 'test', True)
        self.assertEqual(self.storage.status()['unresolved'], 1)
        self.assertFalse(self.marker.exists())
        broken.unlink()
        storage = self.restart()
        await storage.poll({}, True, 'test', True)
        row, = self.queue.pending()
        self.assertEqual(row['name'], self.file.name)
        self.assertTrue(self.queue.acknowledge(row['id'], row['sha256']))
        await self.restart().poll({}, True, 'test', True)
        self.assertFalse(self.queue.pending())
        self.assertTrue((sibling/'private.png').exists())

    async def test_disk_reserve_and_overdue_pending_survive_pressure(self):
        self.gate.unlink()
        self.queue.reconcile()
        with sqlite3.connect(self.queue.db) as db:
            db.execute('UPDATE pending SET queued=1')
        self.assertTrue(self.storage.status()['overdue'])
        with patch.object(self.storage, 'free', return_value=1):
            with self.assertRaises(web.HTTPInsufficientStorage):
                async with self.storage.admit():
                    self.fail('admitted while full')
            self.assertTrue(self.file.exists())
            row, = self.queue.pending()
            self.queue.acknowledge(row['id'], row['sha256'])
            self.busy = True
            self.assertFalse(self.storage.reclaim(time.time()))
            self.assertTrue(self.file.exists())
            self.busy = False
            self.storage.reclaim(time.time())
            self.assertFalse(self.file.exists())

    async def test_config_and_modified_results(self):
        config = self.state/'retention.json'
        config.write_text(json.dumps({'quotaMiB':1, 'outputHours':2, 'inputHours':8, 'partialHours':1}))
        store = self.restart()
        self.assertTrue(store.pressure(1024*1024))
        self.assertEqual(store.uploads.input_hours, 8)
        self.queue.reconcile()
        item, = self.queue.pending()
        self.queue.acknowledge(item['id'], item['sha256'])
        self.queue.expire(time.time()+3700)
        self.assertTrue(self.file.exists())
        Image.new('RGB', (15, 15)).save(self.file)
        self.queue.expire(time.time()+7300)
        self.assertTrue(self.file.exists())
        self.restart()
        self.queue.reconcile()
        self.assertFalse(self.queue.pending())
        for value in [-2, 0, True, '1', 100000]:
            config.write_text(json.dumps({'outputHours': value}))
            with self.assertRaises(ValueError):
                self.restart()
