"""Exercise the archive viewer against the relay's simulated Proton Drive CLI."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from library import Library
from test_relay import MockProton, ROOT, OLD, NEW, SAVED, SENTRY


class ReadOnlyDrive(MockProton):
    def __init__(self, private):
        super().__init__(private)
        self.calls = []

    def add(self, rel, data=b"abcd"):
        path = ROOT / rel
        for parent in reversed(path.parents):
            if ROOT in parent.parents and parent not in self.nodes:
                self.create(parent)
        return self.create(path, data)

    def call(self, command, *args):
        if command not in ("info", "list", "download"):
            raise AssertionError(f"unexpected write {command}")
        self.calls.append((command, *args))
        return super().call(command, *args)


class TestLibrary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.private = Path(temp.name)
        self.drive = ReadOnlyDrive(self.private)
        self.drive.add(OLD)
        self.drive.add(NEW)
        self.cache = self.private / "cache"
        self.library = Library(self.drive, cache_dir=self.cache, max_bytes=6, refresh_seconds=0)

    def receipt(self, rel, delete=False):
        db_path = self.private / "receipts.sqlite"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS destination (uid TEXT PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO destination VALUES (?)", (self.drive.nodes[ROOT]["uid"],))
            db.execute("CREATE TABLE IF NOT EXISTS archive (path TEXT PRIMARY KEY,uid TEXT,size INTEGER,digest BLOB)")
            if delete:
                db.execute("DELETE FROM archive WHERE path=?", (rel,))
            else:
                data = self.drive.files[ROOT / rel]
                db.execute("INSERT INTO archive VALUES (?,?,?,?)",
                           (rel, self.drive.nodes[ROOT / rel]["uid"], len(data), hashlib.sha256(data).digest()))

    def test_discovery_filters_unrelated_folders_and_does_not_fetch_bytes(self):
        self.drive.add(SAVED)
        self.drive.add(SENTRY)
        self.drive.add(SENTRY.removeprefix("EncryptedClips/"))
        self.drive.add("Other/" + SAVED)
        self.drive.add("RecentClips/unrelated/a.mp4")
        self.drive.add(OLD + ".partial")
        self.drive.add("RecentClips/ignored.mp4")["name"]["value"] = "."
        self.drive.add("RecentClips/not-a-clip")["name"]["value"] = "../outside"
        self.assertEqual({r["path"] for r in self.library.files()},
                         {OLD, NEW, SAVED, SENTRY, SENTRY.removeprefix("EncryptedClips/")})
        self.assertFalse(any(c[0] == "download" for c in self.drive.calls))
        self.assertNotIn(("list", ROOT / "Other"), self.drive.calls)
        self.assertNotIn(("list", ROOT / "RecentClips/unrelated"), self.drive.calls)
        self.drive.calls.clear()
        for rel in (OLD + ".partial", "../" + OLD, "/" + OLD, "Other/" + SAVED, NEW.replace("/", "//")):
            with self.assertRaises(FileNotFoundError), self.library.open(rel):
                self.fail("invalid path accepted")
        self.assertFalse(self.drive.calls)

    def test_receipts_incremental_refresh_restart_and_repair(self):
        self.receipt(OLD)
        self.assertEqual(self.library.files(), [{"path": NEW, "size": 4}, {"path": OLD, "size": 4}])
        self.drive.calls.clear()
        self.drive.add(SAVED)
        self.drive.add(SENTRY)
        self.receipt(SAVED)
        self.receipt(OLD, delete=True)
        del self.drive.nodes[ROOT / OLD]
        reopened = Library(self.drive, refresh_seconds=0)
        self.assertEqual({r["path"] for r in reopened.files()}, {NEW, SAVED})
        self.assertFalse(any(c[0] == "list" for c in self.drive.calls))
        del self.drive.nodes[ROOT / SAVED]  # external change, old receipt still present
        reopened.files(refresh=True)
        self.assertEqual({r["path"] for r in reopened.files()}, {NEW, SENTRY})
        self.drive.create(ROOT)
        with self.assertRaisesRegex(RuntimeError, "destination"):
            reopened.files()

    def test_failed_refresh_preserves_existing_catalog(self):
        original = self.library.files()
        self.drive.nodes[ROOT / NEW]["activeRevision"]["claimedSize"] = -1
        with self.assertRaisesRegex(RuntimeError, "size"):
            self.library.files(refresh=True)
        self.assertEqual(self.library.files(), original)

    def test_bad_sha_and_truncation_leave_no_download(self):
        self.receipt(OLD)
        self.drive.files[ROOT / OLD] = b"oops"
        self.drive.files[ROOT / NEW] = b"x"
        for rel, msg in ((OLD, "checksum"), (NEW, "incomplete")):
            with self.assertRaisesRegex(RuntimeError, msg), self.library.open(rel):
                self.fail("served corrupted bytes")
        self.assertFalse(list(self.cache.iterdir()))

    def test_reindex_keeps_known_hash_when_new_revision_changes_size(self):
        self.receipt(OLD)
        self.library.files()
        self.drive.files[ROOT / OLD] = b"short"
        self.drive.nodes[ROOT / OLD]["activeRevision"]["claimedSize"] = 5
        self.library.files(refresh=True)
        with self.assertRaisesRegex(RuntimeError, "checksum"), self.library.open(OLD):
            self.fail("unverified revision accepted")

    def test_in_use_files_are_pinned_then_evicted_for_space(self):
        with self.library.open(OLD) as path:
            with self.assertRaisesRegex(RuntimeError, "cache full"), self.library.open(NEW):
                self.fail("overcommitted playback storage")
            self.assertEqual(path.read_bytes(), b"abcd")
        with self.library.open(NEW) as other:
            self.assertFalse(path.exists())
            self.assertEqual(other.read_bytes(), b"abcd")
            with patch("library.time.monotonic", return_value=10**12):
                self.library.cleanup()
                self.assertTrue(other.exists())
        with patch("library.time.monotonic", return_value=10**12):
            self.library.cleanup()
        self.assertFalse(other.exists())

    def test_concurrent_reads_share_one_download(self):
        def read():
            with self.library.open(OLD) as path:
                return path.read_bytes()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda _: read(), range(4))), [b"abcd"] * 4)
        self.assertEqual(sum(c[0] == "download" for c in self.drive.calls), 1)

    def test_oversized_and_changed_files_refused_before_download(self):
        self.drive.add(SAVED, b"too long")
        self.library.files()
        self.drive.add(NEW, b"oops")
        for rel, msg in ((SAVED, "exceeds"), (NEW, "changed")):
            with self.assertRaisesRegex(RuntimeError, msg), self.library.open(rel):
                self.fail("unexpected file accepted")
        self.assertFalse(any(c[0] == "download" for c in self.drive.calls))

    def test_startup_removes_previous_playback_without_touching_other_files(self):
        other = self.cache / "untouched"
        other.write_bytes(b"private")
        with self.library.open(OLD) as path:
            self.assertTrue(path.exists())
        del self.library
        Library(self.drive, cache_dir=self.cache)
        self.assertFalse(path.exists())
        self.assertEqual(other.read_bytes(), b"private")

    @unittest.skipUnless(os.name == "posix", "Linux playback directory lock")
    def test_prevent_second_viewer_startup_during_playback(self):
        with self.library.open(OLD) as path:
            with self.assertRaisesRegex(RuntimeError, "exclusively lock"):
                Library(self.drive, cache_dir=self.cache)
            self.assertEqual(path.read_bytes(), b"abcd")


if __name__ == "__main__":
    unittest.main()
