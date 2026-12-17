"""Offline relay tests. No credentials, Drive executable or network access needed."""

import contextlib
import io
from pathlib import Path, PurePosixPath
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import relay


ROOT = PurePosixPath("/my-files/Glovebox")
SAVED = "SavedClips/2026-05-06_07-08-09/2026-05-06_07-08-09-front.mp4"
SENTRY = "EncryptedClips/SentryClips/2026-05-06_07-08-09/event.json"
OLD = "RecentClips/2026-05-04/2026-05-04_07-08-09-front.mp4"
NEW = "RecentClips/2026-05-05_07-08-09-back.mp4"


class MockProton(relay.Proton):
    """Exercise the CLI adapter using the documented CLI 0.9 JSON shapes."""

    def __init__(self, private):
        super().__init__("unused", ROOT, private)
        self.nodes = {}
        self.files = {}
        self.trashed = []
        self.create(ROOT)

    def create(self, path, data=None):
        node = {
            "uid": "v" * 22 + f"~{len(self.nodes):022d}",
            "type": "folder" if data is None else "file",
            "name": {"ok": True, "value": path.name},
        }
        if data is not None:
            self.files[path] = data
            node["activeRevision"] = {"claimedSize": len(data), "storageSize": len(data) + 60}
        self.nodes[path] = node
        return node

    def call(self, command, *args):
        if command == "info":
            if args[0] not in self.nodes:
                raise FileNotFoundError("not found")
            return self.nodes[args[0]]
        if command == "create-folder":
            return self.create(args[0] / args[1])
        if command == "upload":
            assert args[:-2] == ("-f", "skip", "-d", "skip", "-t")
            src, parent = args[-2:]
            path = parent / src.name
            if path in self.nodes:
                return {"failedItems": 0, "skippedItems": 1, "transferredItems": 0}
            self.create(path, src.read_bytes())
            return {"failedItems": 0, "skippedItems": 0, "transferredItems": 1}
        if command == "download":
            path, folder = args[-2:]
            (Path(folder) / path.name).write_bytes(self.files[path])
            return {"failedItems": 0, "skippedItems": 0, "transferredItems": 1}
        if command == "list":
            return [n for p, n in self.nodes.items() if p.parent == args[0]]
        if command == "trash":
            uid = args[0].name
            path = next(p for p, n in self.nodes.items()
                        if p.parent == args[0].parent and n["uid"] == uid)
            self.trashed.append(path)
            del self.nodes[path]
            del self.files[path]
            return [{"uid": uid, "ok": True}]
        raise AssertionError(command)


