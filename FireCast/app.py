"""FireCast for Windows. Run from Start-FireCast.cmd or python app.py."""
from __future__ import annotations

import argparse
import errno
import http.client
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import webbrowser
from urllib.parse import unquote, urlsplit

from media import Catalog, VIDEO_EXTENSIONS
from folders import FolderStore
from plex_plugin import PlexPlugin
from session import Session

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PORT = 8787
VERSION = 3
PRIVATE = [ipaddress.ip_network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")]
TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
         ".mkv": "video/x-matroska", ".webm": "video/webm", ".jpg": "image/jpeg"}
CHUNK = 256 * 1024


def private(ip):
    return any(ipaddress.ip_address(ip) in n for n in PRIVATE)


def lan_ip():
    """Use one private adapter, never a public or wildcard address."""
    forced = os.environ.get("FIRECAST_IP", "").strip()
    if forced:
        if not private(forced):
            raise ValueError("FIRECAST_IP must be a private IPv4 address on this PC.")
        return forced
    ips = [s[4][0] for s in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET,
                                                socket.SOCK_STREAM) if private(s[4][0])]
    if os.name == "nt":
        try:
            detail = subprocess.check_output(["ipconfig.exe"], timeout=4,
                        creationflags=subprocess.CREATE_NO_WINDOW).decode("ascii", "ignore")
            for section in re.split(r"(?m)^[^\s].*$", detail):
                if "Default Gateway" in section and re.search(r"Default Gateway.*:\s*[a-fA-F0-9]", section):
                    for ip in ips:
                        if re.search(r"\b" + re.escape(ip) + r"\b", section):
                            return ip
        except (OSError, subprocess.SubprocessError):
            pass
    return ips[0] if ips else ""


def byte_range(header, size):
    """An inclusive HTTP range. Reject malformed or multipart requests."""
    if not header:
        return 0, size - 1
    m = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", header.strip(), re.I)
    if not m or not any(m.groups()):
        raise ValueError
    left, right = m.groups()
    start = int(left) if left else max(0, size - int(right))
    end = min(size - 1, int(right)) if left and right else size - 1
    if not 0 <= start <= end < size:
        raise ValueError
    return start, end


def choose_file(start, folder=False):
    # Tk lives on a fresh main thread, independent of the HTTP worker threads.
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    from tkinter import Tk, filedialog
    win = Tk()
    win.withdraw()
    win.attributes("-topmost", True)
    try:
        if folder:
            path = filedialog.askdirectory(parent=win, title="Add a video folder to FireCast",
                                           initialdir=str(start), mustexist=True)
        else:
            path = filedialog.askopenfilename(parent=win, title="Choose a video for FireCast",
                initialdir=str(start), filetypes=[("Video files", " ".join("*" + x for x in sorted(VIDEO_EXTENSIONS)))])
        print(json.dumps(path or ""))
    finally:
        win.destroy()


