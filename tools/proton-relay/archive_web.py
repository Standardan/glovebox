"""Read-only Glovebox library for a private HTTPS reverse proxy."""

from contextlib import ExitStack
import argparse
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import threading
import time

from werkzeug.exceptions import HTTPException, NotFound, MethodNotAllowed
from werkzeug.utils import send_file
from werkzeug.wrappers import Request, Response

from relay import EVENT, RECENT, STAMP, Proton

UI = Path(__file__).resolve().parents[2] / "internal/web/ui"
STATIC = {"app.js", "routes.js", "road-vector.js", "roads.js", "telemetry.js", "style.css", "routes.css", "logo.svg"}
KINDS = {"SavedClips": "saved", "SentryClips": "sentry"}
MEDIA = "/media/archive/TeslaCam/"
TELEMETRY = "/api/telemetry/archive/TeslaCam/"


def video(rel):
    return (rel.endswith(".mp4")
            and (RECENT.fullmatch(rel) or EVENT.fullmatch(rel)))


def timestamp(stamp):
    return stamp[:10] + "T" + stamp[11:].replace("-", ":")


def catalog(files, kind, event_id=None, encrypted=False):
    """Produce the same camera groups as the onboard API, without fetching media."""
    groups = {}
    for entry in files:
        rel = entry["path"]
        if not video(rel):
            continue
        locked = rel.startswith("EncryptedClips/")
        if event_id and locked != encrypted:
            continue
        folder, sub, *rest = rel.removeprefix("EncryptedClips/").split("/")
        if kind == "recent":
            if folder != "RecentClips":
                continue
            key = ""
        else:
            if KINDS.get(folder) != kind or (event_id and event_id != sub):
                continue
            key = sub
        name = rest[-1] if rest else sub
        start = timestamp(name[:19])
        camera = name[20:-4]
        clips = groups.setdefault((key, locked), {})
        clip = clips.setdefault(start, {"start": start, "cameras": {}, "encrypted": locked})
        clip["cameras"][camera] = {
            "snapshot": "archive", "path": "TeslaCam/" + rel, "size": entry["size"],
        }
    if kind == "recent":
        return sorted((c for group in groups.values() for c in group.values()),
                      key=lambda c: c["start"], reverse=True)
    events = []
    for key, locked in sorted(groups, reverse=True):
        clips = groups[key, locked]
        event = {"id": key, "time": timestamp(key), "kind": kind, "encrypted": locked}
        if event_id:
            return dict(event, clips=[clips[k] for k in sorted(clips)])
        events.append(dict(event, clips=len(clips),
                           cameras=sorted({c for clip in clips.values() for c in clip["cameras"]})))
    if event_id:
        raise NotFound()
    return events


def as_json(value):
    return Response(json.dumps(value, separators=(",", ":")), mimetype="application/json")


