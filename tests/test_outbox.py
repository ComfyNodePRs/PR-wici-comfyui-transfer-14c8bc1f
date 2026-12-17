import tempfile
import unittest
from pathlib import Path
from outbox import Outbox


class TestDelivery(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "output"
        self.root.mkdir()
        self.db = self.root.parent / "queue.db"
        self.q = Outbox(self.root, self.db)
        self.f = self.root / "result.png"
        self.f.write_bytes(b"original")
        self.art = {"filename": self.f.name, "type": "output", "subfolder": ""}
        self.job = {"status": {"completed": True}, "outputs": {"9": {"images": [self.art]}},
                    "prompt": [1, "job", {"9": {"class_type": "WiCiSaveImage"}}]}

    def test_ack_and_restart(self):
        self.q.collect({"job": self.job})
        row, = Outbox(self.root, self.db).pending()
        self.assertFalse(self.q.acknowledge(row["id"], "bad"))
        self.assertEqual(self.q.file(row["id"]), self.f.resolve())
        self.assertTrue(self.q.acknowledge(row["id"], row["sha256"]))
        self.q.collect({"job": self.job})
        self.assertEqual(self.q.pending(), [])
        self.assertTrue(self.f.exists())

    def test_native_node_requires_opt_in(self):
        self.job["prompt"][2]["9"]["class_type"] = "SaveImage"
        self.q.collect({"a": self.job})
        self.assertEqual(self.q.pending(), [])
        self.q.collect({"b": self.job}, True)
        self.assertEqual(len(self.q.pending()), 1)

    def test_ignore_non_outputs(self):
        for i, attrs in enumerate([{"type": "temp"}, {"filename": "unsafe.exe"},
                                   {"subfolder": ".."}, {"filename": "/file.png"}]):
            self.job["outputs"]["9"]["images"] = [dict(self.art, **attrs)]
            self.q.collect({str(i): self.job}, True)
        self.job["outputs"]["9"]["images"] = [self.art]
        self.job["status"]["completed"] = False
        self.q.collect({"failed": self.job}, True)
        self.assertEqual(self.q.pending(), [])

    def test_scoped_collector_rejects_foreign_paths_and_links(self):
        owner = Outbox(self.root, self.db, owner="alice")
        folder = self.root / "wici-client"
        for name in ("alice", "bob"):
            (folder / name).mkdir(parents=True)
            (folder / name / "result.png").write_bytes(name.encode())
        (folder / "alice" / "link.png").symlink_to(folder / "bob" / "result.png")
        self.job["outputs"]["9"]["images"] = [
            dict(self.art, subfolder="wici-client/bob"),
            dict(self.art, subfolder="wici-client/alice", filename="link.png"),
            dict(self.art, subfolder="wici-client/alice"), self.art]
        owner.collect({"job": self.job}, True)
        item, = owner.pending()
        self.assertEqual(owner.file(item["id"]).read_bytes(), b"alice")

    def test_batch_and_dedup(self):
        (self.root / "video.mp4").write_bytes(b"sample")
        self.job["outputs"]["9"]["images"].extend([self.art, dict(self.art, filename="video.mp4")])
        self.q.collect({"job": self.job}, True)
        self.q.collect({"job": self.job}, True)
        self.assertEqual(len(self.q.pending()), 2)

    def test_client_signature_does_not_trust_client_or_bridge_metadata(self):
        import hmac
        from outbox import tag_editor, editor_jobs
        for ticket, expected in [(None, False), ("forged", False),
                                 (hmac.digest(b"secret", b"editor:other", "sha256").hex(), False),
                                 (hmac.digest(b"secret", b"editor:job", "sha256").hex(), True)]:
            data = {"prompt_id": "job", "extra_data": {
                "wici_delivery": "editor", "wici_ticket": ticket, "client_id": "editor"}}
            extra = tag_editor(data, "secret")["extra_data"]
            self.assertNotIn("wici_ticket", extra)
            self.job["prompt"] = self.job["prompt"][:3] + [extra]
            self.assertEqual(bool(dict(editor_jobs({"job": self.job}))), expected)
            self.assertEqual(dict(editor_jobs({"other": self.job})), {})

    def test_cleanup_requires_confirmation_age_ownership_and_unchanged_bytes(self):
        import time
        root = self.root / "wici-client" / "unique"
        root.mkdir(parents=True)
        self.art["subfolder"] = "wici-client/unique"
        target = root / self.f.name
        target.write_bytes(b'editor')
        self.q.collect({"job": self.job})
        row, = self.q.pending()
        future = time.time() + 90000
        self.q.expire(future)
        self.assertTrue(target.exists())
        self.q.acknowledge(row["id"], row["sha256"])
        Outbox(self.root, self.db).collect({"job": self.job})
        self.assertEqual(self.q.pending(), [])
        self.q.expire(time.time())
        self.assertTrue(target.exists())
        self.q.expire(future)
        self.assertFalse(target.exists())
        self.assertTrue(self.f.exists())
        target.write_bytes(b"initial")
        self.q.collect({"other": self.job})
        row, = self.q.pending()
        self.q.acknowledge(row["id"], row["sha256"])
        target.write_bytes(b"changed")
        self.q.expire(future)
        self.assertEqual(target.read_bytes(), b"changed")
