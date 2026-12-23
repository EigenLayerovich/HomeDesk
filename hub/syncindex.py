"""
HomeDesk hub: the index behind the synced folder.

The hub does not keep a copy of anyone's files. It remembers, for every path,
the current version (hash, size, revision) and which computers hold it, and
decides whether a proposed change is accepted:

* Every accepted change gets a new, globally increasing revision number.
* A computer proposes a change together with the revision it was based on. If
  someone else changed the file in the meantime the proposal is refused, and
  the computer keeps both versions (see agent/filesync.py). Nothing is lost.
* Deletions are remembered ("tombstones") so that a computer that was offline
  learns about them.

SQLite with full synchronous commits: a change is only acknowledged once it is
safely on disk.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path

INTERNAL = ".homedesk"          # the agents' private folder inside the synced folder
HASH_RE = re.compile(r"[0-9a-f]{64}")


def valid_path(path) -> bool:
    """A clean relative path with forward slashes that cannot leave the synced folder."""
    if not isinstance(path, str) or not path or len(path) > 2000 or "\0" in path:
        return False
    if unicodedata.normalize("NFC", path) != path:
        return False
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return parts[0].casefold() != INTERNAL


def fold(path: str) -> str:
    """Windows and macOS treat Report.txt and report.txt as the same file."""
    return unicodedata.normalize("NFC", path.casefold())


class SyncIndex:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS entries(
                path TEXT PRIMARY KEY, fold TEXT, rev INTEGER, hash TEXT, size INTEGER,
                mtime REAL, deleted INTEGER, origin TEXT, at REAL);
            CREATE INDEX IF NOT EXISTS entries_fold ON entries(fold);
            CREATE TABLE IF NOT EXISTS holders(path TEXT, dev TEXT, PRIMARY KEY(path, dev));
        """)
        # The epoch identifies this index. If it is ever recreated, agents notice and merge
        # from scratch instead of mistaking missing entries for deletions.
        self.epoch = self._meta("epoch") or self._set_meta("epoch", secrets.token_hex(8))
        self.seq = int(self._meta("seq") or 0)

    def close(self):
        self.db.close()

    def _meta(self, k):
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
        return v

    @staticmethod
    def _entry(row) -> dict:
        path, rev, h, size, mtime, deleted, origin, at = row
        return {"path": path, "rev": rev, "hash": h, "size": size, "mtime": mtime,
                "deleted": bool(deleted), "origin": origin, "at": at}

    COLS = "path, rev, hash, size, mtime, deleted, origin, at"

    def get(self, path: str) -> dict | None:
        row = self.db.execute(f"SELECT {self.COLS} FROM entries WHERE path=?", (path,)).fetchone()
        return self._entry(row) if row else None

    def all(self) -> list[dict]:
        return [self._entry(r) for r in self.db.execute(f"SELECT {self.COLS} FROM entries")]

    def totals(self) -> tuple[int, int]:
        n, size = self.db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM entries WHERE deleted=0").fetchone()
        return n, size

    # -- changes ----------------------------------------------------------- #
    def put_many(self, dev: str, items: list) -> tuple[list[dict], list[tuple[str, dict]]]:
        """Apply proposals in order, in one transaction.

        Returns (results, changes): one result per item for the proposer, and the
        accepted ("added"|"updated"|"deleted", entry) changes to tell everyone else about.
        """
        results, changes = [], []
        seq_before = self.seq
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for item in items:
                res, change = self._put(dev, item)
                results.append(res)
                if change:
                    changes.append(change)
            if self.seq != seq_before:
                self._set_meta("seq", self.seq)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            self.seq = seq_before
            raise
        return results, changes

    def _put(self, dev: str, item: dict):
        path = item.get("path")
        if not valid_path(path):
            return {"path": path, "ok": False, "error": "this name can't be synced"}, None
        base = int(item.get("base") or 0)
        cur = self.get(path)
        cur_rev = cur["rev"] if cur else 0

        if item.get("deleted"):
            if cur is None or cur["deleted"]:
                return {"path": path, "ok": True, "entry": cur}, None
            if base != cur_rev:
                return {"path": path, "ok": False, "entry": cur}, None
            entry = self._store(path, None, 0, time.time(), True, dev)
            return {"path": path, "ok": True, "entry": entry}, ("deleted", entry)

        h, size = item.get("hash"), item.get("size")
        if not isinstance(h, str) or not HASH_RE.fullmatch(h) or not isinstance(size, int) or size < 0:
            return {"path": path, "ok": False, "error": "bad request"}, None
        if cur and not cur["deleted"] and cur["hash"] == h:      # same content already known
            self.add_holder(path, dev)
            return {"path": path, "ok": True, "entry": cur}, None
        if base != cur_rev:
            return {"path": path, "ok": False, "entry": cur}, None
        clash = self.db.execute("SELECT path FROM entries WHERE fold=? AND path<>? AND deleted=0",
                                (fold(path), path)).fetchone()
        if clash:
            return {"path": path, "ok": False, "case": clash[0]}, None
        entry = self._store(path, h, size, float(item.get("mtime") or 0), False, dev)
        return ({"path": path, "ok": True, "entry": entry},
                ("updated" if cur and not cur["deleted"] else "added", entry))

    def _store(self, path, h, size, mtime, deleted, dev) -> dict:
        self.seq += 1
        self.db.execute("INSERT OR REPLACE INTO entries(path, fold, rev, hash, size, mtime, deleted, origin, at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (path, fold(path), self.seq, h, size, mtime, int(deleted), dev, time.time()))
        self.db.execute("DELETE FROM holders WHERE path=?", (path,))
        if not deleted:
            self.add_holder(path, dev)
        return self.get(path)

    # -- who has the current version of a file ------------------------------ #
    def add_holder(self, path: str, dev: str):
        self.db.execute("INSERT OR IGNORE INTO holders VALUES(?,?)", (path, dev))

    def drop_holder(self, path: str, dev: str):
        self.db.execute("DELETE FROM holders WHERE path=? AND dev=?", (path, dev))

    def have(self, dev: str, items: list):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for it in items:
                cur = self.get(it["path"]) if valid_path(it.get("path")) else None
                if cur and not cur["deleted"] and cur["rev"] == it.get("rev"):
                    self.add_holder(cur["path"], dev)
        finally:
            self.db.execute("COMMIT")

    def holders(self, path: str) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT dev FROM holders WHERE path=?", (path,))]