class TestRelay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.inbox, self.pending = root / "inbox", root / "private" / "pending"
        self.inbox.mkdir()
        self.pending.mkdir(parents=True)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.drive = MockProton(self.pending.parent)

    def stage(self, rel, data=b"clip"):
        path = self.inbox / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        return path

    def cycle(self, budget=None, advance=180, **kwargs):
        now = time.time() + advance
        with patch("relay.time.time", return_value=now), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            relay.run(self.drive, self.db, self.inbox, self.pending, budget, **kwargs)

    def test_eligibility_and_verified_release(self):
        ignored = [self.stage(x) for x in (OLD + ".abc.partial", "notes.txt", "other/" + SAVED)]
        self.stage(SAVED)
        self.stage(SENTRY)
        self.cycle(advance=0)
        self.assertFalse(self.drive.files)
        self.cycle()
        self.assertEqual(set(self.drive.files), {ROOT / SAVED, ROOT / SENTRY})
        self.assertTrue(all(p.exists() for p in ignored))
        self.assertEqual(list(relay.candidates(self.pending)), [])
        self.assertEqual(list(relay.candidates(self.inbox)), [])

    def test_same_size_conflict_keeps_local_and_remote(self):
        self.stage(OLD)
        self.drive.create(ROOT / OLD, b"oops")
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.cycle()
        self.assertEqual((self.pending / OLD).read_bytes(), b"clip")
        self.assertEqual(self.drive.files[ROOT / OLD], b"oops")
        self.assertFalse(list(self.drive.checks.iterdir()))

    def test_retry_after_interruption_preserves_new_arrival(self):
        self.stage(NEW)
        with patch.object(self.drive, "verify", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.cycle()
        replacement = self.stage(NEW, b"new version")
        self.cycle()
        self.assertEqual(replacement.read_bytes(), b"new version")
        self.assertFalse((self.pending / NEW).exists())
        self.assertEqual(self.drive.files[ROOT / NEW], b"clip")

    def test_local_change_during_transfer(self):
        self.stage(OLD)
        with patch.object(self.drive, "verify", side_effect=lambda *_: (self.pending / OLD).write_bytes(b"new!")), \
                self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.cycle()
        self.assertEqual((self.pending / OLD).read_bytes(), b"new!")

    def test_retention_never_targets_saved_sentry_or_preexisting_files(self):
        preexisting = "EncryptedClips/" + OLD
        self.drive.create(ROOT / preexisting, b"clip")
        for rel in (OLD, NEW, SAVED, SENTRY, preexisting):
            self.stage(rel)
        self.cycle()
        self.assertFalse(self.drive.trashed)
        self.cycle(4)
        self.assertEqual(self.drive.trashed, [ROOT / OLD])
        self.assertEqual(set(self.drive.files), {ROOT / rel for rel in (NEW, SAVED, SENTRY, preexisting)})
        catalog = dict(self.db.execute("SELECT path, digest FROM archive"))
        self.assertEqual(set(catalog), {NEW, SAVED, SENTRY, preexisting})
        self.assertEqual(catalog[SAVED], relay.hashlib.sha256(b"clip").digest())

    def test_disk_pressure_prevents_upload_then_drains(self):
        self.stage(SAVED)
        with patch("shutil.disk_usage") as usage, self.assertRaisesRegex(RuntimeError, "incomplete"):
            usage.return_value.free = self.drive.reserve + 3
            self.cycle()
        self.assertFalse(self.drive.files)
        self.assertTrue((self.pending / SAVED).exists())
        self.cycle()
        self.assertFalse((self.pending / SAVED).exists())

    def test_idle_scan_recovers_readback_without_contacting_proton(self):
        scratch = self.drive.checks / "check-thumb.png"
        scratch.mkdir(parents=True)
        (scratch / "thumb.png").write_bytes(b"interrupted")
        unrelated = self.drive.checks / "other"
        unrelated.write_bytes(b"keep")
        with patch.object(self.drive, "call", side_effect=AssertionError("idle network")):
            self.cycle(skip_idle=True)
        self.assertFalse(scratch.exists())
        self.assertTrue(unrelated.exists())

    def test_pending_limit_preserves_inbox_and_drains_on_retry(self):
        self.stage(SAVED)
        self.stage(NEW)
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.cycle(max_pending=3)
        self.assertTrue((self.inbox / SAVED).exists())
        self.assertTrue((self.inbox / NEW).exists())
        self.cycle(max_pending=4)
        self.assertEqual(set(self.drive.files), {ROOT / SAVED, ROOT / NEW})

    def test_changed_remote_prevents_trash(self):
        self.stage(OLD)
        self.stage(NEW)
        self.cycle()
        self.drive.files[ROOT / OLD] = b"oops"
        with self.assertRaisesRegex(RuntimeError, "failed readback"):
            self.cycle(4)
        self.assertFalse(self.drive.trashed)

    def test_missing_newer_remote_does_not_overprune(self):
        self.stage(OLD)
        self.stage(NEW)
        self.cycle()
        del self.drive.nodes[ROOT / NEW]
        self.cycle(4)
        self.assertFalse(self.drive.trashed)

    def test_proton_error_redacted(self):
        error = subprocess.CompletedProcess([], 1, b"private stdout", b"private stderr")
        with patch("subprocess.run", return_value=error) as call, self.assertRaises(RuntimeError) as exc:
            relay.Proton("proton-drive", ROOT, self.pending).call("info", ROOT)
        self.assertNotIn("private", str(exc.exception))
        self.assertEqual(call.call_args.args[0], ["proton-drive", "filesystem", "info", str(ROOT), "--json"])

    def test_different_proton_root_blocks_new_transfers(self):
        self.cycle()
        self.drive.create(ROOT)
        self.stage(SENTRY)
        with self.assertRaisesRegex(RuntimeError, "destination changed"):
            self.cycle()
        self.assertTrue((self.inbox / SENTRY).exists())

    def test_failed_trash_keeps_receipt_for_retry(self):
        self.stage(NEW)
        self.stage(OLD)
        self.cycle()
        call = self.drive.call

        def fail_trash(command, *args):
            if command == "trash":
                return [{"uid": args[0].name, "ok": False}]
            return call(command, *args)

        with patch.object(self.drive, "call", side_effect=fail_trash), \
                self.assertRaisesRegex(RuntimeError, "trash failed"):
            self.cycle(4)
        self.cycle(4)
        self.assertEqual(self.drive.trashed, [ROOT / OLD])

    def test_reject_multiple_links(self):
        path = self.stage(NEW)
        (self.inbox / "unrelated").hardlink_to(path)
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.cycle()
        self.assertFalse(self.drive.files)
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
