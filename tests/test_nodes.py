"""Exercise the public WiCi nodes with a temporary input tree and stub ComfyUI host."""

import importlib.util
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from uploads import Uploads


class HostLoad:
    def load_image(self, image):
        return image


class HostSave:
    pass


class TransferNodes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.inputs = Path(temporary.name) / "input"
        self.inputs.mkdir()
        self.store = Uploads(self.inputs, Path(temporary.name))
        source = Path(__file__).resolve().parents[1] / "__init__.py"
        spec = importlib.util.spec_from_file_location("_transfer_under_test", source)
        plugin = importlib.util.module_from_spec(spec)
        host = {
            spec.name: plugin,
            "folder_paths": SimpleNamespace(
                get_input_directory=lambda: str(self.inputs)
            ),
            "nodes": SimpleNamespace(LoadImage=HostLoad, SaveImage=HostSave),
            "server": SimpleNamespace(PromptServer=object),
        }
        # Import without enabling the real HTTP service or reading a receiver key.
        with (
            patch.dict(sys.modules, host),
            patch.dict(os.environ, WICI_TRANSFER_STATE="", WICI_ISOLATED_EDITOR="0"),
            patch("logging.warning"),
        ):
            spec.loader.exec_module(plugin)
        self.plugin = plugin
        self.loader = plugin.NODE_CLASS_MAPPINGS["WiCiLoadImage"]

    def send(self, name, color="red"):
        import hashlib

        buffer = io.BytesIO()
        Image.new("RGB", (3, 3), color).save(buffer, "PNG")
        raw = buffer.getvalue()
        start = self.store.begin(
            {
                "name": name,
                "size": len(raw),
                "hashes": [hashlib.sha256(raw).hexdigest()],
            }
        )
        if "image" in start:
            return start["image"]
        return self.store.append(start["key"], 0, raw)["image"]

    def test_registration_and_host_delegation(self):
        for name, label, base in (
            ("WiCiLoadImage", "WiCi Load Image", HostLoad),
            ("WiCiSaveImage", "WiCi Save to Windows", HostSave),
        ):
            node = self.plugin.NODE_CLASS_MAPPINGS[name]
            self.assertTrue(issubclass(node, base))
            self.assertEqual(node.CATEGORY, "WiCi")
            self.assertEqual(self.plugin.NODE_DISPLAY_NAME_MAPPINGS[name], label)

    def test_filename_and_content_both_participate_in_cache_identity(self):
        labels = [self.send("a.png"), self.send("b.png"), self.send("a.png", "blue")]
        self.assertEqual(self.send("a.png"), labels[0])
        self.assertEqual(len({self.loader.IS_CHANGED(label) for label in labels}), 3)
        self.assertEqual(
            self.loader.INPUT_TYPES()["required"]["image"][0], sorted(labels)
        )
        for label in labels:
            self.assertIs(self.loader.VALIDATE_INPUTS(label), True)
            relative = self.loader().load_image(label)
            name, digest = label.rsplit(" [", 1)
            self.assertEqual(relative, f"wici/{digest.removesuffix(']')}/{name}")
            self.assertTrue((self.inputs / relative).is_file())

    def test_missing_or_unlisted_input_cannot_be_loaded(self):
        label = self.send("deleted.png")
        (self.inputs / self.loader().load_image(label)).unlink()
        self.assertEqual(self.loader.INPUT_TYPES()["required"]["image"][0], [""])
        for invalid in (label, "../deleted.png", "deleted.png"):
            self.assertIsInstance(self.loader.VALIDATE_INPUTS(invalid), str)
            with self.assertRaises(ValueError):
                self.loader().load_image(invalid)
