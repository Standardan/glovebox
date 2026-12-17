#!/usr/bin/env python3
"""One pass over an exclusive Glovebox NAS inbox. See README.md before --apply."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time


DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
STAMP = DATE + r"_[0-9]{2}-[0-9]{2}-[0-9]{2}"
VIDEO = STAMP + r"-[a-z_]+\.mp4"
RECENT = re.compile(rf"(?:EncryptedClips/)?RecentClips/(?:{DATE}/)?{VIDEO}")
EVENT = re.compile(
    rf"(?:EncryptedClips/)?(?:SentryClips|SavedClips)/{STAMP}/(?:{VIDEO}|thumb\.png|event\.json)"
)
# Match the CLI's isNodeUid. Any other string would be interpreted as a name.
UID_PART = r"(?:[a-zA-Z0-9=_-]{88,108}|[a-zA-Z0-9_-]{22})"
ERRORS = (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired, sqlite3.Error)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def regular(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, f"not a single regular file: {path}")
    return s


def sha256(path):
    regular(path)
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def candidates(base):
    """Never traverse symlink directories or process partials and unrelated files."""
    def fail(error):
        raise error

    for directory, folders, files in os.walk(base, onerror=fail):
        parent = Path(directory)
        folders[:] = [d for d in folders if not (parent / d).is_symlink()]
        for name in files:
            rel = (parent / name).relative_to(base).as_posix()
            if EVENT.fullmatch(rel) or RECENT.fullmatch(rel):
                yield rel


def claim(inbox, pending, rel, cutoff):
    # Only the relay can write under pending. A later Pi upload to the same
    # name in the share cannot be mistaken for the copy we verified.
    src = inbox / rel
    dst = pending / rel
    require(src.resolve(strict=True) == src, "unsafe inbox path")
    before = regular(src)
    if before.st_ctime > cutoff or before.st_mtime > cutoff or dst.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    require(os.path.samestat(before, regular(dst)), f"source changed while claiming {rel}")
    return True


def node_id(node, path, kind):
    name = node["name"]
    require(node["type"] == kind and name["ok"] is True and name["value"] == path.name
            and not node.get("trashTime"), f"unexpected remote item {path}")
    uid = node["uid"]
    require(re.fullmatch(rf"{UID_PART}~{UID_PART}", uid), "bad remote UID")
    return uid


def clean_readbacks(base):
    """Only remove the exact verification file named by its per-file directory."""
    if not base.exists():
        return
    require(stat.S_ISDIR(base.lstat().st_mode), "invalid verification directory")
    for folder in base.iterdir():
        match = re.fullmatch(rf"check-({VIDEO}|event\.json|thumb\.png)", folder.name)
        if not match:
            continue
        require(stat.S_ISDIR(folder.lstat().st_mode), "invalid readback directory")
        copy = folder / match[1]
        if copy.exists():
            regular(copy)
            copy.unlink()
        folder.rmdir()  # refuses unexpected contents


class Proton:
    def __init__(self, cli, root, private, reserve_mib=512):
        self.cli = cli
        self.root = root
        self.private = private
        self.checks = private / "verification"
        self.reserve = reserve_mib * 2**20
        self.ready = {root}

    def check_space(self, size):
        self.checks.mkdir(exist_ok=True)
        require(stat.S_ISDIR(self.checks.lstat().st_mode), "invalid verification directory")
        require(shutil.disk_usage(self.checks).free >= size + self.reserve,
                "insufficient space for verification and reserve")

    def call(self, command, *args):
        # The CLI can print sign-in links or account details on error.
        # The website and uploader share one CLI session and pass store.
        # Serialize CLI calls, releasing the lock between individual files.
        with (self.private / "cli.lock").open("a") as lock:
            if os.name == "posix":
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            result = subprocess.run(
                [self.cli, "filesystem", command, *map(str, args), "--json"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=3600,
            )
        if command == "info" and b"node not found" in (result.stdout + result.stderr).lower() and (
                result.returncode or not result.stdout.lstrip().startswith(b"{")):
            raise FileNotFoundError("Proton folder or file missing")
        require(result.returncode == 0, f"proton-drive {command} failed, check login and quota")
        return json.loads(result.stdout)

    def folder(self, path):
        if path in self.ready:
            return
        self.folder(path.parent)
        try:
            node = self.call("info", path)
        except FileNotFoundError:
            # create-folder cannot overwrite an existing node.
            node = self.call("create-folder", path.parent, path.name)
        node_id(node, path, "folder")
        self.ready.add(path)

    def verify(self, path, size, digest, expected_uid=None):
        node = self.call("info", path)
        uid = node_id(node, path, "file")
        require(expected_uid is None or uid == expected_uid, f"remote identity changed {path}")
        require(node["activeRevision"]["claimedSize"] == size, f"size mismatch {path}")
        # Compare actual decrypted bytes, including after a skipped upload.
        self.check_space(size)
        tmp = self.checks / ("check-" + path.name)
        tmp.mkdir()
        try:
            report = self.call("download", "-f", "skip", "-d", "skip", path, tmp)
            require(report["failedItems"] == 0 and report["transferredItems"] == 1
                    and sha256(tmp / path.name) == digest, f"failed readback {path}")
        finally:
            clean_readbacks(self.checks)
        return uid

    def upload(self, path, src):
        self.check_space(src.stat().st_size)
        self.folder(path.parent)
        report = self.call("upload", "-f", "skip", "-d", "skip", "-t", src, path.parent)
        counts = report["transferredItems"], report["skippedItems"]
        require(report["failedItems"] == 0 and counts in ((1, 0), (0, 1)),
                f"incomplete upload {path}")
        return counts == (1, 0)

    def trash(self, path, uid):
        # Address the specific file by UID to avoid a replacement at the same path.
        result = self.call("trash", path.parent / uid)
        require(len(result) == 1 and result[0]["uid"] == uid and result[0]["ok"] is True,
                f"trash failed {path}")


def transfer(drive, db, pending, rel):
    src = pending / rel
    before = regular(src)
    digest = sha256(src)
    path = drive.root / rel
    created = drive.upload(path, src)
    uid = drive.verify(path, before.st_size, digest)
    after = regular(src)
    require(os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns
            and before.st_size == after.st_size and sha256(src) == digest,
            f"local file changed {rel}")
    with db:
        record = (rel, uid, before.st_size, digest)
        db.execute("INSERT OR REPLACE INTO archive VALUES (?, ?, ?, ?)", record)
        if created and RECENT.fullmatch(rel):
            db.execute("INSERT OR REPLACE INTO recent VALUES (?, ?, ?, ?)", record)
    src.unlink()
    print(f"Verified and released {rel}", flush=True)


def forget(db, rel, uid):
    with db:
        db.execute("DELETE FROM recent WHERE path = ? AND uid = ?", (rel, uid))
        db.execute("DELETE FROM archive WHERE path = ? AND uid = ?", (rel, uid))


def trim(drive, db, budget):
    rows = list(db.execute("SELECT path, uid, size, digest FROM recent"))
    total = sum(row[2] for row in rows)
    if total <= budget:
        return
    # Validate all managed entries first. Missing newer clips must not cause
    # older clips to be removed on the strength of stale receipts.
    folders = {}
    for rel, uid, size, _ in rows:
        require(RECENT.fullmatch(rel), "unexpected receipt outside RecentClips")
        path = drive.root / rel
        if path.parent not in folders:
            folders[path.parent] = {n["uid"]: n for n in drive.call("list", path.parent)}
        node = folders[path.parent].get(uid)
        if node is None:
            # A crash between a successful trash and receipt removal also lands here.
            forget(db, rel, uid)
            total -= size
            continue
        require(node_id(node, path, "file") == uid and node["activeRevision"]["claimedSize"] == size,
                f"changed item in managed folder {path}")

    def stamp(row):
        return PurePosixPath(row[0]).name[:19]

    for rel, uid, size, digest in sorted(rows, key=stamp):
        if total <= budget:
            break
        path = drive.root / rel
        if uid not in folders[path.parent]:
            continue
        drive.verify(path, size, digest, uid)
        drive.trash(path, uid)
        forget(db, rel, uid)
        total -= size
        print(f"Moved older Recent clip to Proton trash {rel}")


def run(drive, db, inbox, pending, budget, max_pending=None, skip_idle=False):
    clean_readbacks(drive.checks)
    cutoff = time.time() - 120
    queue = set(candidates(pending))
    incoming = set(candidates(inbox)) - queue
    if skip_idle and not queue and not any((inbox / rel).lstat().st_ctime <= cutoff for rel in incoming):
        return
    drive.ready = {drive.root}
    root_uid = node_id(drive.call("info", drive.root), drive.root, "folder")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS destination (uid TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS recent (path TEXT PRIMARY KEY, uid TEXT, size INTEGER, digest BLOB)")
        db.execute("CREATE TABLE IF NOT EXISTS archive (path TEXT PRIMARY KEY, uid TEXT, size INTEGER, digest BLOB)")
        dest = db.execute("SELECT uid FROM destination").fetchone()
        if dest is None:
            db.execute("INSERT INTO destination VALUES (?)", (root_uid,))
        else:
            require(dest == (root_uid,), "destination changed, check login and remote root")

    failures = 0
    pending_size = sum(regular(pending / rel).st_size for rel in queue)
    priority = lambda rel: (bool(RECENT.fullmatch(rel)), rel)
    for rel in sorted(queue, key=priority) + sorted(incoming, key=priority):
        try:
            if rel not in queue:
                size = regular(inbox / rel).st_size
                require(max_pending is None or pending_size + size <= max_pending,
                        "pending limit reached, leaving file in inbox")
                if not claim(inbox, pending, rel, cutoff):
                    continue
                pending_size += size
            size = regular(pending / rel).st_size
            transfer(drive, db, pending, rel)
            pending_size -= size
        except ERRORS as exc:
            failures += 1
            print(f"Retaining {rel}: {exc}", file=sys.stderr)
            if failures >= 3:
                break  # avoid hammering Drive on quota, connectivity or login failures
    require(not failures, "incomplete transfers, skipping retention")
    if budget is not None:
        trim(drive, db, budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="parent of inbox and private")
    parser.add_argument("--remote", required=True, help="existing dedicated /my-files/... folder")
    parser.add_argument("--cli", default="/usr/local/bin/proton-drive")
    parser.add_argument("--apply", action="store_true", help="move, upload, verify and release files")
    parser.add_argument("--recent-gb", type=int, help="opt into trashing oldest managed Recent clips")
    parser.add_argument("--watch-seconds", type=int, help="repeat local scans at this interval")
    parser.add_argument("--reserve-mib", type=int, default=512, help="free space to leave during readback")
    parser.add_argument("--max-pending-gb", type=int, help="limit files claimed into private/pending")
    args = parser.parse_args()
    if not re.fullmatch(r"/my-files(?:/[A-Za-z0-9_-][A-Za-z0-9_ -]*)+", args.remote):
        parser.error("use a dedicated /my-files subfolder with simple names")
    if args.recent_gb is not None and args.recent_gb < 1:
        parser.error("--recent-gb must be positive, omit for no remote cleanup")
    if args.watch_seconds is not None and (not args.apply or args.watch_seconds < 10):
        parser.error("--watch-seconds requires --apply and at least 10 seconds")
    if args.reserve_mib < 0 or (args.max_pending_gb is not None and args.max_pending_gb < 1):
        parser.error("reserve must be non-negative and pending limit positive")
    os.umask(0o077)
    root = args.root.resolve(strict=True)
    require(not any(c in str(root) for c in "*?[{"), "choose a path without CLI glob characters")
    inbox, private = root / "inbox", root / "private"
    for path in inbox, private:
        require(stat.S_ISDIR(path.lstat().st_mode), f"not a directory {path}")
    pending = private / "pending"
    if not args.apply:
        for folder in (pending, inbox):
            if folder.exists():
                for rel in sorted(candidates(folder)):
                    print(f"Candidate {folder / rel}")
        print("Preview only. No Proton requests or local changes.")
        return

    if not sys.platform.startswith("linux"):
        parser.error("--apply requires a Linux NAS")
    import fcntl
    require(private.stat().st_uid == os.geteuid() and not private.stat().st_mode & 0o077,
            "private must belong to the relay user and have mode 0700")
    require(private.stat().st_dev == inbox.stat().st_dev, "inbox and private must share a filesystem")
    with (private / "relay.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending.mkdir(exist_ok=True)
        require(not pending.is_symlink(), "invalid pending directory")
        drive = Proton(args.cli, PurePosixPath(args.remote), private, args.reserve_mib)
        db = sqlite3.connect(private / "receipts.sqlite")
        try:
            budget = args.recent_gb and args.recent_gb * 10**9
            limit = args.max_pending_gb and args.max_pending_gb * 10**9
            skip_idle = False
            while True:
                try:
                    run(drive, db, inbox, pending, budget, limit, skip_idle)
                    skip_idle = True
                    delay = args.watch_seconds
                except ERRORS as exc:
                    if not args.watch_seconds:
                        raise
                    delay = max(args.watch_seconds, 900)
                    skip_idle = False
                    print(f"Relay paused for {delay}s: {exc}", file=sys.stderr)
                if not delay:
                    break
                time.sleep(delay)
        finally:
            db.close()


if __name__ == "__main__":
    try:
        main()
    except ERRORS as e:
        sys.exit(f"Relay stopped: {e}")