class Website:
    def __init__(self, library, password, helper="clip-telemetry", ui=UI):
        self.library, self.password, self.helper, self.ui = library, password, helper, ui
        self.extractions = threading.BoundedSemaphore(2)
        html = (ui / "index.html").read_text(encoding="utf-8")
        html = html.replace('<html lang="en">', '<html lang="en" data-archive>')
        for script in ("agekey.js", "setup.js"):
            html = html.replace(f'<script src="{script}"></script>', "")
        self.page = html

    def read(self, request):
        auth = request.authorization
        if (not auth or auth.type != "basic" or auth.username != "glovebox"
                or not hmac.compare_digest((auth.password or "").encode(), self.password)):
            return Response("Sign in to Glovebox", 401,
                            {"WWW-Authenticate": 'Basic realm="Glovebox", charset="UTF-8"'})
        if request.method not in ("GET", "HEAD"):
            raise MethodNotAllowed(valid_methods=["GET", "HEAD"])
        path = request.path
        if path == "/":
            return Response(self.page, mimetype="text/html")
        if path[1:] in STATIC:
            return send_file(self.ui / path[1:], request.environ)
        if path == "/api/recent":
            return as_json(catalog(self.library.files(), "recent"))
        if path == "/api/events" and request.args.get("kind") in KINDS.values():
            return as_json(catalog(self.library.files(), request.args["kind"]))
        match = re.fullmatch(rf"/api/events/(saved|sentry)/({STAMP})", path)
        if match:
            return as_json(catalog(self.library.files(), *match.groups(),
                                   encrypted=request.args.get("encrypted") == "1"))
        if path.startswith(TELEMETRY) and video(rel := path[len(TELEMETRY):]):
            if rel.startswith("EncryptedClips/"):
                raise NotFound()
            cmd = [self.helper]
            if request.args.get("route") == "1":
                cmd.append("--route")
            with self.extractions, self.library.open(rel) as local:
                result = subprocess.run([*cmd, str(local)], stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=60, check=True)
                return Response(result.stdout, mimetype="application/json")
        if path.startswith(MEDIA) and video(rel := path[len(MEDIA):]):
            # Hold the lease until streaming finishes or the client disconnects.
            with ExitStack() as leases:
                local = leases.enter_context(self.library.open(rel))
                response = send_file(local, request.environ, mimetype="video/mp4",
                                     conditional=True, etag=False,
                                     as_attachment=rel.startswith("EncryptedClips/") or request.args.get("download") == "1",
                                     download_name=PurePosixPath(rel).name)
                response.direct_passthrough = False
                response.call_on_close(leases.pop_all().close)
                return response
        raise NotFound()

    @Request.application
    def __call__(self, request):
        try:
            response = self.read(request)
        except HTTPException as exc:
            response = exc.get_response(request.environ)
        except FileNotFoundError:
            response = Response("Recording unavailable.", 404)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, sqlite3.Error,
                subprocess.SubprocessError) as exc:
            print("Archive unavailable:", type(exc).__name__, flush=True)
            response = Response("Archive temporarily unavailable. Check the relay login and storage.", 503)
        response.headers.update({
            "Cache-Control": "private, no-store", "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                       "img-src 'self' data: https://tile.openstreetmap.org; "
                                       "connect-src 'self' https://tiles.openfreemap.org; "
                                       "frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        })
        return response


def reap(library):
    while True:
        time.sleep(60)
        try:
            library.cleanup()
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            print("Cache cleanup failed:", type(exc).__name__, flush=True)


def main():
    from library import Library
    from waitress import serve

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--root", type=Path, default=Path("/srv/glovebox"))
    parser.add_argument("--cache", type=Path, default=Path("/playback"))
    parser.add_argument("--remote", default="/my-files/Glovebox")
    parser.add_argument("--password-file", type=Path, default=Path("/run/secrets/viewer_password"))
    parser.add_argument("--cli", default="/usr/local/bin/proton-drive")
    parser.add_argument("--refresh", action="store_true", help="reindex existing Proton files and exit")
    args = parser.parse_args()
    os.umask(0o077)
    if not re.fullmatch(r"/my-files(?:/[A-Za-z0-9_-][A-Za-z0-9_ -]*)+", args.remote):
        parser.error("use a dedicated /my-files subfolder")
    drive = Proton(args.cli, PurePosixPath(args.remote), args.root / "private")
    library = Library(drive, cache_dir=args.cache, max_bytes=2_000_000_000, idle_seconds=900)
    if args.refresh:
        print(f"Indexed {len(library.files(refresh=True))} files")
        return
    password = args.password_file.read_bytes().rstrip(b"\r\n")
    if len(password) < 16 or not all(33 <= c <= 126 for c in password):
        parser.error("set a separate viewer password of at least 16 printable ASCII characters without spaces")
    threading.Thread(target=reap, args=(library,), daemon=True).start()
    serve(Website(library, password), host=args.host, port=args.port, threads=8, connection_limit=48,
          max_request_body_size=1024, outbuf_high_watermark=262144, outbuf_overflow=524288,
          channel_timeout=600, expose_tracebacks=False)


if __name__ == "__main__":
    main()
