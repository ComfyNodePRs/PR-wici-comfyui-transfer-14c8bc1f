"""Durable transfer metadata for a single, dedicated ComfyUI instance."""
import hashlib
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

MEDIA = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".mp4", ".mkv",
         ".webm", ".mov", ".wav", ".flac", ".mp3", ".ogg", ".m4a", ".opus"}


def artifacts(history, all_outputs):
    if not history["status"]["completed"]:
        return
    graph = history["prompt"][2]
    for node_id, output in history["outputs"].items():
        if not all_outputs and graph.get(str(node_id), {}).get("class_type") != "WiCiSaveImage":
            continue
        for items in output.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or item.get("type") != "output":
                    continue
                name, folder = item.get("filename"), item.get("subfolder", "")
                if not isinstance(name, str) or not isinstance(folder, str):
                    continue
                if Path(name).name != name or Path(name).suffix.lower() not in MEDIA:
                    continue
                yield Path(folder) / name


class Outbox:
    def __init__(self, root, db):
        self.root = Path(root).resolve()
        self.db = db
        self.seen = set()
        with closing(sqlite3.connect(db)) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS pending (
                id TEXT PRIMARY KEY, path TEXT, size INTEGER, sha256 TEXT)""")

    def source(self, relative):
        if relative.is_absolute() or ".." in relative.parts:
            return None
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root) or not path.is_file():
            return None
        return path

    def collect(self, histories, all_outputs=False):
        # Snapshot only references to completed jobs. Never store a prompt or a token.
        self.seen.intersection_update(histories)
        for job, history in histories.items():
            if job in self.seen:
                continue
            try:
                for relative in set(artifacts(history, all_outputs)):
                    path = self.source(relative)
                    if not path:
                        continue
                    with path.open("rb") as stream:
                        sha = hashlib.file_digest(stream, "sha256").hexdigest()
                        size = os.fstat(stream.fileno()).st_size
                    key = hashlib.sha256(f"{job}\0{relative}\0{sha}".encode()).hexdigest()
                    with closing(sqlite3.connect(self.db)) as con, con:
                        con.execute("INSERT OR IGNORE INTO pending VALUES(?,?,?,?)",
                                    (key, str(relative), size, sha))
                self.seen.add(job)
            except (OSError, ValueError, sqlite3.Error):
                logging.exception("WiCi could not index an output, will retry")

    def pending(self, after=0):
        with closing(sqlite3.connect(self.db)) as con:
            rows = con.execute("""SELECT rowid,id,path,size,sha256 FROM pending
                                  WHERE rowid > ? ORDER BY rowid LIMIT 32""", (after,))
            return [dict(cursor=i, id=k, name=Path(p).name, size=s, sha256=h)
                    for i, k, p, s, h in rows]

    def file(self, key):
        with closing(sqlite3.connect(self.db)) as con:
            row = con.execute("SELECT path FROM pending WHERE id=?", (key,)).fetchone()
            return self.source(Path(row[0])) if row else None

    def acknowledge(self, key, sha):
        with closing(sqlite3.connect(self.db)) as con, con:
            return con.execute("DELETE FROM pending WHERE id=? AND sha256=?", (key, sha)).rowcount == 1
