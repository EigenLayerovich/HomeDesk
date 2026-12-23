"""
HomeDesk agent: the synced folder.

Everything in "HomeDesk Sync" (in your home folder) is kept the same on all your
computers. The hub holds an index of current versions (hub/syncindex.py); file
contents travel over separate HTTP connections, straight from a computer that has
the file, through the hub, to the one that needs it.

Rules that keep files safe:

* Three-way comparison. For every path we remember the version we last synced (the
  "base") and compare it with the local file and the hub's index, so "changed here",
  "changed there" and "deleted" can be told apart.
* Changed on two computers: both versions are kept. The one that reached the hub first
  keeps the name; the other becomes "name (conflict, computer, date).ext".
* Edited here and deleted there: the edit wins.
* Files are never overwritten or deleted in place. The previous version is moved to
  .homedesk/trash inside the synced folder and kept for 30 days (up to 5 GB).
* Downloads are checked against their SHA-256 before they appear in the folder.
* If the folder (or a subfolder) is missing or unreadable, that is not treated as
  "all files were deleted". A folder that was removed is filled again from the others.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import sqlite3
import stat as statmod
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import aiohttp

log = logging.getLogger("agent.files")
IS_WIN = sys.platform.startswith("win")

INTERNAL = ".homedesk"
DEFAULT_DIR = Path.home() / "HomeDesk Sync"
SETTLE = 1.5                  # seconds a file must stay unchanged (or missing) before we act on it
SCAN_ACTIVE, SCAN_IDLE = 2.0, 4.0
BATCH = 200                   # proposals per message
HASH_BUDGET = 3.0             # seconds of hashing before reporting progress
PARALLEL_DOWNLOADS = 3
CHUNK = 256 * 1024
KEEP_FREE = 500 * 1024 * 1024
TRASH_DAYS, TRASH_BYTES = 30, 5 * 1024 ** 3

JUNK = {".ds_store", "thumbs.db", "desktop.ini", ".localized", "icon\r"}
IGNORE_NAMES = JUNK | {".spotlight-v100", ".trashes", ".fseventsd", INTERNAL}
IGNORE_PREFIX = ("~$", ".~lock.", "._")
IGNORE_SUFFIX = (".tmp", ".part", ".partial", ".crdownload", ".download", ".swp")
WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class Problem(Exception):
    """Something about one file that the user should know about."""


class Unavailable(Exception):
    """The synced folder can't be used right now."""


@dataclass
class Local:
    rel: str          # path as spelled on disk (forward slashes)
    size: int
    mtime_ns: int

    @property
    def sig(self):
        return self.size, self.mtime_ns


@dataclass
class Base:
    rev: int
    hash: str
    size: int
    mtime_ns: int


@dataclass
class Plan:
    puts: list = field(default_factory=list)       # (item for the hub, Local | None)
    wants: dict = field(default_factory=dict)      # hash -> index entry to download
    have: list = field(default_factory=list)       # versions we now hold
    problems: dict = field(default_factory=dict)   # path -> message
    unsettled: int = 0                             # local changes still being written / hashed
    files: int = 0
    more: bool = False                             # ran out of budget; plan again right away


def ignored(name: str) -> bool:
    n = name.lower()
    return n in IGNORE_NAMES or n.startswith(IGNORE_PREFIX) or n.endswith(IGNORE_SUFFIX)


def valid_path(path) -> bool:
    if not isinstance(path, str) or not path or "\0" in path:
        return False
    parts = path.split("/")
    return all(p not in ("", ".", "..") for p in parts) and parts[0].casefold() != INTERNAL


def name_problem(path: str) -> str | None:
    """Names from another system that this one can't store (or would silently change)."""
    if not IS_WIN:
        return None
    for part in path.split("/"):
        if any(c in '<>:"|?*\\' or ord(c) < 32 for c in part):
            return "Windows doesn't allow this name (one of < > : \" | ? * \\)"
        if part[-1] in " .":
            return "Windows doesn't allow names ending in a space or dot"
        if part.split(".")[0].rstrip().lower() in WIN_RESERVED:
            return "Windows reserves this name"
    return None


