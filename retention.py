"""Per-pairing disk policy. No credentials, prompts or filenames in status."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import json
import logging
import os
import shutil
import time

from aiohttp import web

MIB = 1024 * 1024
DEFAULTS = dict(reserveMiB=2048, quotaMiB=0, outputHours=24, inputHours=168,
                partialHours=24, offlineHours=72)


def usage(folder):
    if not folder.exists():
        return 0
    if folder.resolve() != folder:
        raise ValueError('Unexpected link in workspace')
    total = 0
    for directory, _, files in os.walk(folder):
        for name in files:
            path = Path(directory) / name
            try:
                if not path.is_symlink() and path.is_file():
                    total += path.stat().st_size
            except FileNotFoundError:
                continue
    return total


class Storage:
    def __init__(self, state, outbox, uploads, prompts):
        self.state = state
        self.outbox = outbox
        self.uploads = uploads
        self.prompts = prompts
        self.lock = asyncio.Lock()
        self.unresolved = 0
        self.failed = False
        self.next_scan = self.next_cleanup = 0
        self.last_offline = False
        self.gate = state.parents[2] / '.maintenance' if outbox.owner else None
        self.policy = DEFAULTS.copy()
        self.configure()

    def configure(self):
        path = self.state / 'retention.json'
        data = json.loads(path.read_text()) if path.is_file() else {}
        if not isinstance(data, dict) or data.keys() - DEFAULTS.keys():
            raise ValueError('Invalid retention fields')
        for key, value in data.items():
            high = 2**30 if key.endswith('MiB') else 8760
            if type(value) is not int or not (0 if key == 'quotaMiB' else 1) <= value <= high:
                raise ValueError('Invalid retention value for ' + key)
        self.policy = DEFAULTS | data
        self.outbox.output_hours = self.policy['outputHours']
        self.uploads.partial_hours = self.policy['partialHours']
        self.uploads.input_hours = self.policy['inputHours']

    def free(self):
        return min(shutil.disk_usage(p).free for p in
                   (self.outbox.root, self.state, self.uploads.folder))

    def sizes(self):
        output = self.outbox.root / 'wici-client'
        if self.outbox.owner:
            output /= self.outbox.owner
        return dict(inputBytes=usage(self.uploads.folder), outputBytes=usage(output),
                    stagingBytes=usage(self.uploads.stage))

    def pressure(self, incoming=0, sizes=None):
        if self.free() < self.policy['reserveMiB'] * MIB + incoming:
            return True
        quota = self.policy['quotaMiB'] * MIB
        return bool(quota and sum((sizes or self.sizes()).values()) + incoming >= quota)

    def status(self):
        sizes = self.sizes()
        summary = self.outbox.summary()
        return dict(**summary, **sizes, freeBytes=self.free(), **self.policy,
                    lowSpace=self.pressure(sizes=sizes), registrationFailed=self.failed,
                    unresolved=self.unresolved,
                    overdue=summary['oldestSeconds'] >= self.policy['offlineHours'] * 3600)

    def reclaim(self, now, incoming=0):
        if not self.prompts.get_tasks_remaining() and self.pressure(incoming):
            # Never evict a pending result or shorten the input lease under pressure.
            self.outbox.expire(now, pressure=True)
        return not self.pressure(incoming)

    @asynccontextmanager
    async def admit(self, incoming=0):
        async with self.lock:
            if self.gate and self.gate.exists():
                raise web.HTTPServiceUnavailable()
            if not await asyncio.to_thread(self.reclaim, int(time.time()), incoming):
                raise web.HTTPInsufficientStorage(content_type='application/json', text=json.dumps({
                    'error': {'type': 'storage_full', 'message':
                              'Box storage is low. Reconnect Windows to save pending results or free space on the Box.'},
                    'node_errors': {}}))
            yield

    def sweep(self, now, drain):
        if drain or now >= self.next_scan:
            self.unresolved = self.outbox.reconcile()
            self.next_scan = now + 60
        if now >= self.next_cleanup:
            self.outbox.expire(now)
            self.uploads.expire(now)
            self.reclaim(now)
            self.next_cleanup = now + 600
        overdue = self.outbox.summary()['oldestSeconds'] >= self.policy['offlineHours'] * 3600
        if overdue and not self.last_offline:
            logging.warning('WiCi delivery overdue. Reconnect the paired Windows receiver.')
        self.last_offline = overdue

    async def poll(self, histories, all_outputs, token, idle):
        try:
            await asyncio.to_thread(self.outbox.collect, histories, all_outputs)
            if idle and (self.outbox.owner or all_outputs):
                async with self.lock:
                    if self.prompts.get_tasks_remaining():
                        return
                    await asyncio.to_thread(self.sweep, int(time.time()), bool(token))
                    if token and not self.unresolved and not self.prompts.get_tasks_remaining():
                        if self.gate.is_file() and self.gate.read_text() == token:
                            tmp = self.state / 'drained.tmp'
                            tmp.write_text(token)
                            tmp.replace(self.state / 'drained')
            self.failed = False
        except Exception:
            self.failed = True
            raise
