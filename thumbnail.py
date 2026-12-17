"""Create in-memory thumbnails for completed image outputs only."""
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps


def thumbnail(outputs, source):
    for node in reversed(list(outputs.values())):
        for entry in node.get("images", []):
            if not isinstance(entry, dict) or entry.get("type") != "output":
                continue
            name, folder = entry.get("filename"), entry.get("subfolder", "")
            if not isinstance(name, str) or not isinstance(folder, str):
                continue
            if Path(name).name != name or Path(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                continue
            path = source(Path(folder) / name)
            if path is None:
                continue
            try:
                with Image.open(path) as image:
                    if image.width * image.height > 32_000_000:
                        continue
                    image.thumbnail((320, 320))
                    buffer = BytesIO()
                    ImageOps.exif_transpose(image).save(buffer, "WEBP", quality=78)
                    return buffer.getvalue()
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
    return None