def hash_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def rename_noreplace(src: str, dst: str):
    """Rename that fails instead of replacing a file that appeared in the meantime."""
    if IS_WIN:
        os.rename(src, dst)       # never replaces on Windows
        return
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError:               # filesystem without hard links
        if os.path.lexists(dst):
            raise FileExistsError(dst) from None
        os.rename(src, dst)
        return
    os.unlink(src)


def is_link(entry: os.DirEntry) -> bool:
    if entry.is_symlink():
        return True
    if IS_WIN:
        return getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0) == statmod.IO_REPARSE_TAG_MOUNT_POINT
    return False


def same_file(st: os.stat_result, sig: tuple[int, int]) -> bool:
    return st.st_size == sig[0] and abs(st.st_mtime_ns - sig[1]) <= 1000


# --------------------------------------------------------------------------- #
class Folder:
    """The folder on disk plus our memory of it. All methods run on one worker thread."""

    def __init__(self, root: Path):
        self.root = str(root)
        self.internal = os.path.join(self.root, INTERNAL)
        self.tmp = os.path.join(self.internal, "tmp")
        self.trash_dir = os.path.join(self.internal, "trash")
        self.db_file = os.path.join(self.internal, "state.db")
        self.db: sqlite3.Connection | None = None
        self.base: dict[str, Base] = {}
        self.device = "computer"
        self.seen: dict[str, tuple] = {}         # path -> (signature or None if missing, since)
        self.hashes: dict[str, tuple] = {}       # path -> (signature, hash)
        self.refused: dict[str, tuple] = {}      # path -> (signature, reason) from the hub
        self.last_scan: dict[str, Local] = {}
        self.last_purge = 0.0
        self.announce = True

    # -- setup -------------------------------------------------------------- #
    def open(self):
        if self.db is not None and os.path.exists(self.db_file):
            return
        self.close()
        if not os.path.isdir(os.path.dirname(self.root)):
            raise Unavailable(f"{os.path.dirname(self.root)} is not available")
        os.makedirs(self.tmp, exist_ok=True)
        os.makedirs(self.trash_dir, exist_ok=True)
        if IS_WIN:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(self.internal, 2)   # hidden
        db = sqlite3.connect(self.db_file, isolation_level=None, check_same_thread=False)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS base(path TEXT PRIMARY KEY, rev INTEGER, hash TEXT, size INTEGER, mtime_ns INTEGER);
            CREATE TABLE IF NOT EXISTS trash(file TEXT PRIMARY KEY, path TEXT, hash TEXT, size INTEGER, at REAL);
        """)
        self.db = db
        self.base = {p: Base(*rest) for p, *rest in db.execute("SELECT path, rev, hash, size, mtime_ns FROM base")}
        self.seen, self.hashes, self.refused = {}, {}, {}
        log.info("Synced folder: %s (%d known files)", self.root, len(self.base))

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        self.base = {}

    def _check_epoch(self, epoch: str, seq: int):
        """A different (or older) hub index: forget what we knew and merge from scratch."""
        row = self.db.execute("SELECT v FROM meta WHERE k='epoch'").fetchone()
        if (row and row[0] == epoch) and all(b.rev <= seq for b in self.base.values()):
            return
        if row:
            log.info("The hub's index is new; comparing all files again")
        self.db.execute("DELETE FROM base")
        self.base = {}
        self.db.execute("INSERT OR REPLACE INTO meta VALUES('epoch', ?)", (epoch,))

    def _set_base(self, path: str, rev: int, h: str, size: int, mtime_ns: int):
        self.base[path] = Base(rev, h, size, mtime_ns)
        self.hashes.pop(path, None)
        self.db.execute("INSERT OR REPLACE INTO base VALUES(?,?,?,?,?)", (path, rev, h, size, mtime_ns))

    def _drop_base(self, path: str):
        if self.base.pop(path, None) is not None:
            self.db.execute("DELETE FROM base WHERE path=?", (path,))

    # -- looking at the disk ------------------------------------------------- #
    def scan(self) -> tuple[dict[str, Local], set[str], dict[str, str]]:
        """All files, the places we couldn't look into, and problems."""
        files: dict[str, Local] = {}
        blind: set[str] = set()
        problems: dict[str, str] = {}
        stack = [""]
        while stack:
            rel = stack.pop()
            try:
                entries = list(os.scandir(os.path.join(self.root, rel) if rel else self.root))
            except OSError as e:
                if not rel:
                    raise Unavailable(f"can't read the synced folder: {e.strerror or e}") from e
                if not isinstance(e, FileNotFoundError):
                    problems[rel] = f"can't read this folder: {e.strerror or e}"
                blind.add(unicodedata.normalize("NFC", rel))
                continue
            for e in entries:
                if ignored(e.name):
                    continue
                child = f"{rel}/{e.name}" if rel else e.name
                key = unicodedata.normalize("NFC", child)   # macOS may store é as e + accent
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError:
                    problems[key.encode("utf-8", "replace").decode()] = "this name isn't valid text"
                    continue
                try:
                    if is_link(e):
                        blind.add(key)      # links aren't followed or synced
                    elif e.is_dir(follow_symlinks=False):
                        stack.append(child)
                    elif e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        if key in files:
                            problems[key] = "two files here have the same name in different spellings"
                            continue
                        files[key] = Local(child, st.st_size, st.st_mtime_ns)
                except OSError:
                    blind.add(key)
        return files, blind, problems

    def _settled(self, path: str, sig, now: float) -> bool:
        """True once the file has looked the same (or been missing) for a moment."""
        prev = self.seen.get(path)
        if prev is None or prev[0] != sig:
            self.seen[path] = (sig, now)
            return False
        return now - prev[1] >= SETTLE

    def _abs(self, rel: str) -> str:
        return os.path.join(self.root, *rel.split("/"))

    # -- the comparison ------------------------------------------------------ #
    def plan(self, remote: dict[str, dict], epoch: str, seq: int) -> Plan:
        self.open()
        plan = Plan()
        self.db.execute("BEGIN")
        try:
            self._check_epoch(epoch, seq)
            self._plan(plan, remote)
        finally:
            self.db.execute("COMMIT")
        if time.time() - self.last_purge > 3600:
            self.last_purge = time.time()
            self.purge()
        return plan

    def _plan(self, plan: Plan, remote: dict[str, dict]):
        files, blind, plan.problems = self.scan()
        self.last_scan = files
        plan.files = len(files)
        now = time.monotonic()
        hash_until = now + HASH_BUDGET
        deletes, creates, fetch = [], [], []   # proposals: deletions first (matters for case-only renames)
        to_trash = []

        def is_blind(p):
            return any(p == b or p.startswith(b + "/") for b in blind) if blind else False

        for p in sorted(set(files) | set(self.base) | set(remote)):
            L, B, R = files.get(p), self.base.get(p), remote.get(p)
            r_rev = R["rev"] if R else 0
            r_active = bool(R) and not R["deleted"]
            if B and not R:                      # shouldn't happen; treat the file as new
                self._drop_base(p)
                B = None
            r_changed = r_rev != (B.rev if B else 0)

            if L and B and L.sig == (B.size, B.mtime_ns):      # untouched here
                self.seen.pop(p, None)
                if not r_changed:
                    if self.announce:            # tell the hub (again) that we can provide this file
                        plan.have.append({"path": p, "rev": r_rev})
                    continue
                if not r_active:
                    to_trash.append((p, L, B))
                elif R["hash"] == B.hash:
                    self._set_base(p, r_rev, B.hash, B.size, B.mtime_ns)
                    plan.have.append({"path": p, "rev": r_rev})
                else:
                    fetch.append((p, R, L, None))
            elif L:                                             # new or edited here
                if not self._settled(p, L.sig, now):
                    plan.unsettled += 1
                    continue
                if p in self.refused and self.refused[p][0] == L.sig:
                    plan.problems[p] = self.refused[p][1]
                    continue
                if time.monotonic() > hash_until or len(creates) + len(deletes) >= BATCH:
                    plan.unsettled += 1
                    plan.more = True
                    continue
                try:
                    h = self._hash(p, L)
                except OSError as e:
                    plan.problems[p] = "in use by another program" if isinstance(e, PermissionError) \
                        else f"can't read it: {e.strerror or e}"
                    continue
                if h is None:                                   # changed while we were reading it
                    plan.unsettled += 1
                    continue
                if r_active and R["hash"] == h:                 # same content on both sides
                    self._set_base(p, r_rev, h, L.size, L.mtime_ns)
                    plan.have.append({"path": p, "rev": r_rev})
                elif B and B.hash == h:                         # only the timestamp changed here
                    if not r_changed:
                        self._set_base(p, B.rev, h, L.size, L.mtime_ns)
                        plan.have.append({"path": p, "rev": r_rev})
                    elif r_active:
                        fetch.append((p, R, L, None))
                    else:
                        to_trash.append((p, L, B))
                elif not r_changed or not r_active:             # ours is the newest (or an edit beats a deletion)
                    creates.append(({"path": p, "base": r_rev, "hash": h, "size": L.size,
                                     "mtime": L.mtime_ns / 1e9}, L))
                else:
                    fetch.append((p, R, L, h))
            elif B:                                             # gone here
                if is_blind(p):
                    continue
                if not self._settled(p, None, now):
                    plan.unsettled += 1
                    continue
                if not r_changed:
                    if len(deletes) >= BATCH:
                        plan.more = True
                        continue
                    deletes.append(({"path": p, "base": B.rev, "deleted": True}, None))
                else:
                    self._drop_base(p)
                    if r_active:
                        fetch.append((p, R, None, None))
            elif r_active and not is_blind(p):
                fetch.append((p, R, None, None))

        for p, L, B in to_trash:
            try:
                self._remove(p, L, B)
            except OSError as e:
                plan.problems[p] = self._explain(e)
        by_hash = None
        for p, R, L, local_hash in fetch:
            try:
                if why := name_problem(p):
                    raise Problem(why)
                if not valid_path(p):
                    raise Problem("this name can't be synced")
                ready = os.path.join(self.tmp, R["hash"])
                if not os.path.exists(ready):
                    if by_hash is None:
                        by_hash = {b.hash: q for q, b in self.base.items()}
                    if not self._copy_locally(R, by_hash.get(R["hash"]), ready):
                        plan.wants[R["hash"]] = R
                        continue
                if self._place(p, R, L, local_hash, ready):
                    plan.have.append({"path": p, "rev": R["rev"]})
                else:
                    plan.unsettled += 1
            except Problem as e:
                plan.problems[p] = str(e)
            except OSError as e:
                plan.problems[p] = self._explain(e)
        plan.puts = deletes + creates
        self.announce = False
        for p in [p for p in self.seen if p not in files and p not in self.base]:
            del self.seen[p]

    @staticmethod
    def _explain(e: OSError) -> str:
        if isinstance(e, PermissionError):
            return "in use by another program"
        return e.strerror or str(e)

    def _hash(self, p: str, L: Local) -> str | None:
        cached = self.hashes.get(p)
        if cached and cached[0] == L.sig:
            return cached[1]
        full = self._abs(L.rel)
        h = hash_file(full)
        if not same_file(os.stat(full), L.sig):
            return None
        self.hashes[p] = (L.sig, h)
        return h

    # -- changing the disk ----------------------------------------------------- #
    def _trash(self, full: str, p: str, h: str, size: int) -> str:
        """Move a file out of the way instead of deleting it."""
        stamp = time.strftime("%Y-%m-%d_%H%M%S")
        for n in range(1000):
            dest = os.path.join(self.trash_dir, stamp + (f"_{n}" if n else ""), *p.split("/"))
            if not os.path.lexists(dest):
                break
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        rename_noreplace(full, dest)
        self.db.execute("INSERT OR REPLACE INTO trash VALUES(?,?,?,?,?)",
                        (os.path.relpath(dest, self.trash_dir), p, h, size, time.time()))
        return dest

    def _remove(self, p: str, L: Local, B: Base):
        """Deleted on another computer, untouched here."""
        full = self._abs(L.rel)
        if not same_file(os.lstat(full), L.sig):
            return                                   # just edited: look again next time
        self._trash(full, p, B.hash, B.size)
        self._drop_base(p)
        self.hashes.pop(p, None)
        log.info("Deleted on another computer: %s (kept in the trash)", p)
        parent = os.path.dirname(full)
        while len(parent) > len(self.root):          # remove folders that are now empty
            try:
                names = os.listdir(parent)
                if any(n.lower() not in JUNK for n in names):
                    break
                for n in names:
                    os.unlink(os.path.join(parent, n))
                os.rmdir(parent)
            except OSError:
                break
            parent = os.path.dirname(parent)

    def _copy_locally(self, R: dict, twin: str | None, ready: str) -> bool:
        """Renamed or duplicated files needn't be downloaded: we already have the content."""
        if R["size"] == 0:
            open(ready, "wb").close()
            return True
        sources = []
        if twin and twin in self.last_scan and self.last_scan[twin].sig == (self.base[twin].size, self.base[twin].mtime_ns):
            sources.append(self._abs(self.last_scan[twin].rel))
        sources += [os.path.join(self.trash_dir, f) for (f,) in
                    self.db.execute("SELECT file FROM trash WHERE hash=? ORDER BY at DESC LIMIT 2", (R["hash"],))]
        for src in sources:
            part = ready + ".copy.part"
            try:
                shutil.copyfile(src, part)
                if hash_file(part) == R["hash"]:
                    os.replace(part, ready)
                    return True
            except OSError:
                pass
            if os.path.exists(part):
                os.unlink(part)
        return False

    def _make_parent(self, full: str):
        """Create missing folders, making sure they really are inside the synced folder."""
        parent = os.path.dirname(full)
        existing = parent
        while not os.path.lexists(existing):
            existing = os.path.dirname(existing)
        real, root = os.path.realpath(existing), os.path.realpath(self.root)
        if real != root and not real.startswith(root + os.sep):
            raise Problem("its folder is a link to somewhere outside the synced folder")
        if not os.path.isdir(existing):
            raise Problem("a file is in the way of its folder")
        os.makedirs(parent, exist_ok=True)

    def _place(self, p: str, R: dict, L: Local | None, local_hash: str | None, ready: str) -> bool:
        """Put a downloaded version in place. False = the file is changing right now; try later."""
        full = self._abs(L.rel if L else p)
        self._make_parent(full)
        if L:
            try:
                if not same_file(os.lstat(full), L.sig):
                    return False
            except FileNotFoundError:
                return False
        elif os.path.lexists(full):
            if os.path.isdir(full):
                raise Problem("a folder with this name is in the way")
            return False                             # appeared since the scan
        try:
            os.utime(ready, (R["mtime"], R["mtime"]))
            if L and not IS_WIN:
                shutil.copymode(full, ready)
        except (OSError, ValueError, OverflowError):
            pass
        moved = None
        if L and local_hash:                         # changed on both sides: keep both
            moved = self._conflict_name(full)
            rename_noreplace(full, moved)
            log.info("%s was changed on two computers; kept both (%s)", p, os.path.basename(moved))
        elif L:
            moved = self._trash(full, p, self.base[p].hash, L.size)
        try:
            rename_noreplace(ready, full)
        except OSError:
            if moved and not os.path.lexists(full):
                rename_noreplace(moved, full)
            raise
        st = os.stat(full)
        self._set_base(p, R["rev"], R["hash"], st.st_size, st.st_mtime_ns)
        self.seen.pop(p, None)
        log.info("Synced: %s", p)
        return True

    def _conflict_name(self, full: str) -> str:
        stem, ext = os.path.splitext(full)
        device = "".join("-" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in self.device).strip(" .") or "computer"
        label = f"{stem} (conflict, {device}, {time.strftime('%Y-%m-%d %H.%M')}"
        for n in range(1, 1000):
            name = f"{label}{f' {n}' if n > 1 else ''}){ext}"
            if not os.path.lexists(name):
                return name
        raise Problem("too many conflicting copies")

    # -- the hub's answers ------------------------------------------------------ #
    def acknowledged(self, puts: list, results: list[dict]):
        self.open()
        self.db.execute("BEGIN")
        try:
            for (item, L), res in zip(puts, results):
                p = item["path"]
                if res.get("ok"):
                    entry = res.get("entry")
                    if item.get("deleted"):
                        self._drop_base(p)
                    elif entry:
                        self._set_base(p, entry["rev"], item["hash"], L.size, L.mtime_ns)
                    self.seen.pop(p, None)
                elif res.get("case"):
                    other = res["case"]
                    if other in self.base and other not in self.last_scan:
                        continue             # a rename from Name to name: its deletion is on the way
                    try:                     # e.g. Report.txt here, report.txt elsewhere: keep both
                        full = self._abs(L.rel)
                        rename_noreplace(full, self._conflict_name(full))
                    except (OSError, Problem) as e:
                        self.refused[p] = (L.sig, f"another file is called {other} ({e})")
                elif res.get("error") and L:
                    self.refused[p] = (L.sig, res["error"])
        finally:
            self.db.execute("COMMIT")

    def purge(self):
        """Empty old trash and abandoned downloads."""
        cutoff, total = time.time() - TRASH_DAYS * 86400, 0
        for f, size, at in self.db.execute("SELECT file, size, at FROM trash ORDER BY at DESC").fetchall():
            total += size or 0
            full = os.path.join(self.trash_dir, f)
            if at >= cutoff and total <= TRASH_BYTES and os.path.lexists(full):
                continue
            try:
                if os.path.lexists(full):
                    os.unlink(full)
                self.db.execute("DELETE FROM trash WHERE file=?", (f,))
                os.removedirs(os.path.dirname(full))   # only removes folders that are empty
            except OSError:
                pass
        os.makedirs(self.trash_dir, exist_ok=True)
        for name in os.listdir(self.tmp):
            full = os.path.join(self.tmp, name)
            try:
                if time.time() - os.lstat(full).st_mtime > 7 * 86400:
                    os.unlink(full)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
