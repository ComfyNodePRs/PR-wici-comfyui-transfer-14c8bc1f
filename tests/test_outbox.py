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

    def test_batch_and_dedup(self):
        (self.root / "video.mp4").write_bytes(b"sample")
        self.job["outputs"]["9"]["images"].extend([self.art, dict(self.art, filename="video.mp4")])
        self.q.collect({"job": self.job}, True)
        self.q.collect({"job": self.job}, True)
        self.assertEqual(len(self.q.pending()), 2)
