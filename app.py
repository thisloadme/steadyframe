"""Serve the SteadyFrame local app and its render jobs."""

import argparse
import json
import os
import re
import shutil
import getpass
import ipaddress
import subprocess
import threading
import time
import uuid
from contextlib import suppress
from html import escape
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from stabilizer import MODES, RESOLUTIONS, VideoError, stabilize
from metrics import Metrics
from database import Database
import psycopg

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/privacy": ("privacy.html", "text/html; charset=utf-8"),
    "/favicon.png": ("favicon.png", "image/png"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/admin": ("admin.html", "text/html; charset=utf-8"),
    "/admin.css": ("admin.css", "text/css; charset=utf-8"),
    "/admin.js": ("admin.js", "text/javascript; charset=utf-8"),
    "/account.js": ("account.js", "text/javascript; charset=utf-8"),
}
MAX_UPLOAD = 500_000_000
BLOCK = 1024**2
RETENTION = 24 * 60 * 60
JOB_ID = re.compile(r"[0-9a-f]{32}")
JOB_ROUTE = re.compile(r"/api/jobs/([0-9a-f]{32})(/video)?")
JOB_LOG_ROUTE = re.compile(r"/api/jobs/[0-9a-f]{32}(?:/video|/delete)?")
IO_ERRORS = (BrokenPipeError, ConnectionResetError, TimeoutError)


class Jobs:
    def __init__(self, folder, db):
        self.folder = Path(folder)
        self.entries = {}
        self.lock = threading.Lock()
        self.render_slot = threading.Lock()
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = db
        self.metrics = Metrics(db)
        self.metrics.import_legacy(self.folder / "metrics.sqlite3")

    def remove_orphans(self):
        self.db.recover()
        for folder in self.folder.iterdir():
            if not JOB_ID.fullmatch(folder.name):
                continue
            job = self.db.job(folder.name)
            if not job or job["state"] != "done" or not job["available"]:
                shutil.rmtree(folder)
                if job:
                    self.db.deleted(folder.name)
        with self.db.connect() as conn:
            completed = conn.execute("SELECT id FROM video_jobs WHERE state='done' AND deleted_at IS NULL").fetchall()
        for job in completed:
            if not (self.folder / job["id"] / "stabilized.mp4").is_file():
                self.db.deleted(job["id"])

    def prune(self, now):
        with self.lock:
            for row in self.db.expired():
                job_id = row["id"]
                try:
                    shutil.rmtree(self.folder / job_id)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    print(f"Expired video cleanup will retry: {exc}", flush=True)
                    continue
                self.db.deleted(job_id)
                self.entries.pop(job_id, None)

    def run(self, job_id, folder, resolution, mode, deadline):
        started = time.monotonic()

        def report(stage, percent):
            with self.lock:
                self.entries[job_id].update(stage=stage, percent=percent)

        result = {"state": "error", "error": "Could not process the video."}

        try:
            self.metrics.record(started=1, upload_bytes=(folder / "source.video").stat().st_size,
                                **{f"mode_{mode}": 1, f"resolution_{resolution}": 1})
            stabilize(folder, resolution, mode, report, deadline)
            result = {"state": "done"}
        except VideoError as exc:
            result = {"state": "error", "error": str(exc)}
        except OSError as exc:
            print(f"Render error: {exc}", flush=True)
            result = {"state": "error", "error": "Could not read or write the video. Check free disk space."}
        finally:
            try:
                if result["state"] == "done":
                    for file in folder.iterdir():
                        if file.name != "stabilized.mp4":
                            file.unlink(missing_ok=True)
                else:
                    shutil.rmtree(folder)
            except FileNotFoundError:
                pass
            except OSError as exc:
                print(f"Temporary file cleanup failed: {exc}", flush=True)
                result = {"state": "error", "error": "Could not finish temporary file cleanup. Try again."}
            finally:
                elapsed_ms = round((time.monotonic() - started) * 1000)
                if result["state"] == "done":
                    self.metrics.record(success=1, success_ms=elapsed_ms)
                else:
                    self.metrics.record(failed=1)
                try:
                    self.db.job_state(job_id, result["state"], result.get("error"))
                finally:
                    with self.lock:
                        self.entries.pop(job_id, None)
                    self.render_slot.release()


