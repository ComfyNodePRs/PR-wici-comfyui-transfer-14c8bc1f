"""Single-user, resumable image imports. The original basename is part of identity."""
import hashlib
import json
import os
import re
import stat
import threading
import time
from pathlib import Path
from PIL import Image, UnidentifiedImageError

CHUNK = 1024 * 1024
LIMIT = 512 * CHUNK
FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP", ".bmp": "BMP"}
HEX = re.compile("[a-f0-9]{64}")


def valid_name(name):
    return (isinstance(name, str) and not re.search(r'[\x00-\x1f<>:"/\\|?*]', name)
            and not name.startswith(".") and len(name.encode("utf-8")) <= 255
            and Path(name).suffix.lower() in FORMATS)


def identity(meta):
    if not isinstance(meta, dict) or set(meta) != {"name", "size", "hashes"}:
        raise ValueError("Expected name, size and chunk hashes")
    name, size, hashes = meta["name"], meta["size"], meta["hashes"]
    if not valid_name(name) or type(size) is not int or not 0 < size <= LIMIT:
        raise ValueError("Unsupported filename or image size")
    if (not isinstance(hashes, list) or len(hashes) != (size + CHUNK - 1) // CHUNK
            or any(not isinstance(h, str) or not HEX.fullmatch(h) for h in hashes)):
        raise ValueError("Invalid chunk digests")
    # Never case-fold, trim or normalize the basename. Directories are client-private.
    data = json.dumps([name, size, hashes], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def stored_images(root):
    folder = Path(root) / "wici"
    if folder.is_symlink() or not folder.is_dir():
        return
    for d in folder.iterdir():
        if HEX.fullmatch(d.name) and not d.is_symlink() and d.is_dir():
            for f in d.iterdir():
                if valid_name(f.name) and not f.is_symlink() and f.is_file():
                    yield f"{f.name} [{d.name}]"


def image_path(root, label):
    if not isinstance(label, str):
        raise ValueError("Select a WiCi image")
    match = re.fullmatch(r"(.+) \[([a-f0-9]{64})\]", label)
    if not match or not valid_name(match[1]):
        raise ValueError("Select a WiCi image")
    relative = Path("wici", match[2], match[1])
    full = Path(root).resolve() / relative
    if full.resolve() != full or not full.is_file():
        raise ValueError("Image unavailable. Choose the original file to resume.")
    return relative.as_posix()


def verified_bytes(path, meta):
    """Recover the longest valid prefix after an interrupted or torn write."""
    if not path.exists():
        return 0
    done = 0
    with path.open("rb") as src:
        for expected in meta["hashes"]:
            block = src.read(min(CHUNK, meta["size"] - done))
            if len(block) != min(CHUNK, meta["size"] - done) or hashlib.sha256(block).hexdigest() != expected:
                break
            done += len(block)
    return done


class Uploads:
    def __init__(self, root, state):
        self.folder = Path(root).resolve() / "wici"
        self.stage = Path(state).resolve() / "uploads"
        for directory in (self.folder, self.stage):
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink():
                raise ValueError("Unsafe upload directory")
        self.lock = threading.Lock()
        self.partial_hours = 24
        self.input_hours = 168

    def _target(self, key, name):
        target = self.folder / key / name
        if target.resolve() != target:
            raise ValueError("Unsafe upload path")
        return target

    def _cleanup(self):
        cutoff = time.time() - self.partial_hours * 3600
        for file in self.stage.iterdir():
            if (HEX.fullmatch(file.stem) and file.suffix in (".json", ".part") and
                    file.lstat().st_mtime < cutoff):
                file.unlink()

    def retained(self, key):
        if not HEX.fullmatch(key):
            raise ValueError("Invalid upload ID")
        with self.lock:
            (self.stage / (key + ".local")).touch()

    def expire(self, now):
        # Never evict a Box-only input. Renew leases on every verified re-use.
        with self.lock:
            self._cleanup()
            for receipt in self.stage.glob("*.local"):
                if not HEX.fullmatch(receipt.stem) or receipt.lstat().st_mtime > now - self.input_hours * 3600:
                    continue
                folder = self.folder / receipt.stem
                if folder.is_dir() and not folder.is_symlink():
                    for file in folder.iterdir():
                        if not valid_name(file.name) or file.is_symlink() or not file.is_file():
                            continue
                        with file.open("rb") as stream:
                            hashes = [hashlib.sha256(b).hexdigest() for b in iter(lambda: stream.read(CHUNK), b"")]
                        meta = {"name": file.name, "size": file.stat().st_size, "hashes": hashes}
                        if 0 < meta["size"] <= LIMIT and identity(meta) == receipt.stem:
                            file.unlink()
                    try:
                        folder.rmdir()
                    except OSError:
                        pass
                receipt.unlink(missing_ok=True)

    def begin(self, meta):
        key = identity(meta)
        with self.lock:
            self._cleanup()
            target = self._target(key, meta["name"])
            if target.is_file():
                if target.stat().st_size != meta["size"] or verified_bytes(target, meta) != meta["size"]:
                    raise ValueError("A stored image failed verification")
                return self._done(key, meta, True)
            part = self.stage / (key + ".part")
            if part.is_symlink():
                raise ValueError("Unsafe staging file")
            offset = verified_bytes(part, meta)
            with part.open("ab") as f:
                f.truncate(offset)
            (self.stage / (key + ".json")).write_text(json.dumps(meta), encoding="utf-8")
            if offset == meta["size"]:
                return self._publish(key, meta, part)
            return {"key": key, "offset": offset}

    def append(self, key, offset, data):
        if not HEX.fullmatch(key):
            raise ValueError("Invalid upload ID")
        with self.lock:
            manifest = self.stage / (key + ".json")
            part = self.stage / (key + ".part")
            if not manifest.is_file() or not part.is_file():
                raise FileNotFoundError
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            if identity(meta) != key or not stat.S_ISREG(part.lstat().st_mode):
                raise ValueError("Invalid staged upload")
            if offset != part.stat().st_size or offset % CHUNK or offset >= meta["size"]:
                raise FileExistsError("Recheck upload offset")
            if (len(data) != min(CHUNK, meta["size"] - offset) or
                    hashlib.sha256(data).hexdigest() != meta["hashes"][offset // CHUNK]):
                raise ValueError("Invalid image chunk")
            with part.open("ab") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            manifest.touch()
            end = offset + len(data)
            if end == meta["size"]:
                return self._publish(key, meta, part)
            return {"key": key, "offset": end}

    def _publish(self, key, meta, part):
        try:
            with Image.open(part) as image:
                if (image.format != FORMATS[Path(meta["name"]).suffix.lower()] or
                        image.width * image.height > 89_000_000 or
                        getattr(image, "n_frames", 1) != 1):
                    raise ValueError("Expected a single supported image")
                image.verify()
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError) as err:
            self._discard(key)
            raise ValueError("Invalid or unsupported image") from err
        target = self._target(key, meta["name"])
        target.parent.mkdir(mode=0o700, exist_ok=True)
        os.link(part, target)
        return self._done(key, meta, False)

    def _discard(self, key):
        for suffix in (".json", ".part"):
            (self.stage / (key + suffix)).unlink(missing_ok=True)

    def _done(self, key, meta, reused):
        self._discard(key)
        return {"key": key, "offset": meta["size"], "reused": reused,
                "image": f"{meta['name']} [{key}]"}
