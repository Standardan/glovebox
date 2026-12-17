"""Read-only Drive catalog and temporary playback for a single viewer process.

The first files() and explicit files(refresh=True) discover the whole archive.
Otherwise import only changes in the relay's receipt database every five minutes.
Catalog refreshes are transactional and independent of the playback lock.
Share one Library instance across threads and call cleanup() periodically.
"""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
import weakref

from relay import DATE, STAMP, VIDEO, EVENT, RECENT, node_id, regular, require, sha256


FOLDER = re.compile(
    rf"EncryptedClips|(?:EncryptedClips/)?(?:RecentClips(?:/{DATE})?|"
    rf"(?:SavedClips|SentryClips)(?:/{STAMP})?)"
)


def allowed(rel):
    return isinstance(rel, str) and (EVENT.fullmatch(rel) or RECENT.fullmatch(rel))


def recording_order(row):
    path = PurePosixPath(row[0])
    return (path.name[:19] if path.suffix == ".mp4" else path.parent.name, row[0])


def checked_size(node):
    size = node["activeRevision"]["claimedSize"]
    require(type(size) is int and size >= 0, "invalid Drive file size")
    return size


def discover(drive):
    """Only descend into expected Glovebox folders, never arbitrary Drive paths."""
    folders = [drive.root]
    clips = {}
    while folders:
        parent = folders.pop()
        for node in drive.call("list", parent):
            name = node["name"]
            if node.get("trashTime") or name.get("ok") is not True:
                continue
            part = name["value"]
            if not isinstance(part, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", part):
                continue
            path = parent / part
            rel = path.relative_to(drive.root).as_posix()
            if node["type"] == "folder" and FOLDER.fullmatch(rel):
                node_id(node, path, "folder")
                folders.append(path)
            elif node["type"] == "file" and allowed(rel):
                require(rel not in clips, "ambiguous Drive file name")
                uid = node_id(node, path, "file")
                if (node.get("activeRevision") or {}).get("claimedSize") is None:
                    node = drive.call("info", path)
                    require(node_id(node, path, "file") == uid, "Drive file changed")
                clips[rel] = (uid, checked_size(node), None)
    return clips


def receipts(private, root_uid):
    path = private / "receipts.sqlite"
    if not path.exists():
        return {}
    regular(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        require(db.execute("SELECT uid FROM destination").fetchall() == [(root_uid,)],
                "relay destination changed")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        for table in ("recent", "archive"):  # older relays only recorded retention receipts
            if table in tables:
                for rel, uid, size, digest in db.execute(f"SELECT path,uid,size,digest FROM {table}"):
                    if allowed(rel):
                        result[rel] = (uid, size, digest)
        return result


@dataclass
class Cached:
    path: Path
    size: int
    last_used: float
    readers: int = 0


class Library:
    def __init__(self, drive, *, cache_dir=None, max_bytes=2_000_000_000,
                 idle_seconds=900, refresh_seconds=300):
        require(max_bytes > 0 and idle_seconds >= 0 and refresh_seconds >= 0, "invalid limits")
        require(re.fullmatch(r"/my-files(?:/[A-Za-z0-9_-][A-Za-z0-9_ -]*)+", str(drive.root)),
                "expected a dedicated Drive folder")
        self.drive = drive
        self.private = Path(drive.private).absolute()
        self.cache = Path(cache_dir or self.private / "playback").absolute()
        require(self.cache != self.private, "use a dedicated playback directory")
        self.cache.mkdir(mode=0o700, exist_ok=True)
        for directory in (self.private, self.cache):
            s = directory.lstat()
            require(stat.S_ISDIR(s.st_mode) and not any(c in str(directory) for c in "*?[{"),
                    "invalid viewer storage directory")
            if os.name == "posix":
                require(s.st_uid == os.geteuid() and not s.st_mode & 0o077, "use private 0700 storage")
        self.max_bytes = max_bytes
        self.idle_seconds = idle_seconds
        self.refresh_seconds = refresh_seconds
        self._updated = None
        self._catalog_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._cached = {}
        if os.name == "posix":
            # The Linux NAS must never run startup cleanup on a volume leased
            # by another viewer, including a separate --refresh invocation.
            import fcntl
            fd = os.open(self.cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise RuntimeError("cannot exclusively lock playback directory") from None
            weakref.finalize(self, os.close, fd)
        self._db = self.private / "catalog.sqlite"
        if self._db.exists() or self._db.is_symlink():
            regular(self._db)
        with closing(sqlite3.connect(self._db)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS destination (path TEXT, uid TEXT);
                CREATE TABLE IF NOT EXISTS clips (path TEXT PRIMARY KEY, uid TEXT, size INTEGER, digest BLOB);
                CREATE TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY, uid TEXT, size INTEGER, digest BLOB);
            """)
        # Never serve footage left over from another process or account.
        for path in self.cache.iterdir():
            if re.fullmatch(r"play-[a-z0-9_]{8}", path.name):
                self._discard(path)

    @staticmethod
    def _discard(directory):
        require(stat.S_ISDIR(directory.lstat().st_mode), "unexpected playback directory")
        for child in directory.iterdir():
            require(re.fullmatch(rf"{VIDEO}|event\.json|thumb\.png", child.name),
                    "unexpected playback file")
            regular(child)
            child.unlink()
        directory.rmdir()

    def _sync(self, db, full):
        root = self.drive.root
        uid = node_id(self.drive.call("info", root), root, "folder")
        dest = db.execute("SELECT path,uid FROM destination").fetchone()
        require(dest is None or dest == (str(root), uid), "viewer destination changed")
        current = receipts(self.private, uid)
        # Read the receipt snapshot before scanning so concurrent uploads will
        # be observed as new on the next refresh even if their folder was read.
        scanned = discover(self.drive) if full or dest is None else None
        prior = {p: (u, s, d) for p, u, s, d in db.execute("SELECT * FROM seen")}
        if scanned is None and prior == current:
            return
        with db:
            if dest is None:
                db.execute("INSERT INTO destination VALUES (?,?)", (str(root), uid))
            if scanned is not None:
                db.execute("DELETE FROM clips")
                for rel, (item, size, _) in scanned.items():
                    receipt = current.get(rel)
                    # A new revision with a different size must not silently
                    # downgrade a known file to size-only verification.
                    digest = receipt[2] if receipt and receipt[0] == item else None
                    db.execute("INSERT INTO clips VALUES (?,?,?,?)", (rel, item, size, digest))
            else:
                # A full scan can find files removed outside the relay. Only
                # changed receipts should bring such a path back into view.
                for rel in prior.keys() - current.keys():
                    db.execute("DELETE FROM clips WHERE path=? AND uid=?", (rel, prior[rel][0]))
                for rel, row in current.items():
                    if prior.get(rel) != row:
                        db.execute("INSERT OR REPLACE INTO clips VALUES (?,?,?,?)", (rel, *row))
            db.execute("DELETE FROM seen")
            db.executemany("INSERT INTO seen VALUES (?,?,?,?)", ((p, *r) for p, r in current.items()))

    def files(self, refresh=False):
        """Return path and plaintext size for each clip, latest recordings first."""
        with self._catalog_lock, closing(sqlite3.connect(self._db)) as db:
            if refresh or self._updated is None or time.monotonic() - self._updated >= self.refresh_seconds:
                self._sync(db, refresh)
                self._updated = time.monotonic()
            rows = db.execute("SELECT path,size FROM clips")
            return [{"path": p, "size": s} for p, s in sorted(rows, key=recording_order, reverse=True)]

    def _evict(self, needed=0):
        now = time.monotonic()
        total = sum(item.size for item in self._cached.values())
        for key, item in sorted(self._cached.items(), key=lambda pair: pair[1].last_used):
            if item.readers:
                continue
            if total + needed <= self.max_bytes and now - item.last_used < self.idle_seconds:
                break
            self._discard(item.path.parent)
            total -= item.size
            del self._cached[key]
        require(total + needed <= self.max_bytes, "playback cache full, retry when streams finish")

    def cleanup(self):
        """Call periodically even with no playback traffic."""
        with self._cache_lock:
            self._evict()

    def _download(self, rel, uid, size, digest):
        require(0 <= size <= self.max_bytes, "clip exceeds playback budget")
        path = self.drive.root / rel
        node = self.drive.call("info", path)
        require(node_id(node, path, "file") == uid and checked_size(node) == size,
                "Drive file changed, refresh the catalog")
        self._evict(size)
        folder = Path(tempfile.mkdtemp(dir=self.cache, prefix="play-"))
        try:
            report = self.drive.call("download", "-f", "skip", "-d", "skip", path, folder)
            local = folder / path.name
            require(report["failedItems"] == 0 and report["transferredItems"] == 1
                    and list(folder.iterdir()) == [local] and regular(local).st_size == size,
                    "incomplete playback download")
            require(digest is None or sha256(local) == digest, "playback checksum mismatch")
            return Cached(local, size, time.monotonic())
        except BaseException:
            self._discard(folder)
            raise

    @contextmanager
    def open(self, rel):
        """Lease a verified file until the HTTP response has finished streaming."""
        if not allowed(rel):
            raise FileNotFoundError("unknown clip")
        if self._updated is None:
            self.files()
        with closing(sqlite3.connect(self._db)) as db:
            row = db.execute("SELECT uid,size,digest FROM clips WHERE path=?", (rel,)).fetchone()
        if row is None:
            raise FileNotFoundError("unknown clip")
        key = (rel, *row)
        # Serialize check + eviction + download. Do not hold a lock while a
        # client streams or waits for another range request.
        with self._cache_lock:
            item = self._cached.get(key)
            if item is None:
                item = self._cached[key] = self._download(*key)
            item.readers += 1
        try:
            yield item.path
        finally:
            with self._cache_lock:
                item.readers -= 1
                item.last_used = time.monotonic()
                self._evict()