class LocalServer(ThreadingHTTPServer):
    next_cleanup = 0

    def service_actions(self):
        now = time.monotonic()
        if now >= self.next_cleanup:
            try:
                self.jobs.prune(now)
            except psycopg.Error as exc:
                print(f"Cleanup will retry: {exc}", flush=True)
            self.next_cleanup = now + 15


class AppHandler(BaseHTTPRequestHandler):
    timeout = 60

    def send_json(self, status, value):
        self.send_bytes(status, "application/json", json.dumps(value, default=lambda item: item.isoformat()).encode())

    def send_bytes(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if hasattr(self, "session_cookie"):
            self.send_header("Set-Cookie", self.session_cookie)
        if mime == "application/json":
            self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def allowed_request(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            return origin is None or origin == f"http://{host}"
        return bool(host) and host == self.server.public_host and (origin is None or origin == self.server.public_url)

    def log_request(self, code="-", size="-"):
        path = urlsplit(self.path).path
        if JOB_LOG_ROUTE.fullmatch(path):
            path = "/api/jobs/[job]"
        self.log_message('"%s %s %s" %s %s', self.command, path, self.request_version, code, size)

    def do_POST(self):
        with suppress(*IO_ERRORS):
            try:
                if urlsplit(self.path).path == "/api/jobs":
                    self.upload()
                else:
                    self.account_action()
            except psycopg.Error:
                self.send_json(503, {"error": "Service temporarily unavailable."})

    @property
    def db(self):
        return self.server.jobs.db

    def token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return cookie["steadyframe"].value if "steadyframe" in cookie else None
        except CookieError:
            return None

    def account(self):
        return self.db.account(self.token())

    def guest_key(self):
        address = self.client_address[0]
        if self.server.trust_proxy:
            address = self.headers.get("X-Real-IP", address)
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            ip = ipaddress.ip_address(self.client_address[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return self.db.guest_key(ip.compressed)

    def set_session(self, token, age=2592000):
        secure = "; Secure" if self.server.public_url.startswith("https://") else ""
        self.session_cookie = f"steadyframe={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}"

    def body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192 or self.headers.get("Content-Type") != "application/json":
                raise ValueError()
            value = json.loads(self.rfile.read(size))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, UnicodeError):
            return {}

    def account_action(self):
        if not self.allowed_request():
            return self.send_json(403, {"error": "Invalid request origin."})
        path = urlsplit(self.path).path
        if path in {"/api/register", "/api/login"}:
            if not self.db.allow_auth_attempt(self.guest_key()):
                return self.send_json(429, {"error": "Too many attempts. Try again in a minute."})
            body = self.body()
            email, password = body.get("email"), body.get("password")
            if not isinstance(email, str) or not isinstance(password, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip()) or len(email) > 254 or not 8 <= len(password) <= 128:
                return self.send_json(400, {"error": "Enter a valid email and a password of 8–128 characters."})
            email = email.strip().lower()
            if path == "/api/register":
                try:
                    account_id = self.db.create_account(email, password)
                except psycopg.errors.UniqueViolation:
                    return self.send_json(409, {"error": "An account already exists for this email."})
            else:
                account_id = self.db.authenticate(email, password)
                if not account_id:
                    return self.send_json(401, {"error": "Invalid email or password."})
            self.db.logout(self.token())
            self.set_session(self.db.session(account_id))
            return self.send_json(200, {"ok": True})
        if path == "/api/logout":
            self.db.logout(self.token())
            self.set_session("", 0)
            return self.send_json(200, {"ok": True})
        account = self.account()
        if not account:
            return self.send_json(401, {"error": "Sign in first."})
        if path == "/api/upgrade":
            self.db.upgrade_request(account["id"])
            return self.send_json(200, {"ok": True})
        if path == "/api/admin/plan" and account["is_admin"]:
            body = self.body()
            if type(body.get("id")) is not int or type(body.get("active")) is not bool:
                return self.send_json(400, {"error": "Invalid plan change."})
            if not self.db.set_pro(body["id"], body["active"]):
                return self.send_json(404, {"error": "Account not found."})
            return self.send_json(200, {"ok": True})
        match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/delete", path)
        if match:
            job_id = match.group(1)
            jobs = self.server.jobs
            with jobs.lock:
                job = self.db.job(job_id)
                if not job or job["account_id"] != account["id"] or job["state"] != "done":
                    return self.send_json(404, {"error": "Video unavailable."})
                try:
                    shutil.rmtree(jobs.folder / job_id)
                except FileNotFoundError:
                    pass
                except OSError:
                    return self.send_json(500, {"error": "Could not delete the video. Try again."})
                self.db.deleted(job_id)
            return self.send_json(200, {"ok": True})
        return self.send_json(404, {"error": "Page not found."})

    def upload(self):
        if not self.allowed_request():
            return self.send_json(403, {"error": "Open SteadyFrame from its configured address."})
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
        if length <= 0:
            return self.send_json(400, {"error": "Choose a non-empty video file."})
        if length > MAX_UPLOAD:
            self.server.jobs.metrics.record(oversized=1)
            return self.send_json(413, {"error": "Choose a video of 500 MB or less."})

        jobs = self.server.jobs
        account = self.account()
        account_id = account["id"] if account else None
        saved = options.get("save", ["0"])[0] == "1"
        if saved and not account:
            return self.send_json(401, {"error": "Sign in to save videos."})
        if not jobs.render_slot.acquire(blocking=False):
            jobs.metrics.record(busy_rejected=1)
            return self.send_json(409, {"error": "Another video is processing. Try again when it finishes."})

        job_id = uuid.uuid4().hex
        folder = jobs.folder / job_id
        deadline = time.monotonic() + RETENTION
        launched = False
        reserved = False
        try:
            filename = re.sub(r"[\x00-\x1f\x7f/\\]", "_", options.get("filename", ["video"])[0])[:250]
            reserved = self.db.reserve(job_id, account_id, self.guest_key(), filename, saved)
            if not reserved:
                jobs.metrics.record(quota_rejected=1)
                return self.send_json(429, {"error": "Monthly video limit reached. Upgrade to Pro." if account else "You used your free guest video. Create an account for 5 videos per month."})
            folder.mkdir()
            with (folder / "source.video").open("wb") as target:
                while length:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return self.send_json(408, {"error": "The upload expired. Choose the video again."})
                    self.connection.settimeout(min(self.timeout, remaining))
                    chunk = self.rfile.read1(min(BLOCK, length))
                    if not chunk:
                        return self.send_json(400, {"error": "The video upload was incomplete."})
                    target.write(chunk)
                    length -= len(chunk)
            with jobs.lock:
                jobs.entries[job_id] = {
                    "state": "processing", "stage": "Reading video", "percent": 0, "expires": deadline
                }
            self.db.job_state(job_id, "processing")
            threading.Thread(target=jobs.run, args=(job_id, folder, resolution, mode, deadline)).start()
            launched = True
        except IO_ERRORS:
            raise
        except OSError:
            return self.send_json(500, {"error": "Could not save the upload. Check free disk space."})
        finally:
            if not launched:
                try:
                    shutil.rmtree(folder)
                except FileNotFoundError:
                    pass
                except OSError:
                    with jobs.lock:
                        jobs.entries[job_id] = {"state": "error", "expires": time.monotonic()}
                finally:
                    try:
                        if reserved:
                            self.db.job_state(job_id, "error", "Upload interrupted.")
                    finally:
                        with jobs.lock:
                            jobs.entries.pop(job_id, None)
                        jobs.render_slot.release()
        self.send_json(202, {"id": job_id})

    def do_GET(self):
        with suppress(*IO_ERRORS):
            try:
                self.get_resource()
            except psycopg.Error:
                self.send_json(503, {"error": "Service temporarily unavailable."})

    do_HEAD = do_GET

    def get_resource(self):
        if not self.allowed_request():
            return self.send_json(403, {"error": "Open SteadyFrame from its configured address."})
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/account":
            account = self.account()
            with self.db.connect() as conn:
                used = self.db.usage(conn, account["id"] if account else None, self.guest_key())
            return self.send_json(200, {"account": account, "used": used, "limit": None if account and account["pro"] else 5 if account else 1})
        if path == "/api/videos":
            account = self.account()
            if not account:
                return self.send_json(401, {"error": "Sign in first."})
            return self.send_json(200, self.db.videos(account["id"]))
        if path in {"/admin", "/api/admin/metrics", "/api/admin/accounts"}:
            account = self.account()
            if not account or not account["is_admin"]:
                if path == "/admin":
                    self.send_response(303)
                    self.send_header("Location", "/")
                    self.end_headers()
                    return
                return self.send_json(403, {"error": "Admin access required."})
        if path == "/api/admin/accounts":
            return self.send_json(200, self.db.accounts())
        if path == "/api/admin/metrics":
            try:
                data = self.server.jobs.metrics.snapshot()
            except psycopg.Error:
                return self.send_json(503, {"error": "Metrics are temporarily unavailable."})
            data["busy"] = self.server.jobs.render_slot.locked()
            accounts = self.db.accounts()
            data["users"] = {"total": len(accounts), "pro": sum(a["pro"] for a in accounts), "free": sum(not a["pro"] for a in accounts), "pending": sum(bool(a["upgrade_requested_at"]) for a in accounts)}
            return self.send_json(200, data)
        if path in ASSETS:
            filename, mime = ASSETS[path]
            data = (WEB / filename).read_bytes()
            if mime.startswith("text/html"):
                data = data.replace(b"<!-- PUBLIC METADATA -->", self.public_metadata(path).encode())
            if path == "/" and self.command == "GET":
                self.server.jobs.metrics.record(page_views=1)
            return self.send_bytes(200, mime, data)
        if path == "/robots.txt":
            sitemap = f"Sitemap: {self.server.public_url}/sitemap.xml\n" if self.server.public_url else ""
            return self.send_bytes(200, "text/plain; charset=utf-8", f"User-agent: *\nDisallow: /api/\nDisallow: /admin\n{sitemap}".encode())
        if path == "/sitemap.xml" and self.server.public_url:
            base = escape(self.server.public_url)
            sitemap = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f'<url><loc>{base}/</loc></url><url><loc>{base}/privacy</loc></url></urlset>'
            )
            return self.send_bytes(200, "application/xml; charset=utf-8", sitemap.encode())

        match = JOB_ROUTE.fullmatch(path)
        if not match:
            return self.send_json(404, {"error": "Page not found."})
        job_id, video = match.groups()
        jobs = self.server.jobs
        account = self.account()
        with jobs.lock:
            job = self.db.job(job_id)
            if not job or not job["available"] or (job["account_id"] is not None and (not account or account["id"] != job["account_id"])) or (job["guest_key"] and job["guest_key"] != self.guest_key()):
                return self.send_json(404, {"error": "This result expired or is unavailable."})
            entry = jobs.entries.get(job_id, {"state": job["state"], "error": job["error"]})
            deadline = float("inf") if job["saved"] and job["state"] == "done" else time.monotonic() + max(0, job["expires_at"].timestamp() - time.time())
            if video and job["state"] == "done" and (jobs.folder / job_id / "stabilized.mp4").is_file():
                # Open while holding the lock so cleanup cannot remove the file first.
                source = (jobs.folder / job_id / "stabilized.mp4").open("rb")
            else:
                source = None
        if source:
            with source:
                filename = parse_qs(url.query).get("download", [None])[0]
                return self.send_video(source, filename, deadline)
        if entry and not video:
            return self.send_json(200, {key: value for key, value in entry.items() if key != "expires"})
        self.send_json(404, {"error": "This result expired or is unavailable. Stabilize the video again."})

    def public_metadata(self, path):
        if not self.server.public_url:
            return ""
        canonical = escape(self.server.public_url + path)
        tags = [
            f'<link rel="canonical" href="{canonical}">',
            f'<meta property="og:url" content="{canonical}">',
        ]
        if path == "/":
            site = json.dumps({
                "@context": "https://schema.org",
                "@type": "WebSite",
                "name": "SteadyFrame",
                "url": self.server.public_url + "/",
            }).replace("<", "\\u003c")
            tags.append(f'<script type="application/ld+json">{site}</script>')
        return "\n  ".join(tags)

    def send_video(self, source, filename, deadline):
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
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        if filename:
            safe_name = re.sub(r"[/\\\x00-\x1f\x7f]", "_", filename)[:250]
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(safe_name, safe='')}")
        if request_range:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        if filename:
            self.server.jobs.metrics.record(download_requests=1)
        source.seek(start)
        while remaining:
            time_left = deadline - time.monotonic()
            if time_left <= 0:
                return
            self.connection.settimeout(min(self.timeout, time_left))
            data = source.read(min(BLOCK, remaining))
            self.wfile.write(data)
            remaining -= len(data)


def main():
    parser = argparse.ArgumentParser(description="Run the SteadyFrame local video stabilizer.")
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--trust-proxy", action="store_true", help="Trust X-Real-IP from a private, configured reverse proxy.")
    parser.add_argument("--create-admin", metavar="EMAIL", help="Create an administrator and exit.")
    parser.add_argument("--public-url", default=os.environ.get("STEADYFRAME_PUBLIC_URL", ""),
                        help="Public site origin when served behind a reverse proxy.")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("Set DATABASE_URL or --database-url to a PostgreSQL connection string.")
    db = Database(args.database_url)
    if args.create_admin:
        email = args.create_admin.strip().lower()
        password = getpass.getpass("Admin password: ")
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or not 8 <= len(password) <= 128:
            parser.error("Enter a valid email and password of 8–128 characters.")
        db.create_account(email, password, admin=True)
        return
    public = urlsplit(args.public_url.rstrip("/"))
    if args.public_url and (
        public.scheme not in {"http", "https"} or not public.hostname or public.username
        or public.path or public.query or public.fragment or not re.fullmatch(r"[a-zA-Z0-9.\-]+(?::[0-9]+)?", public.netloc)
    ):
        parser.error("--public-url must be an HTTP(S) origin, such as https://steadyframe.example")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        parser.exit(1, "Install FFmpeg and FFprobe and add them to PATH.\n")
    filters = subprocess.check_output(["ffmpeg", "-hide_banner", "-filters"], text=True)
    encoders = subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"], text=True)
    if not all(name in filters for name in ("vidstabdetect", "vidstabtransform")) or "libx264" not in encoders:
        parser.exit(1, "Install an FFmpeg build with libvidstab and libx264.\n")

    with LocalServer(("127.0.0.1", args.port), AppHandler) as server:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        server.jobs = Jobs(cache / "steadyframe" / str(server.server_port), db)
        server.jobs.remove_orphans()
        server.trust_proxy = args.trust_proxy
        server.public_url = public.geturl().lower()
        server.public_host = public.netloc.lower()
        print(f"SteadyFrame is ready at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            # Let the active upload or render release its files before removing the directory.
            with server.jobs.render_slot:
                server.jobs.prune(time.monotonic())


if __name__ == "__main__":
    main()
