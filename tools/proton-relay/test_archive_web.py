from contextlib import closing, contextmanager
from pathlib import Path
import tempfile
import sqlite3
import time
import unittest
from unittest.mock import patch
from werkzeug.test import Client
from archive_web import Website, MEDIA, TELEMETRY
from library import Library
from relay import run
from test_relay import MockProton

ID = "2026-12-10_09-37-30"
FRONT = f"{ID}-front.mp4"
REC = f"RecentClips/2026-12-10/{FRONT}"
SAVED = f"SavedClips/{ID}/{FRONT}"
AUTH = ("glovebox", "sample-for-tests")


class Stub:
    def __init__(self, path):
        self.path = path
        self.reading = 0
        self.calls = 0

    def files(self):
        return [{"path": f, "size": 10} for f in
                [REC, SAVED, "EncryptedClips/" + SAVED, SAVED.replace("front", "back"),
                 SAVED.replace("SavedClips", "SentryClips"), "unrelated.mp4"]]

    @contextmanager
    def open(self, rel):
        if not any(f["path"] == rel for f in self.files()):
            raise FileNotFoundError()
        self.calls += 1
        self.reading += 1
        try:
            yield self.path
        finally:
            self.reading -= 1


class WebTest(unittest.TestCase):
    def test_relay_to_browser(self):
        with tempfile.TemporaryDirectory() as base:
            private = Path(base)
            inbox, pending = private / "inbox", private / "pending"
            src = inbox / SAVED
            pending.mkdir()
            src.parent.mkdir(parents=True)
            src.write_bytes(b"original video")
            proton = MockProton(private)
            library = Library(proton, idle_seconds=0, refresh_seconds=0)
            browser = Client(Website(library, AUTH[1].encode()))
            self.assertEqual(browser.get("/api/events?kind=saved", auth=AUTH).json, [])
            with closing(sqlite3.connect(private / "receipts.sqlite")) as db, \
                    patch("relay.time.time", return_value=time.time() + 180):
                run(proton, db, inbox, pending, None)
            self.assertFalse(src.exists() or (pending / SAVED).exists())
            event = browser.get("/api/events/saved/" + ID, auth=AUTH).json
            item = event["clips"][0]["cameras"]["front"]
            response = browser.get("/media/archive/" + item["path"], auth=AUTH)
            self.assertEqual(response.data, b"original video")
            response.close()
            self.assertEqual(list(private.rglob("*.mp4")), [])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / FRONT
        path.write_bytes(b"0123456789")
        self.source = Stub(path)
        self.client = Client(Website(self.source, AUTH[1].encode()))

    def get(self, path, **kwargs):
        return self.client.get(path, auth=AUTH, **kwargs)

    def test_boundary(self):
        for path in ["/", MEDIA + REC, TELEMETRY + REC, "/api/events?kind=saved"]:
            self.assertEqual(self.client.get(path).status_code, 401)
        for path in ["/wifi/", "/api/wifi", "/api/setup", "/setup.js", MEDIA + "../other",
                     MEDIA + SAVED.replace("front", "unknown"), "/api/events?kind=other"]:
            self.assertEqual(self.get(path).status_code, 404)
        self.assertEqual(self.client.post("/api/recent", auth=AUTH).status_code, 405)
        page = self.get("/").text
        self.assertIn("data-archive", page)
        self.assertNotIn("setup.js", page)
        self.assertEqual(self.source.calls, 0)

    def test_lists_need_no_video(self):
        self.assertEqual(len(self.get("/api/events?kind=saved").json), 2)
        self.assertEqual(self.get("/api/events?kind=sentry").json[0]["id"], ID)
        self.assertEqual(self.get("/api/recent").json[0]["start"], "2026-12-10T09:37:30")
        detail = self.get("/api/events/saved/" + ID).json
        self.assertEqual(set(detail["clips"][0]["cameras"]), {"front", "back"})
        self.assertTrue(self.get("/api/events/saved/" + ID + "?encrypted=1").json["encrypted"])
        self.assertEqual(self.source.calls, 0)

    def test_streaming(self):
        response = self.get(MEDIA + REC, headers={"Range": "bytes=3-5"}, buffered=False)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.headers["Content-Range"], "bytes 3-5/10")
        self.assertEqual(self.source.reading, 1)
        self.assertEqual(response.data, b"345")
        response.close()
        self.assertEqual(self.source.reading, 0)
        self.assertEqual(self.get(MEDIA + REC, headers={"Range": "bytes=25-"}).status_code, 416)
        self.assertEqual(self.source.reading, 0)
        response = self.get(MEDIA + "EncryptedClips/" + SAVED)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        response.close()
        self.assertEqual(self.source.reading, 0)

    @patch("archive_web.subprocess.run")
    def test_telemetry(self, run):
        run.return_value.stdout = b"[[0,1,2]]"
        self.assertEqual(self.get(TELEMETRY + REC + "?route=1").json, [[0, 1, 2]])
        self.assertIn("--route", run.call_args.args[0])
        self.assertEqual(self.get(TELEMETRY + "EncryptedClips/" + SAVED).status_code, 404)
        self.assertEqual(self.source.reading, 0)
