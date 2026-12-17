from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from PIL import Image
from outbox import Outbox
from thumbnail import thumbnail


class TestThumbnail(unittest.TestCase):
    def test_bounded_preview_without_sidecars_or_source_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "output"
            root.mkdir()
            source = Outbox(root, Path(tmp) / "queue.sqlite3").source
            file = root / "frame.png"
            Image.new("RGB", (768, 512), "orange").save(file)
            original = file.read_bytes()
            outputs = {"1": {"images": [{"type": "output", "filename": file.name}]}}
            data = thumbnail(outputs, source)
            with Image.open(BytesIO(data)) as img:
                self.assertEqual(img.format, "WEBP")
                self.assertEqual(img.size, (320, 213))
            self.assertEqual(list(root.iterdir()), [file])
            self.assertEqual(original, file.read_bytes())

    def test_no_input_temp_or_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "output"
            root.mkdir()
            source = Outbox(root, Path(tmp) / "queue.sqlite3").source
            Image.new("RGB", (8, 8)).save(root / "test.png")
            Image.new("RGB", (8, 8)).save(Path(tmp) / "test.png")
            for kind, folder in [("temp", ""), ("input", ""), ("output", "..")]:
                outputs = {"1": {"images": [{"type": kind, "filename": "test.png", "subfolder": folder}]}}
                self.assertIsNone(thumbnail(outputs, source))
