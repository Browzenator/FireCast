"""Session-scoped Plex operations for the local FireCast controller."""
from __future__ import annotations

import ntpath
import posixpath
import re
import threading

from plex_driver import PlexDriver, local_identity
from plex_link import PlexLink


_PAGE = 50
_SCAN_PAGE = 200
_SCAN_LIMIT = 2000
_NO_MATCH = ("Plex couldn't find this exact video in the selected library. "
             "Add the containing folder as Other Videos in Plex, scan the library "
             "and try again, or use browser mode.")


def _number(value, default=0):
    if isinstance(value, (int, str)) and re.fullmatch(r"[0-9]{1,19}", str(value)):
        return int(value)
    return default


def _rows(item, field):
    rows = item.get(field) or []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("Plex returned an invalid video listing.")
    return rows


def _label(value):
    return value.strip()[:256] if isinstance(value, str) else ""


def _video(item, section):
    """Project only fields shown in the controller, never raw Plex metadata."""
    key = str(item.get("ratingKey", ""))
    if (not re.fullmatch(r"[1-9][0-9]{0,18}", key)
            or str(item.get("librarySectionID", section)) != section
            or item.get("type") not in (None, "movie", "episode", "clip", "video")):
        return None
    title = _label(item.get("title")) or "Untitled"
    series = _label(item.get("grandparentTitle"))
    if series:
        season = _number(item.get("parentIndex"))
        episode = _number(item.get("index"))
        label = f"S{season:02d}E{episode:02d} " if episode else ""
        title = f"{series} · {label}{title}"
    media = next(iter(_rows(item, "Media")), {})
    resolution = str(media.get("videoResolution", "")).lower()
    if resolution in ("4k", "2160", "2160p") or _number(media.get("height")) >= 2160:
        resolution = "4K"
    elif re.fullmatch(r"[0-9]{3,4}[pi]?", resolution):
        if resolution[-1].isdigit():
            resolution += "p"
    else:
        resolution = ""
    seconds = _number(item.get("duration", media.get("duration"))) // 1000
    return dict(key=key, title=title, seconds=seconds, resolution=resolution)


def _local_path(value):
    # Compare strings only. Never stat a path or follow a network share from PMS.
    if not isinstance(value, str) or value.startswith(("//", "\\\\")):
        return None
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return ntpath.normcase(ntpath.normpath(value))
    if value.startswith("/"):
        return posixpath.normpath(value)
    return None


class PlexPlugin:
    def __init__(self, library):
        self._library = library
        self._lock = threading.RLock()
        self._link = PlexLink()
        self._reset()

    def _reset(self):
        self._driver = None
        self._machine = None
        self._sections = {}
        self._clients = set()
        self._videos = {}

    def disconnect(self):
        with self._lock:
            self._reset()
            self._link.disconnect()

    def api(self, op, req, lan_ip):
        if not isinstance(req, dict):
            raise ValueError("Invalid Plex request.")
        with self._lock:
            if op == "status":
                try:
                    local_identity()
                    available = True
                except RuntimeError:
                    available = False
                return dict(self._link.status(), available=available)
            if op == "start":
                local_identity()
                return self._link.start()
            if op == "poll":
                return self._link.poll()
            if op == "disconnect":
                self.disconnect()
                return {"ok": True}
            if not self._link.status()["connected"]:
                self._reset()
                raise RuntimeError("Sign in to Plex first.")
            if op == "discover":
                return self._discover(lan_ip)
            if self._driver is None:
                raise RuntimeError("Refresh the list of Plex libraries and players.")
            if op in ("browse", "match", "refresh"):
                section = req.get("section")
                if not isinstance(section, str) or section not in self._sections:
                    raise ValueError("Choose an available Plex video library.")
                if op == "browse":
                    return self._browse(section, req)
                if op == "match":
                    return self._match(section, req.get("id"))
                return self._driver.refresh(section)
            if op in ("play", "control"):
                client = req.get("client")
                if not isinstance(client, str) or client not in self._clients:
                    raise ValueError("Choose an available Plex player.")
                if op == "control":
                    return self._driver.control(client, req.get("action"), req.get("value", 0))
                keys = req.get("keys")
                if (not isinstance(keys, list) or not 1 <= len(keys) <= 100
                        or any(not isinstance(k, str) or k not in self._videos for k in keys)):
                    raise ValueError("Choose up to 100 videos from the current Plex session.")
                return self._driver.play(client, keys)
            raise ValueError("Unsupported Plex operation.")

    def _discover(self, lan_ip):
        machine = local_identity()
        if machine != self._machine:
            self._reset()
            token = self._link.server_token(machine)
            self._driver = PlexDriver(token, self._link.client_id, lan_ip)
            self._machine = machine
        result = self._driver.discover()
        self._clients = {row["id"] for row in result["clients"]}
        self._sections = {row["id"]: row["type"] for row in result["sections"]}
        self._videos = {k: s for k, s in self._videos.items() if s in self._sections}
        return result

    def _page(self, section, offset, size, query=""):
        params = {"type": 4 if self._sections[section] == "show" else 1,
                  "sort": "addedAt:desc", "X-Plex-Container-Start": offset,
                  "X-Plex-Container-Size": size}
        if query:
            params["title"] = query
        info = self._driver.get_json(f"/library/sections/{section}/all", params)
        rows = _rows(info, "Metadata")[:size]
        total = _number(info.get("totalSize"), None)
        end = offset + len(rows)
        more = bool(rows) and (end < total if total is not None else len(rows) == size)
        return rows, more, total if total is not None else end

    def _browse(self, section, req):
        query = req.get("query", "")
        offset = _number(req.get("offset", 0), -1)
        if not isinstance(query, str) or len(query) > 256 or not 0 <= offset <= 2**31 - 1:
            raise ValueError("Choose a valid Plex search and page.")
        rows, more, total = self._page(section, offset, _PAGE, query.strip())
        items = [video for row in rows if (video := _video(row, section))]
        self._videos.update((item["key"], section) for item in items)
        return dict(items=items, more=more, total=total)

    def _match(self, section, video_id):
        # A ratingKey selects a title, not a particular version. Never match a
        # title with multiple media versions or a multi-part video by filename.
        path = _local_path(str(self._library.path(video_id)))
        if not path:
            raise ValueError(_NO_MATCH)
        offset = 0
        for _ in range(_SCAN_LIMIT // _SCAN_PAGE):
            rows, more, _total = self._page(section, offset, _SCAN_PAGE)
            for row in rows:
                media = _rows(row, "Media")
                for source in media:
                    parts = _rows(source, "Part")
                    if not any(_local_path(part.get("file")) == path for part in parts):
                        continue
                    if len(media) != 1 or len(parts) != 1:
                        raise ValueError("Plex grouped this video with other files. "
                                         "Split the versions in Plex or use browser mode.")
                    video = _video(row, section)
                    if video:
                        self._videos[video["key"]] = section
                        return video
            if not more:
                break
            offset += len(rows)
        else:
            raise ValueError(f"No exact match in the newest {offset:,} Plex items checked. "
                             "Search for the video in Plex or use browser mode.")
        raise ValueError(_NO_MATCH)