class Station:
    def __init__(self, root, cache):
        self.folders = FolderStore(cache / "folders.json")
        self.library = Catalog(root, cache, self.folders)
        self.plex = PlexPlugin(self.library)
        self.root = root
        self.players = Session(lambda code: self.library.prepare(code, "hd"))
        self.quit = threading.Event()
        self.picker = threading.Lock()
        self.servers = []
        self.url = ""
        self.warning = ""
        self.focus = ""
        self.drops = tempfile.TemporaryDirectory(prefix="firecast-drop-", ignore_cleanup_errors=True)

    def serve(self, pc, tv, port):
        local = Server((pc, port), self, True)
        self.servers.append(local)
        if tv:
            try:
                lan = Server((tv, local.server_port), self, False)
                self.servers.append(lan)
                self.url = "http://" + lan.authority
            except OSError:
                self.warning = f"Could not open the TV address on port {local.server_port}. Check your network and restart."
        else:
            self.warning = "Connect to your home Wi-Fi or Ethernet and restart FireCast."
        for server in self.servers:
            threading.Thread(target=server.serve_forever, args=(.12,), daemon=True).start()
        return "http://" + local.authority

    def close(self):
        self.players.disconnect()
        self.plex.disconnect()
        self.library.close()
        for s in self.servers:
            s.shutdown()
            s.server_close()
        self.drops.cleanup()

    def pick(self, folder=False):
        if not self.picker.acquire(False):
            raise ValueError("A file picker is already open.")
        try:
            initial = self.root / "exports"
            cmd = [sys.executable, "-B", str(HERE / "app.py"), "--choose",
                   str(initial if initial.is_dir() else Path.home())]
            if folder:
                cmd.append("--folder")
            out = subprocess.check_output(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            name = json.loads(out)
        except (subprocess.SubprocessError, OSError, ValueError):
            if folder:
                raise ValueError("Could not open the folder picker. Check the Python installation includes Tk.") from None
            raise ValueError("Could not open this file. Try dropping it on the player.") from None
        finally:
            self.picker.release()
        if name:
            return self.folders.add(Path(name)) if folder else self.library.add(Path(name))
        return None

    def profile(self, code, mode):
        if mode not in ("auto", "4k", "hd", "original"):
            raise ValueError("Choose a playback format.")
        self.library.path(code)
        if mode != "auto":
            return mode
        try:
            choice = self.library.probe(code)["auto"]
        except RuntimeError:
            # Still allow native playback when ffprobe is unavailable.
            return "original"
        if choice == "4k" and self.players.state()["prefer_hd"]:
            return "hd"
        return choice

    def prepare(self, code, mode):
        profile = self.profile(code, mode)
        if profile == "original":
            return dict(profile=profile, state="ready", percent=100, message="Ready to stream.")
        job = self.library.prepare(code, profile)
        if mode == "auto" and profile == "4k" and job["state"] == "error":
            profile = "hd"
            job = self.library.prepare(code, profile)
        return dict(profile=profile, **job)

    def api(self, name, req):
        players = self.players
        code = req.get("id", "")
        if name == "status":
            return dict(tv=self.url, warning=self.warning, focus=self.focus, **players.state())
        if name == "scan":
            return self.library.scan()
        if name == "pick":
            return self.pick()
        if name == "folders":
            return self.folders.list()
        if name == "folder/add":
            return self.pick(folder=True)
        if name == "folder/remove":
            self.folders.remove(code)
            return {"ok": True}
        if name.startswith("plex/"):
            return self.plex.api(name[5:], req, urlsplit(self.url).hostname or "")
        if name == "open":
            path = req.get("path", "")
            if not isinstance(path, str) or not Path(path).is_absolute():
                raise ValueError("Select a local video file.")
            row = self.library.add(Path(path))
            self.focus = row["id"]
            return row
        if name == "probe":
            return self.library.probe(code)
        if name == "prepare":
            return self.prepare(code, req.get("mode", "hd"))
        if name == "pair":
            players.pair(req.get("code"))
        elif name == "disconnect":
            players.disconnect()
        elif name == "cast":
            path = self.library.path(code)
            mode = req.get("mode", "hd" if req.get("compatible") else "original")
            profile = req.get("profile") if mode == "auto" else mode
            if profile is None:
                profile = self.profile(code, mode)
            if profile not in ("original", "hd", "4k"):
                raise ValueError("Choose a playback format.")
            if profile != "original" and not self.library.prepared(code, profile):
                raise ValueError("The TV copy is still being prepared.")
            players.cast(code, path.stem, profile, auto=mode == "auto")
        elif name == "control":
            players.command(req.get("media"), req.get("action"), req.get("value", 0))
        elif name == "quit":
            self.quit.set()
        else:
            raise ValueError("Unknown request.")
        return {"ok": True}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False if os.name == "nt" else True
    request_queue_size = 32

    def __init__(self, address, station, controller):
        self.station, self.controller = station, controller
        super().__init__(address, Handler)
        self.authority = f"{self.server_address[0]}:{self.server_port}"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def verify_request(self, request, addr):
        request.settimeout(25)
        if self.controller:
            return addr[0] == "127.0.0.1"
        if ipaddress.ip_address(self.server_address[0]).is_loopback:
            return ipaddress.ip_address(addr[0]).is_loopback
        return private(addr[0])


class Handler(BaseHTTPRequestHandler):
    server_version = "FireCast"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def headers_for(self, status, kind, size, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
                         "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def send(self, data, status=200, kind="application/json", extra=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
        if status >= 400:
            self.close_connection = True
        self.headers_for(status, kind, len(data), extra)
        if self.command != "HEAD":
            self.wfile.write(data)

    def reject(self, message="Not found.", status=404):
        self.send({"error": message}, status)

    def serve_file(self, path, authorize=None):
        with path.open("rb") as f:
            size = os.fstat(f.fileno()).st_size
            header = self.headers.get("Range")
            extra = {"Accept-Ranges": "bytes"}
            try:
                start, end = byte_range(header, size)
            except ValueError:
                extra["Content-Range"] = f"bytes */{size}"
                return self.send(b"", 416, extra=extra)
            if header:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            mime = TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            remaining = end - start + 1
            self.headers_for(206 if header else 200, mime, remaining, extra)
            if self.command == "HEAD":
                return
            f.seek(start)
            while remaining:
                if authorize and not authorize():
                    self.close_connection = True
                    return
                block = f.read(min(CHUNK, remaining))
                if not block:
                    self.close_connection = True
                    return
                self.wfile.write(block)
                remaining -= len(block)

    def receiver_cookie(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        token = cookie["fc_screen"].value if "fc_screen" in cookie else ""
        return token if re.fullmatch(r"[a-f0-9]{48}", token) else ""

    def get(self, route):
        station = self.server.station
        pc = self.server.controller
        if route == "/":
            return self.send((HERE / ("pc.html" if pc else "tv.html")).read_bytes(),
                             kind="text/html; charset=utf-8")
        if route == "/favicon.ico":
            return self.send(b"", 204)
        if pc:
            if route == "/health":
                return self.send({"app": "firecast", "version": VERSION})
            if route in ("/console.js", "/console.css", "/integrations.js", "/integrations.css"):
                return self.send((HERE / route[1:]).read_bytes(),
                                 kind="text/javascript; charset=utf-8" if route.endswith("js") else "text/css")
            if route.startswith("/thumb/"):
                return self.serve_file(station.library.thumb(route[7:]))
            if route.startswith("/poster/"):
                return self.serve_file(station.library.thumb(route[8:], poster=True))
            if route.startswith("/preview/"):
                return self.serve_file(station.library.path(route[9:]))
        elif route.startswith("/video/"):
            token = self.receiver_cookie()
            def grant():
                return station.players.access(token, self.client_address[0], route[7:])
            access = grant()
            if access:
                code, profile = access
                path = (station.library.path(code) if profile == "original"
                        else station.library.prepared(code, profile))
                if path:
                    return self.serve_file(path, grant)
        self.reject()

    def drop(self, name, size):
        station = self.server.station
        name = unquote(name)
        if (not name or len(name) > 225 or any(c in name for c in '/\\:<>"|?*\x00')
                or Path(name).suffix.lower() not in VIDEO_EXTENSIONS or size <= 0):
            return self.reject("Drop a video file here.", 400)
        if shutil.disk_usage(station.drops.name).free < size + 256 * 1024 * 1024:
            return self.reject("Use Open file to play directly from disk.", 400)
        path = Path(tempfile.mkdtemp(dir=station.drops.name)) / name
        try:
            with path.open("xb") as f:
                while size:
                    chunk = self.rfile.read(min(CHUNK, size))
                    if not chunk:
                        raise ConnectionError
                    f.write(chunk)
                    size -= len(chunk)
            self.send(station.library.add(path))
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def post(self, route):
        pc = self.server.controller
        station = self.server.station
        if pc and self.headers.get("X-FireCast") != "1":
            return self.reject("Open FireCast on this PC.", 403)
        if not pc and route != "/sync":
            return self.reject()
        size = int(self.headers.get("Content-Length", 0))
        if pc and route.startswith("/drop/"):
            return self.drop(route[6:], size)
        if not 0 < size <= 16384 or self.headers.get_content_type() != "application/json":
            return self.reject("Expected JSON.", 400)
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            return self.reject("Invalid request.", 400)
        if pc and route.startswith("/api/"):
            return self.send(station.api(route[5:], data))
        if not pc:
            token = self.receiver_cookie()
            extra = {}
            if not token:
                token = secrets.token_hex(24)
                extra["Set-Cookie"] = f"fc_screen={token}; HttpOnly; SameSite=Strict; Path=/"
            return self.send(station.players.sync(token, self.client_address[0], data), extra=extra)
        self.reject()

    def handle_request(self):
        try:
            if (self.headers.get("Host") != self.server.authority or
                    self.headers.get("Origin", "http://" + self.server.authority) != "http://" + self.server.authority or
                    self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site") and self.command == "POST" or
                    "Transfer-Encoding" in self.headers):
                return self.reject("Open the address shown by FireCast.", 403)
            route = urlsplit(self.path).path
            return self.post(route) if self.command == "POST" else self.get(route)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except (ValueError, RuntimeError) as e:
            self.reject(str(e) if self.server.controller else "Request unavailable.", 400)
        except OSError:
            self.reject("Could not read this file.", 404)
        except Exception:
            self.reject("Unable to complete the request.", 500)

    do_GET = do_POST = do_HEAD = handle_request


def existing_controller(port, filename):
    """Reuse a current controller. A busy port may belong to a different app."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        try:
            conn.request("GET", "/health")
            response = conn.getresponse()
            if (response.status != 200 or response.headers.get_content_type() != "application/json"
                    or json.loads(response.read(256)) != {"app": "firecast", "version": VERSION}):
                return ""
        except (OSError, http.client.HTTPException, ValueError):
            return ""
        url = f"http://127.0.0.1:{port}/"
        if filename:
            conn.request("POST", "/api/open", json.dumps({"path": str(Path(filename).absolute())}),
                         {"X-FireCast": "1", "Content-Type": "application/json"})
            item = json.loads(conn.getresponse().read(4096))
            if "error" in item:
                raise ValueError(item["error"])
            url += "#" + item["id"]
        return url
    finally:
        conn.close()


def start_controller(station, address, filename):
    for port in range(PORT, PORT + 4):
        try:
            return station.serve("127.0.0.1", address, port) + "/", True
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                raise
            url = existing_controller(port, filename)
            if url:
                return url, False
    raise RuntimeError("Ports 8787 through 8790 are busy. Close a previous FireCast window and try again.")


def launch():
    parser = argparse.ArgumentParser()
    parser.add_argument("file", nargs="?")
    parser.add_argument("--no-browser", action="store_true", default=os.getenv("FIRECAST_NO_BROWSER")=="1")
    parser.add_argument("--choose")
    parser.add_argument("--folder", action="store_true")
    options = parser.parse_args()
    if options.choose:
        return choose_file(options.choose, options.folder)
    station = Station(ROOT, ROOT / "tmp" / "FireCast")
    try:
        url, started = start_controller(station, lan_ip(), options.file)
        if not started:
            if not options.no_browser:
                webbrowser.open(url)
            return
        if options.file:
            station.focus = station.library.add(Path(options.file))["id"]
            url += "#" + station.focus
        print("\n  FireCast  /  SlopWorks\n\n  On this PC      " + url)
        print("  On Fire TV      " + (station.url or station.warning))
        print("\n  Keep this window open while casting. Press Ctrl+C to quit.\n", flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        station.quit.wait()
    except KeyboardInterrupt:
        pass
    finally:
        station.close()


if __name__ == "__main__":
    launch()
