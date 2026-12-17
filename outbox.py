"""Durable transfer metadata for a single paired workspace."""
import hashlib
import hmac
import time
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


def tag_editor(data, secret):
    """Called before enqueue. Only the paired proxy can opt a job into delivery."""
    extra = data.get("extra_data")
    if not isinstance(extra, dict):
        return data
    extra.pop("wici_delivery", None)
    signature = extra.pop("wici_ticket", None)
    job = data.get("prompt_id")
    if isinstance(job, str) and isinstance(signature, str) and signature.isascii():
        expected = hmac.new(secret.encode(), b"editor:" + job.encode(), "sha256").hexdigest()
        if hmac.compare_digest(expected, signature):
            extra["wici_delivery"] = "editor"
    return data


def editor_jobs(histories):
    for job, history in histories.items():
        prompt = history.get("prompt", ())
        if (len(prompt) >= 4 and prompt[1] == job and isinstance(prompt[3], dict)
                and prompt[3].get("wici_delivery") == "editor"):
            yield job, history


class Outbox:
    def __init__(self, root, db, owner=None):
        self.owner = owner
        self.root = Path(root).resolve()
        self.db = db
        self.seen = set()
        with closing(sqlite3.connect(db)) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS pending (
                id TEXT PRIMARY KEY, path TEXT, size INTEGER, sha256 TEXT)""")

            con.execute("""CREATE TABLE IF NOT EXISTS delivered (
                id TEXT PRIMARY KEY, path TEXT, sha256 TEXT, expires INTEGER)""")

    def source(self, relative):
        if relative.is_absolute() or ".." in relative.parts:
            return None
        path = self.root / relative
        if self.owner and (relative.parts[:2] != ("wici-client", self.owner) or path.resolve() != path):
            return None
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
                        con.execute("""INSERT OR IGNORE INTO pending SELECT ?,?,?,?
                                     WHERE NOT EXISTS (SELECT 1 FROM delivered WHERE id=?)""",
                                    (key, str(relative), size, sha, key))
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
            con.execute("""INSERT OR IGNORE INTO delivered
                           SELECT id,path,sha256,? FROM pending WHERE id=? AND sha256=?""",
                        (int(time.time()) + 86400, key, sha))
            return con.execute("DELETE FROM pending WHERE id=? AND sha256=?", (key, sha)).rowcount == 1

    def expire(self, now):
        # Only delete private, immutable editor artifacts after a verified receipt.
        with closing(sqlite3.connect(self.db)) as con, con:
            rows = con.execute("""SELECT id,path,sha256 FROM delivered d WHERE expires<=?
                              AND NOT EXISTS(SELECT 1 FROM pending p WHERE p.path=d.path)
                              AND NOT EXISTS(SELECT 1 FROM delivered r WHERE r.path=d.path AND r.expires>?)
                              LIMIT 64""", (now, now))
            for key, name, sha in rows.fetchall():
                path = self.source(Path(name))
                if name.startswith("wici-client/") and path and not path.is_symlink():
                    if path.resolve() == path and path.stat().st_nlink == 1:
                        with path.open("rb") as stream:
                            if hashlib.file_digest(stream, "sha256").hexdigest() == sha:
                                path.unlink(missing_ok=True)
                con.execute("DELETE FROM delivered WHERE id=?", (key,))
