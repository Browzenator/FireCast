"""Local video catalog and disposable playback assets for FireCast."""
from __future__ import annotations

import hashlib
import json
import math
import os
from collections import deque
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile
import threading


VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".wmv", ".mpg",
    ".mpeg", ".mts", ".m2ts", ".ts", ".flv", ".ogv", ".3gp",
})
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_FFMPEG = ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y",
           "-filter_threads", "2", "-threads", "2", "-protocol_whitelist", "file"]
_FFPROBE = ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
            "-show_entries", "stream=codec_type,codec_name,width,height,pix_fmt,"
            "channels,avg_frame_rate,duration:stream_disposition=attached_pic:format=duration,bit_rate",
            "-of", "json"]


def _clean(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[-_]+", " ", name)).strip() or name


def _linked(path: Path) -> bool:
    # Do not descend into junctions while browsing SlopWorks.
    try:
        info = path.lstat()
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _videos(folder: Path, cache: Path, assemblies: bool = False):
    if _linked(folder) or folder == cache or cache in folder.parents:
        return
    for base, dirs, files in os.walk(folder):
        here = Path(base)
        dirs[:] = [d for d in dirs if not d.startswith(".")
                   and not (assemblies and d.lower() == "parts")
                   and here / d != cache and not _linked(here / d)]
        for name in files:
            if name.startswith(".") or Path(name).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            # Studio writes numbered scene fragments alongside assembled.mp4.
            if (assemblies and here.parent.name.lower() == "renders"
                    and re.fullmatch(r"[0-9a-f]{32}", here.name, re.I)
                    and re.fullmatch(r"(?:[a-z]{1,2}|edit-)?\d+(?:-fixed)?", Path(name).stem, re.I)):
                continue
            yield here / name


def _identify(path: Path):
    if path.suffix.lower() not in VIDEO_EXTENSIONS or str(path).startswith(("//", "\\\\")):
        raise ValueError("Choose a video file on this computer.")
    try:
        info = path.lstat()
    except OSError:
        raise ValueError("This video is no longer available. Refresh the list.") from None
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
        raise ValueError("Choose a nonempty video file.")
    key = (os.path.normcase(str(path)), info.st_dev, info.st_ino, info.st_size,
           info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.blake2s(repr(key).encode(), digest_size=16).hexdigest(), info


def _row(path: Path, project: str = "") -> dict:
    code, info = _identify(path)
    folder = project or path.parent.name
    title = _clean(path.stem)
    if project and title.lower() in {"assembled", "final", "master", "preview", "render"}:
        title = _clean(project)
        folder = "Assemblies"
    elif re.fullmatch(r"[0-9a-fA-F]{12,}", folder):
        folder = path.parent.parent.name
        if title.lower() == "preview" and folder == "Exports":
            folder = "Slopularity Forge"
    return dict(id=code, name=path.name, title=title, folder=_clean(folder),
                size=info.st_size, mtime=info.st_mtime)


def _metadata(path: Path) -> dict:
    try:
        raw = subprocess.check_output([*_FFPROBE, str(path)], stdin=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, timeout=25,
                                      creationflags=_NO_WINDOW)
        data = json.loads(raw)
        streams = data["streams"]
        video = next(s for s in streams if s["codec_type"] == "video"
                     and not s.get("disposition", {}).get("attached_pic"))
        audio = next((s for s in streams if s["codec_type"] == "audio"), {})
        width, height = int(video["width"]), int(video["height"])
    except FileNotFoundError:
        raise RuntimeError("Install FFmpeg with ffprobe to inspect videos.") from None
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, StopIteration):
        raise RuntimeError("Could not read the video track in this file.") from None
    duration = 0.0
    for stream in (data.get("format", {}), video):
        try:
            seconds = float(stream.get("duration", 0))
            if seconds > 0 and math.isfinite(seconds):
                duration = seconds
                break
        except (ValueError, TypeError):
            pass
    try:
        fps = Fraction(video.get("avg_frame_rate", "0"))
    except (ValueError, ZeroDivisionError):
        fps = 0
    try:
        bitrate = int(data.get("format", {}).get("bit_rate", 0))
    except (ValueError, TypeError):
        bitrate = 0
    if bitrate <= 0 and duration:
        bitrate = round(path.stat().st_size * 8 / duration)
    beyond_hd = width > 1920 or height > 1080
    codec = video.get("codec_name", "unknown")
    sound = audio.get("codec_name", "unknown") if audio else ""
    recommended = (path.suffix.lower() not in {".mp4", ".m4v"} or codec != "h264"
                   or video.get("pix_fmt") != "yuv420p" or beyond_hd or bitrate > 16_000_000
                   or fps > 30 or sound not in {"aac", ""} or audio.get("channels", 0) > 2)
    auto = "4k" if beyond_hd else ("hd" if recommended else "original")
    return dict(width=width, height=height, duration=duration, video=codec, audio=sound,
                recommended=recommended, bitrate=bitrate, fps=float(fps), auto=auto)


@contextmanager
def _temporary(target: Path):
    with NamedTemporaryFile(dir=target.parent, prefix=".firecast-", suffix=target.suffix,
                            delete=False) as handle:
        temp = Path(handle.name)
    try:
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def _usable(path: Path) -> bool:
    try:
        return not _linked(path) and path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


_Job = tuple[str, str]


class Catalog:
    """All ID lookups are limited to files discovered here or explicitly added."""

    def __init__(self, root: Path, cache: Path, folder_store=None):
        self.root = Path(root).resolve()
        self.cache = Path(cache).resolve()
        self.folder_store = folder_store
        self.cache.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self._reads = threading.BoundedSemaphore(2)
        self._locks = [threading.Lock() for _ in range(64)]
        self._added: set[Path] = set()
        self._paths: dict[str, Path] = {}
        self._metadata: dict[str, dict] = {}
        self._jobs: dict[_Job, dict] = {}
        self._waiting: deque[_Job] = deque()
        self._running = False
        self._closing = False
        self._process = None

    def close(self):
        """Leave no long-running conversion when the user quits."""
        with self._lock:
            self._closing = True
            self._waiting.clear()
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def scan(self) -> list[dict]:
        with self._scan_lock:
            sources = {p: "" for p in self._added}
            for base in (self.root / "exports", self.root / "Forge" / "Workspace" / "Exports"):
                sources.update((p, "") for p in _videos(base, self.cache))
            if self.folder_store is not None:
                for base in self.folder_store.paths():
                    sources.update((p, "") for p in _videos(base, self.cache))
            projects = self.root / "projects"
            if not _linked(projects):
                for project in projects.glob("*"):
                    if not _linked(project) and project.is_dir():
                        sources.update((p, project.name)
                                       for p in _videos(project / "assemblies", self.cache, True))
            paths, rows = {}, []
            for path, project in sources.items():
                try:
                    row = _row(path, project)
                except ValueError:
                    continue
                rows.append(row)
                paths[row["id"]] = path
            with self._lock:
                self._paths = paths
            return sorted(rows, key=lambda r: (-r["mtime"], r["name"].casefold()))

    def add(self, path: Path) -> dict:
        path = Path(path).absolute()
        row = _row(path)
        with self._scan_lock, self._lock:
            self._added.add(path)
            self._paths[row["id"]] = path
        return row

    def path(self, id: str) -> Path:
        with self._lock:
            path = self._paths.get(id) if isinstance(id, str) else None
        if path is None:
            raise ValueError("Choose a video from the list.")
        if _identify(path)[0] != id:
            raise ValueError("The video changed. Refresh the list and select it again.")
        return path

    def probe(self, id: str) -> dict:
        path = self.path(id)
        with self._locks[hash(id) % len(self._locks)]:
            with self._lock:
                if id in self._metadata:
                    return self._metadata[id].copy()
            with self._reads:
                result = _metadata(path)
            self.path(id)
            with self._lock:
                self._metadata[id] = result
            return result.copy()

    def thumb(self, id: str, poster=False) -> Path:
        path = self.path(id)
        target = self.cache / (id + ("-large.jpg" if poster else ".jpg"))
        size = "1280:720" if poster else "384:216"
        with self._locks[hash(id) % len(self._locks)]:
            if _usable(target):
                return target
            with self._reads, _temporary(target) as temp:
                for seek in (["-ss", "1"], []):
                    command = [*_FFMPEG, *seek, "-i", str(path), "-map", "0:V:0", "-an",
                               "-frames:v", "1", "-vf", "scale=" + size + ":force_original_aspect_ratio=decrease",
                               "-q:v", "2" if poster else "3", "-threads", "1", "-update", "1", str(temp)]
                    try:
                        subprocess.run(command, check=True, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=25, creationflags=_NO_WINDOW)
                    except FileNotFoundError:
                        raise RuntimeError("Install FFmpeg to create previews.") from None
                    except (subprocess.SubprocessError, OSError):
                        continue
                    if _usable(temp):
                        self.path(id)
                        temp.replace(target)
                        return target
        raise RuntimeError("Could not create a preview for this video.")

    def _target(self, id: str, profile: str) -> Path:
        if profile not in ("hd", "4k"):
            raise ValueError("Choose the HD or 4K playback profile.")
        return self.cache / (id + ("-4k.mp4" if profile == "4k" else ".mp4"))

    def prepared(self, id: str, profile: str = "hd") -> Path | None:
        self.path(id)
        target = self._target(id, profile)
        return target if _usable(target) else None

    def prepare(self, id: str, profile: str = "hd") -> dict:
        job = (id, profile)
        if self.prepared(*job):
            return dict(state="ready", percent=100, message="TV copy ready.")
        with self._lock:
            if self._closing:
                raise RuntimeError("FireCast is closing.")
            if job not in self._jobs or self._jobs[job]["state"] == "ready":
                self._jobs[job] = dict(state="working", percent=0, message="Queued for conversion.")
                self._waiting.append(job)
                if not self._running:
                    self._running = True
                    threading.Thread(target=self._run_queue, daemon=True, name="TV copies").start()
            return self._jobs[job].copy()

    def _status(self, job: _Job, state: str, percent: int, message: str):
        with self._lock:
            self._jobs[job] = dict(state=state, percent=percent, message=message)

    def _run_queue(self):
        # Only one transcode at a time, even if several videos are selected.
        while True:
            with self._lock:
                if not self._waiting:
                    self._running = False
                    return
                job = self._waiting.popleft()
            try:
                if not self.prepared(*job):
                    self._convert(job)
                self._status(job, "ready", 100, "TV copy ready.")
            except FileNotFoundError:
                self._status(job, "error", 0, "FFmpeg or the original video is unavailable.")
            except RuntimeError as exc:
                self._status(job, "error", 0, str(exc))
            except Exception:
                self._status(job, "error", 0, "Conversion failed. Check the file and free disk space.")
            finally:
                with self._lock:
                    self._process = None

    def _convert(self, job: _Job):
        id, profile = job
        self._status(job, "working", 0, "Checking video…")
        duration = self.probe(id)["duration"]
        source = self.path(id)
        target = self._target(id, profile)
        if profile == "4k":
            width, height, level, rate, buffer, threads = 3840, 2160, "5.1", "16M", "16M", "8"
        else:
            width, height, level, rate, buffer, threads = 1920, 1080, "4.1", "12M", "24M", "4"
        message = f"Making {profile.upper()} TV copy."
        with _temporary(target) as temp:
            vf = (f"scale=w='min(iw,{width})':h='min(ih,{height})':"
                  "force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1")
            command = [*_FFMPEG, "-i", str(source), "-map", "0:V:0", "-map", "0:a:0?",
                       "-map_metadata", "-1", "-map_chapters", "-1", "-vf", vf,
                       "-fpsmax", "30", "-c:v", "libx264", "-threads", threads, "-preset", "veryfast",
                       "-profile:v", "high", "-level:v", level, "-pix_fmt", "yuv420p",
                       "-crf", "20", "-maxrate", rate, "-bufsize", buffer,
                       "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k",
                       "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(temp)]
            self._status(job, "working", 0, message)
            with self._lock:
                if self._closing:
                    raise RuntimeError("FireCast is closing.")
                self._process = subprocess.Popen(command, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
            with self._process as process:
                for line in process.stdout:
                    if duration and line.startswith(b"out_time_us="):
                        raw = line.partition(b"=")[2].strip()
                        if raw.isdigit():
                            percent = min(99, int(int(raw) / (duration * 10000)))
                            self._status(job, "working", percent, message)
                if process.wait() or not _usable(temp):
                    raise RuntimeError("Conversion failed. Check the file and free disk space.")
            self.path(id)
            temp.replace(target)
