"""Serve the SteadyFrame local app and its render jobs."""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from stabilizer import MODES, RESOLUTIONS, VideoError, stabilize

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_UPLOAD = 2 * 1024**3
BLOCK = 1024**2
EXPIRY = 2 * 60 * 60
JOB_ROUTE = re.compile(r"/api/jobs/([0-9a-f]{32})(/video)?")
IO_ERRORS = (BrokenPipeError, ConnectionResetError, TimeoutError)


class Jobs:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.entries = {}
        self.lock = threading.Lock()
        self.render_slot = threading.Lock()

    def prune(self):
        with self.lock:
            expired = [
                job_id for job_id, entry in self.entries.items()
                if entry.get("expires", float("inf")) <= time.monotonic()
            ]
            for job_id in expired:
                del self.entries[job_id]
                shutil.rmtree(self.folder / job_id, ignore_errors=True)

    def run(self, job_id, folder, resolution, mode):
        def report(stage, percent):
            with self.lock:
                self.entries[job_id] = {"state": "processing", "stage": stage, "percent": percent}

        try:
            stabilize(folder, resolution, mode, report)
            result = {"state": "done"}
        except VideoError as exc:
            result = {"state": "error", "error": str(exc)}
        except OSError as exc:
            print(f"Render error: {exc}", flush=True)
            result = {"state": "error", "error": "Could not read or write the video. Check free disk space."}
        finally:
            try:
                for file in folder.iterdir():
                    if file.name != "stabilized.mp4":
                        file.unlink(missing_ok=True)
            except OSError as exc:
                print(f"Temporary file cleanup failed: {exc}", flush=True)
            finally:
                self.render_slot.release()

        if result["state"] == "error":
            shutil.rmtree(folder, ignore_errors=True)
        with self.lock:
            self.entries[job_id] = {**result, "expires": time.monotonic() + EXPIRY}


class LocalServer(ThreadingHTTPServer):
    def service_actions(self):
        self.jobs.prune()


class AppHandler(BaseHTTPRequestHandler):
    timeout = 60

    def send_json(self, status, value):
        self.send_bytes(status, "application/json", json.dumps(value).encode())

    def send_bytes(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def local_request(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"} and (
            origin is None or origin == f"http://{host}"
        )

    def do_POST(self):
        with suppress(*IO_ERRORS):
            self.upload()

    def upload(self):
        if not self.local_request():
            return self.send_json(403, {"error": "Open the app from its local address."})
        url = urlsplit(self.path)
        if url.path != "/api/jobs":
            return self.send_json(404, {"error": "Page not found."})
        options = parse_qs(url.query, keep_blank_values=True)
        resolution = options.get("resolution", ["source"])[0]
        mode = options.get("mode", ["auto"])[0]
        if resolution not in RESOLUTIONS or mode not in MODES:
            return self.send_json(400, {"error": "Choose a valid processing mode and export resolution."})
        if self.headers.get("Content-Type") != "application/octet-stream":
            return self.send_json(400, {"error": "Invalid video upload."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_UPLOAD:
            return self.send_json(413, {"error": "Choose a video smaller than or equal to 2 GB."})

        jobs = self.server.jobs
        if not jobs.render_slot.acquire(blocking=False):
            return self.send_json(409, {"error": "Another video is processing. Try again when it finishes."})

        job_id = uuid.uuid4().hex
        folder = jobs.folder / job_id
        launched = False
        try:
            folder.mkdir()
            with (folder / "source.video").open("wb") as target:
                while length:
                    chunk = self.rfile.read(min(BLOCK, length))
                    if not chunk:
                        return self.send_json(400, {"error": "The video upload was incomplete."})
                    target.write(chunk)
                    length -= len(chunk)
            with jobs.lock:
                jobs.entries[job_id] = {"state": "processing", "stage": "Reading video", "percent": 0}
            threading.Thread(target=jobs.run, args=(job_id, folder, resolution, mode)).start()
            launched = True
        except IO_ERRORS:
            raise
        except OSError:
            return self.send_json(500, {"error": "Could not save the upload. Check free disk space."})
        finally:
            if not launched:
                shutil.rmtree(folder, ignore_errors=True)
                jobs.render_slot.release()
        self.send_json(202, {"id": job_id})

    def do_GET(self):
        with suppress(*IO_ERRORS):
            self.get_resource()

    def get_resource(self):
        if not self.local_request():
            return self.send_json(403, {"error": "Open the app from its local address."})
        url = urlsplit(self.path)
        path = url.path
        if path in ASSETS:
            filename, mime = ASSETS[path]
            return self.send_bytes(200, mime, (WEB / filename).read_bytes())

        match = JOB_ROUTE.fullmatch(path)
        if not match:
            return self.send_json(404, {"error": "Page not found."})
        job_id, video = match.groups()
        jobs = self.server.jobs
        with jobs.lock:
            entry = jobs.entries.get(job_id, {})
            if video and entry.get("state") == "done":
                # Open while holding the lock so cleanup cannot remove the file first.
                source = (jobs.folder / job_id / "stabilized.mp4").open("rb")
            else:
                source = None
        if source:
            with source:
                filename = parse_qs(url.query).get("download", [None])[0]
                return self.send_video(source, filename)
        if entry and not video:
            return self.send_json(200, {key: value for key, value in entry.items() if key != "expires"})
        self.send_json(404, {"error": "This result expired or is unavailable. Stabilize the video again."})

    def send_video(self, source, filename):
        size = source.seek(0, 2)
        start, end = 0, size - 1
        request_range = self.headers.get("Range")
        if request_range:
            match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", request_range)
            if match and any(match.groups()):
                first, last = match.groups()
                start = int(first) if first else max(0, size - int(last))
                if first and last:
                    end = min(end, int(last))
            if not match or not any(match.groups()) or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return

        remaining = end - start + 1
        self.send_response(206 if request_range else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(remaining))
        if filename:
            safe_name = re.sub(r"[/\\\x00-\x1f\x7f]", "_", filename)[:250]
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(safe_name, safe='')}")
        if request_range:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        source.seek(start)
        while remaining:
            data = source.read(min(BLOCK, remaining))
            self.wfile.write(data)
            remaining -= len(data)


def main():
    parser = argparse.ArgumentParser(description="Run the SteadyFrame local video stabilizer.")
    parser.add_argument("--port", type=int, default=8789)
    args = parser.parse_args()
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        parser.exit(1, "Install FFmpeg and FFprobe and add them to PATH.\n")
    filters = subprocess.check_output(["ffmpeg", "-hide_banner", "-filters"], text=True)
    encoders = subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"], text=True)
    if not all(name in filters for name in ("vidstabdetect", "vidstabtransform")) or "libx264" not in encoders:
        parser.exit(1, "Install an FFmpeg build with libvidstab and libx264.\n")

    with tempfile.TemporaryDirectory(prefix="steadyframe-") as folder:
        with LocalServer(("127.0.0.1", args.port), AppHandler) as server:
            server.jobs = Jobs(folder)
            print(f"SteadyFrame is ready at http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                # Let the active upload or render release its files before removing the directory.
                with server.jobs.render_slot:
                    pass


if __name__ == "__main__":
    main()
