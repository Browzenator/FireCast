"""One receiver, one stream. No directory or filename is served by the TV API."""
from __future__ import annotations

from collections import deque
import math
import secrets
import threading
import time


def number(value, maximum):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        n = 0
    return min(maximum, max(0, n)) if math.isfinite(n) else 0


class Session:
    def __init__(self, prepare_hd=None):
        self.lock = threading.RLock()
        self.prepare_hd = prepare_hd
        self.prefer_hd = False
        self.waiting = {}
        self.receiver = None
        self.seen = 0
        self.seq = 0
        self.commands = deque(maxlen=64)
        self.reset()

    def reset(self):
        with self.lock:
            self.commands.clear()
            self.media = self.title = self.file_id = ""
            self.compatible = self.loop = False
            self.profile = "original"
            self.auto = False
            self.fallback = None
            self.stalled = None
            self.resume = 0
            self.feedback = dict(status="idle", position=0, duration=0, volume=1, error="")

    def expire(self):
        now = time.monotonic()
        self.waiting = {k: item for k, item in self.waiting.items() if now - item[1] < 6}
        if self.receiver and now - self.seen > 120:
            self.disconnect()

    def disconnect(self):
        with self.lock:
            self.receiver = None
            self.prefer_hd = False
            self.waiting.clear()
            self.reset()

    def connected(self):
        return bool(self.receiver and time.monotonic() - self.seen < 7)

    def state(self):
        with self.lock:
            self.expire()
            return dict(connected=self.connected(), paired=bool(self.receiver),
                        waiting=[v[0] for v in self.waiting.values()] if not self.receiver else [],
                        media=self.media, title=self.title, id=self.file_id,
                        profile=self.profile, auto=self.auto, fallback=self.fallback,
                        prefer_hd=self.prefer_hd,
                        compatible=self.compatible, loop=self.loop, **self.feedback)

    def pair(self, code):
        with self.lock:
            self.expire()
            if self.receiver:
                raise ValueError("Disconnect the current TV first.")
            for key, (digits, when) in self.waiting.items():
                if code == digits:
                    self.receiver, self.seen = key, when
                    self.prefer_hd = False
                    self.waiting.clear()
                    self.reset()
                    return
            raise ValueError("This code expired. Check the code on your TV.")

    def _try_recovery(self, previous, gap):
        """A stalled decoder can keep reporting 'playing' without moving at all."""
        if not self.auto or self.profile == "hd" or not self.prepare_hd:
            return
        fb = self.feedback
        status, pos = fb["status"], fb["position"]
        if status in ("playing", "paused", "loading") and pos > 0:
            self.resume = pos
        if status in ("paused", "blocked", "ended") or (
                status == "playing" and abs(previous - pos) >= .05):
            self.stalled = self.fallback = None
            return
        if self.stalled is None or gap > 5:
            self.stalled = time.monotonic()
        if status != "error" and time.monotonic() - self.stalled < 14:
            return
        if self.fallback and self.fallback["state"] == "error":
            return
        try:
            self.fallback = self.prepare_hd(self.file_id)
        except (ValueError, RuntimeError, OSError):
            self.fallback = dict(state="error", percent=0, message="Unable to prepare the 1080p copy.")
        if self.fallback["state"] != "ready":
            return
        # A new stream token revokes the failed transfer. Keep the paired screen,
        # playback position and remote settings, even if the PC tab is closed.
        pos, volume, loop = self.resume, fb["volume"], self.loop
        if self.profile == "4k":
            self.prefer_hd = True
        self.cast(self.file_id, self.title, "hd", auto=True)
        self.fallback = dict(state="ready", percent=100, message="Switched to 1080p for smoother playback.")
        if pos > 0:
            self.command(self.media, "seek", pos)
        if volume != 1:
            self.command(self.media, "volume", volume)
        if loop:
            self.command(self.media, "loop", 1)

    def sync(self, cookie, ip, data):
        with self.lock:
            self.expire()
            key = (cookie, ip)
            if key != self.receiver:
                if key not in self.waiting:
                    if len(self.waiting) >= 24:
                        raise ValueError("Too many screens. Try again in a few seconds.")
                    used = {v[0] for v in self.waiting.values()}
                    code = f"{secrets.randbelow(10000):04d}"
                    while code in used:
                        code = f"{secrets.randbelow(10000):04d}"
                else:
                    code = self.waiting[key][0]
                self.waiting[key] = code, time.monotonic()
                return dict(paired=False, code=code)
            now = time.monotonic()
            gap = now - self.seen
            self.seen = now
            ack = int(number(data.get("seq"), self.seq))
            if self.media and data.get("media") == self.media:
                status = data.get("status")
                if status in ("loading", "playing", "paused", "ended", "blocked", "error"):
                    previous = self.feedback["position"]
                    self.feedback = dict(status=status, position=number(data.get("position"), 1e7),
                                         duration=number(data.get("duration"), 1e7),
                                         volume=number(data.get("volume", 1), 1),
                                         error=str(data.get("error") or "")[:240])
                    self._try_recovery(previous, gap)
            return dict(paired=True, media=self.media, title=self.title, seq=self.seq, fallback=self.fallback,
                        commands=[c for c in self.commands if c["seq"] > ack])

    def cast(self, file_id, title, profile, auto=False):
        with self.lock:
            if not self.connected():
                raise ValueError("Connect your Fire TV before casting.")
            self.reset()
            self.media = secrets.token_urlsafe(18)
            self.file_id, self.title = file_id, title
            self.profile, self.auto = profile, auto
            self.compatible = profile != "original"
            self.feedback["status"] = "loading"

    def command(self, media, action, value):
        with self.lock:
            if not self.media or media != self.media:
                raise ValueError("The video has changed.")
            if action == "stop":
                self.reset()
                return
            if action not in ("play", "pause", "seek", "volume", "loop"):
                raise ValueError("Unknown player action.")
            value = number(value, 1e7 if action == "seek" else 1)
            if action == "loop":
                self.loop = bool(value)
            self.seq += 1
            self.commands.append(dict(seq=self.seq, action=action, value=value))

    def access(self, cookie, ip, stream):
        with self.lock:
            if (not stream or stream != self.media or (cookie, ip) != self.receiver
                    or time.monotonic() - self.seen > 120):
                return None
            return self.file_id, self.profile
