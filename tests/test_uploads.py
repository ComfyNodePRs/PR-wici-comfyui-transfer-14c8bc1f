import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from PIL import Image

from uploads import CHUNK, Uploads, identity, stored_images, image_path


def sample(color="red", size=4, fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format=fmt)
    return buf.getvalue()


def meta(data, name="panda.png"):
    return dict(name=name, size=len(data), hashes=[
        hashlib.sha256(data[i:i+CHUNK]).hexdigest() for i in range(0, len(data), CHUNK)
    ])


class TestImages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "input"
        self.root.mkdir()
        self.state = Path(folder.name)
        self.store = Uploads(self.root, self.state)

    def send(self, data, name):
        result = self.store.begin(meta(data, name))
        if "image" not in result:
            result = self.store.append(result["key"], 0, data)
        return result

    def test_same_name_same_bytes_reuses_after_restart(self):
        a = self.send(sample(), "熊猫 图.png")
        self.assertFalse(a["reused"])
        b = Uploads(self.root, self.state).begin(meta(sample(), "熊猫 图.png"))
        self.assertTrue(b["reused"])
        self.assertEqual(a["image"], b["image"])
        self.assertEqual(list(stored_images(self.root)), [a["image"]])

    def test_distinct_names_case_extensions_unicode_and_versions(self):
        pairs = [(sample(), n) for n in ("a.png", "b.png", "A.png", "a.PNG", "é.png", "e\u0301.png")]
        pairs.append((sample("blue"), "a.png"))
        labels = []
        for data, name in pairs:
            entry = self.send(data, name)
            self.assertFalse(entry["reused"])
            path = self.root / image_path(self.root, entry["image"])
            self.assertEqual(path.name, name)
            self.assertEqual(path.read_bytes(), data)
            labels.append(entry["image"])
        self.assertEqual(len(set(labels)), len(pairs))
        self.assertEqual(sorted(stored_images(self.root)), sorted(labels))

    def test_resume_keeps_only_verified_chunks_and_separates_renames(self):
        data = sample(size=900, fmt="BMP")
        info = meta(data, "test.bmp")
        key = self.store.begin(info)["key"]
        self.store.append(key, 0, data[:CHUNK])
        with (self.store.stage / (key + ".part")).open("ab") as f:
            f.write(b"torn chunk")
        store = Uploads(self.root, self.state)
        self.assertEqual(store.begin(meta(data, "other.bmp"))["offset"], 0)
        self.assertEqual(store.begin(info)["offset"], CHUNK)
        self.assertEqual(list(stored_images(self.root)), [])
        for pos in range(CHUNK, len(data), CHUNK):
            done = store.append(key, pos, data[pos:pos+CHUNK])
        self.assertEqual((self.root / image_path(self.root, done["image"])).read_bytes(), data)

    def test_wrong_offset_and_corrupt_chunk(self):
        data = sample()
        key = self.store.begin(meta(data))["key"]
        with self.assertRaises(FileExistsError):
            self.store.append(key, 1, data)
        with self.assertRaises(ValueError):
            self.store.append(key, 0, b"x" * len(data))
        self.assertEqual(self.store.begin(meta(data))["offset"], 0)

    def test_bad_paths_and_non_images(self):
        for name in ("../foo.png", r"C:\foo.png", "/file.jpg", ".png", "bad\x00.png", "file.exe"):
            with self.assertRaises(ValueError):
                self.store.begin(meta(sample(), name))
        with self.assertRaises(ValueError):
            self.send(b"fake image", "bad.png")
        self.assertEqual(list(stored_images(self.root)), [])
        with self.assertRaises(ValueError):
            image_path(self.root, "../file.png [" + "0" * 64 + "]")

    def test_bad_manifest_and_overflow(self):
        for patch in ({"size": 0}, {"size": 513 * CHUNK}, {"hashes": []}, {"hashes": ["x"*64]}, {"size": True}):
            with self.assertRaises(ValueError):
                identity({**meta(sample()), **patch})

    def test_stale_partial_cleanup_preserves_completed_images(self):
        finished = self.send(sample(), "done.png")
        self.store.begin(meta(sample(), "pending.png"))
        for f in self.store.stage.iterdir():
            os.utime(f, (0, 0))
        self.store.begin(meta(sample(), "done.png"))
        self.assertEqual(list(self.store.stage.iterdir()), [])
        self.assertTrue((self.root / image_path(self.root, finished["image"])).is_file())

    def test_eviction_only_after_local_copy_and_inactivity(self):
        import time
        a = self.send(sample(), "local.png")
        b = self.send(sample(), "box-only.png")
        self.store.retained(a["key"])
        self.store.expire(time.time() + 6 * 86400)
        self.assertEqual(len(list(stored_images(self.root))), 2)
        self.store.expire(time.time() + 8 * 86400)
        self.assertEqual(list(stored_images(self.root)), [b["image"]])