class FileSync:
    """Runs on the agent's event loop; disk work happens on one worker thread."""

    def __init__(self, hub_http: str, token: str, send_json, ssl_ctx, root: Path):
        self.hub, self.token, self.send_json, self.ssl = hub_http.rstrip("/"), token, send_json, ssl_ctx
        self.folder = Folder(root)
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="filesync")
        self.task: asyncio.Task | None = None
        self.http: aiohttp.ClientSession | None = None
        self.wake = asyncio.Event()
        self.remote: dict[str, dict] | None = None
        self.epoch, self.seq = "", 0
        self.offers: dict[str, tuple[str, tuple]] = {}       # hash -> (path on disk, signature)
        self.acks: dict[int, asyncio.Future] = {}
        self.next_id = 0
        self.active: dict[str, asyncio.Task] = {}            # hash -> download
        self.progress: dict[str, int] = {}
        self.retry: dict[str, tuple[float, float]] = {}      # hash -> (not before, delay)
        self.no_source: set[str] = set()
        self.failures: dict[str, str] = {}                   # hash -> reason to show the user
        self.senders: set[asyncio.Task] = set()
        self.send_slots = asyncio.Semaphore(4)
        self.last_activity = 0.0
        self.last_status = None
        self.last_error = None

    def _ex(self, fn, *a):
        return asyncio.get_running_loop().run_in_executor(self.pool, fn, *a)

    # -- control (event loop) ------------------------------------------------- #
    def start(self, device: str):
        self.stop()
        self.folder.device = device
        self.folder.announce = True
        self.remote, self.last_status = None, None
        self.last_activity = time.monotonic()
        self.http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, connect=15, sock_read=150),
            headers={"Authorization": f"Bearer {self.token}"})
        self.task = asyncio.create_task(self._run(self.http))
        self.send_json({"type": "sync_hello"})
        log.info("File sync on")

    def stop(self):
        if self.task is None:
            return
        for t in (self.task, *self.active.values(), *self.senders):
            t.cancel()
        self.task = None
        self.active.clear()
        self.acks.clear()
        self.retry.clear()
        self.remote = None
        self.pool.submit(self.folder.close)
        log.info("File sync off")

    def on_message(self, m: dict):
        t = m.get("type")
        if self.task is None:
            return
        if t == "sync_index":
            self.epoch, self.seq = m["epoch"], m["seq"]
            self.remote = {e["path"]: e for e in m["entries"] if valid_path(e.get("path"))}
        elif t == "sync_update" and self.remote is not None:
            for e in m["entries"]:
                if valid_path(e.get("path")):
                    self.remote[e["path"]] = e
                    self.seq = max(self.seq, e["rev"])
        elif t == "sync_ack":
            for r in m["results"]:
                if r.get("entry") and self.remote is not None:
                    self.remote[r["path"]] = r["entry"]
                    self.seq = max(self.seq, r["entry"]["rev"])
            fut = self.acks.pop(m.get("id"), None)
            if fut and not fut.done():
                fut.set_result(m["results"])
            return
        elif t == "sync_retry":          # another computer came online: it may have what we miss
            self.retry.clear()
        elif t == "sync_send":
            task = asyncio.create_task(self._send_file(self.http, m))
            self.senders.add(task)
            task.add_done_callback(self.senders.discard)
            return
        self.last_activity = time.monotonic()
        self.wake.set()

    # -- main loop --------------------------------------------------------------- #
    async def _run(self, http: aiohttp.ClientSession):
        try:
            while True:
                took, more = 0.0, False
                if self.remote is not None:
                    t0 = time.monotonic()
                    try:
                        more = await self._cycle()
                        self.last_error = None
                    except (Unavailable, OSError, sqlite3.Error, asyncio.TimeoutError) as e:
                        msg = "the hub didn't answer" if isinstance(e, asyncio.TimeoutError) else str(e)
                        if msg != self.last_error:
                            log.warning("File sync problem: %s", msg)
                        self.last_error = msg
                        self._status({"state": "error", "error": msg})
                    took = time.monotonic() - t0
                busy = time.monotonic() - self.last_activity < 60 or self.active
                delay = 0.05 if more else max(SCAN_ACTIVE if busy else SCAN_IDLE, 10 * took)
                try:
                    await asyncio.wait_for(self.wake.wait(), delay)
                    await asyncio.sleep(0.1)       # let a burst of updates arrive
                except asyncio.TimeoutError:
                    pass
                self.wake.clear()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("File sync stopped unexpectedly")
            self._status({"state": "error", "error": "internal error, see the agent log"})
        finally:
            await http.close()

    async def _cycle(self) -> bool:
        plan: Plan = await self._ex(self.folder.plan, dict(self.remote), self.epoch, self.seq)
        if plan.have:
            for i in range(0, len(plan.have), 1000):
                self.send_json({"type": "sync_have", "items": plan.have[i:i + 1000]})
        self._schedule(plan.wants)
        self._report(plan)
        if plan.puts:
            self.last_activity = time.monotonic()
            for item, L in plan.puts:
                if L:
                    self.offers[item["hash"]] = (self.folder._abs(L.rel), L.sig)
            self.next_id += 1
            fut = self.acks[self.next_id] = asyncio.get_running_loop().create_future()
            self.send_json({"type": "sync_put", "id": self.next_id, "items": [i for i, _ in plan.puts]})
            results = await asyncio.wait_for(fut, 60)
            await self._ex(self.folder.acknowledged, plan.puts, results)
            for item, _ in plan.puts:
                self.offers.pop(item.get("hash"), None)
            self.wake.set()
        return plan.more

    def _report(self, plan: Plan):
        waiting = [h for h in plan.wants if h in self.no_source and h not in self.active]
        problems = dict(plan.problems)
        problems.update((plan.wants[h]["path"], m) for h, m in self.failures.items() if h in plan.wants)
        up = len(plan.puts) + plan.unsettled
        state = "syncing" if up or len(waiting) < len(plan.wants) else "waiting" if waiting else "ok"
        self._status({
            "state": state, "dir": self.folder.root, "files": plan.files, "up": up, "down": len(plan.wants),
            "down_bytes": sum(max(0, e["size"] - self.progress.get(h, 0)) for h, e in plan.wants.items()),
            "problems": [{"path": p, "msg": m} for p, m in sorted(problems.items())[:20]],
            "problem_count": len(problems)})

    def _status(self, status: dict):
        if status != self.last_status:
            self.last_status = status
            self.send_json({"type": "sync_status", "status": status})

    # -- getting files -------------------------------------------------------------- #
    def _schedule(self, wants: dict[str, dict]):
        for h in [h for h in self.active if h not in wants]:
            self.active.pop(h).cancel()            # superseded by a newer version
        for h in [h for h in self.retry if h not in wants]:
            del self.retry[h]
        self.no_source &= wants.keys()
        self.failures = {h: m for h, m in self.failures.items() if h in wants}
        now = time.monotonic()
        for h, e in sorted(wants.items(), key=lambda kv: kv[1]["size"]):
            if len(self.active) >= PARALLEL_DOWNLOADS:
                break
            if h in self.active or self.retry.get(h, (0, 0))[0] > now:
                continue
            task = self.active[h] = asyncio.create_task(self._download(self.http, h, e))
            task.add_done_callback(lambda t, h=h: self._downloaded(h, t))

    def _downloaded(self, h: str, task: asyncio.Task):
        if self.active.get(h) is not task:
            return
        del self.active[h]
        self.progress.pop(h, None)
        if task.cancelled() or self.task is None:
            return
        err = task.exception()
        if err is None:
            self.retry.pop(h, None)
            self.no_source.discard(h)
            self.failures.pop(h, None)
        else:
            if isinstance(err, Problem):
                self.failures[h] = str(err)
            delay = min(self.retry.get(h, (0, 2.5))[1] * 2, 60)
            self.retry[h] = (time.monotonic() + delay, delay)
            if not isinstance(err, (Unavailable, Problem, aiohttp.ClientError, OSError, asyncio.TimeoutError)):
                log.warning("download failed: %r", err)
        self.wake.set()

    async def _download(self, http: aiohttp.ClientSession, h: str, e: dict):
        ready = os.path.join(self.folder.tmp, h)
        part = ready + ".part"
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have > e["size"]:
            os.unlink(part)
            have = 0
        if shutil.disk_usage(self.folder.root).free < e["size"] - have + KEEP_FREE:
            raise Problem("not enough free disk space")
        if have < e["size"]:
            url = f"{self.hub}/api/sync/file?path={quote(e['path'], safe='')}&rev={e['rev']}&offset={have}"
            async with http.get(url, ssl=self.ssl) as r:
                if r.status == 503:
                    self.no_source.add(h)
                    raise Unavailable("no computer with this file is online")
                if r.status != 200:
                    raise Unavailable(f"hub answered {r.status}")
                self.no_source.discard(h)
                with open(part, "ab") as f:
                    async for chunk in r.content.iter_chunked(CHUNK):
                        await asyncio.to_thread(f.write, chunk)
                        have += len(chunk)
                        self.progress[h] = have
        if have != e["size"]:
            raise Unavailable("transfer was interrupted")    # resumes from here next time
        if await asyncio.to_thread(hash_file, part) != h:
            os.unlink(part)
            raise Unavailable("the file changed while it was being sent")
        os.replace(part, ready)

    # -- giving files ----------------------------------------------------------------- #
    def _find(self, path: str, h: str) -> tuple[str, tuple] | None:
        if h in self.offers:
            return self.offers[h]
        base = self.folder.base
        for p in [path, *[p for p, b in list(base.items()) if b.hash == h]]:
            b, L = base.get(p), self.folder.last_scan.get(p)
            if b and b.hash == h:
                return self.folder._abs(L.rel if L else p), (b.size, b.mtime_ns)
        return None

    async def _send_file(self, http: aiohttp.ClientSession, m: dict):
        xid, offset = m["xid"], int(m.get("offset") or 0)
        async with self.send_slots:
            f = None
            try:
                found = self._find(m["path"], m["hash"])
                if not found:
                    raise FileNotFoundError("no longer have this version")
                full, sig = found
                f = await asyncio.to_thread(open, full, "rb")
                if not same_file(os.fstat(f.fileno()), sig):
                    raise FileNotFoundError("the file has changed")
                f.seek(offset)

                async def chunks():
                    left = sig[0] - offset
                    while left > 0:
                        data = await asyncio.to_thread(f.read, min(CHUNK, left))
                        if not data:
                            raise OSError("file got shorter")
                        left -= len(data)
                        yield data
                async with http.put(f"{self.hub}/api/sync/put/{xid}", data=chunks(), ssl=self.ssl) as r:
                    await r.read()
            except (OSError, aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.debug("couldn't send %s: %r", m.get("path"), e)
                self.send_json({"type": "sync_send_fail", "xid": xid, "gone": isinstance(e, FileNotFoundError)})
            finally:
                if f:
                    f.close()
