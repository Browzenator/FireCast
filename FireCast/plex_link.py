"""Plex-hosted sign-in for a single FireCast process.

Uses the traditional strong PIN polling flow documented at
https://developer.plex.tv/pms/ under Authenticating with Plex. Only the
controller receives the sign-in URL. Account and server tokens stay in Python.
"""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
from urllib.parse import urlencode
import uuid


_PRODUCT = "FireCast"
_INVALID = "Plex sent an unexpected response. Please try again."


class _Expired(RuntimeError):
    """An expired PIN or an invalid account session."""


def _credential(value):
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,8192}", value):
        raise RuntimeError(_INVALID)
    return value


def _request(client_id, *, pin_id=None, account=None):
    # http.client verifies HTTPS by default and never follows redirects. Do not
    # accept a URL from the user, a PIN response or a server resource record.
    headers = {
        "Accept": "application/json",
        "X-Plex-Product": _PRODUCT,
        "X-Plex-Client-Identifier": client_id,
        "User-Agent": "FireCast/1",
    }
    limit = 65536
    if account:
        host, method = "clients.plex.tv", "GET"
        path = "/api/v2/resources?includeHttps=1&includeRelay=1&includeIPv6=1"
        headers["X-Plex-Token"] = _credential(account)
        limit = 2 * 1024 * 1024
    elif pin_id is not None:
        host, method, path = "plex.tv", "GET", f"/api/v2/pins/{pin_id}"
    else:
        host, method, path = "plex.tv", "POST", "/api/v2/pins?strong=true"
    conn = http.client.HTTPSConnection(host, timeout=7)
    try:
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        if account and response.status == 401:
            raise _Expired("Plex authorization expired. Sign in again.")
        if pin_id is not None and response.status in (404, 410):
            raise _Expired("Plex sign-in expired. Start a new sign-in.")
        if response.status == 429:
            raise RuntimeError("Plex is limiting requests. Wait a minute and try again.")
        if response.status not in (200, 201):
            raise RuntimeError("Plex declined the request. Please try again.")
        body = response.read(limit + 1)
        if len(body) > limit:
            raise RuntimeError(_INVALID)
        result = json.loads(body.decode("utf-8"))
        if not isinstance(result, list if account else dict):
            raise RuntimeError(_INVALID)
        return result
    except (OSError, http.client.HTTPException):
        raise RuntimeError("Unable to reach Plex. Check your internet connection.") from None
    except (ValueError, RecursionError):
        raise RuntimeError(_INVALID) from None
    finally:
        conn.close()


class PlexLink:
    """Keep authorization in memory until disconnect or process exit."""

    def __init__(self):
        # Don't block status or disconnect on the network. Rotating the client
        # ID invalidates responses from requests still in flight at disconnect.
        self._state = threading.RLock()
        self._network = threading.Lock()
        self.disconnect()

    def disconnect(self):
        """Forget this local session. Account-wide revocation is managed in Plex."""
        with self._state:
            self.client_id = str(uuid.uuid4())
            self._token = ""
            self._server = None
            self._clear_pin()

    def _clear_pin(self):
        self._pin_id = None
        self._code = ""
        self._until = self._next_poll = 0

    @property
    def token(self):
        """Backend only. Use server_token() to authenticate to the media server."""
        with self._state:
            return self._token

    def status(self):
        with self._state:
            if self._pin_id and time.monotonic() >= self._until:
                self._clear_pin()
            return dict(connected=bool(self._token), pending=bool(self._pin_id))

    def _link(self):
        fragment = urlencode({"clientID": self.client_id, "code": self._code,
                              "context[device][product]": _PRODUCT})
        return dict(url="https://app.plex.tv/auth#?" + fragment, code=self._code,
                    expires=max(1, round(self._until - time.monotonic())))

    def start(self):
        """Return the sign-in URL and remaining seconds for the PC controller."""
        with self._network:
            with self._state:
                if self._token:
                    raise RuntimeError("Disconnect Plex before signing in again.")
                if self.status()["pending"]:
                    return self._link()
                client = self.client_id
            data = _request(client)
            pin_id, code = data.get("id"), data.get("code")
            ttl = data.get("expiresIn", 300)
            if (type(pin_id) is not int or not 0 < pin_id < 2**63
                    or not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{5,256}", code)
                    or type(ttl) is not int or ttl <= 0):
                raise RuntimeError(_INVALID)
            with self._state:
                if client != self.client_id:
                    raise RuntimeError("Plex sign-in was canceled.")
                self._pin_id, self._code = pin_id, code
                self._until = time.monotonic() + min(ttl, 1800)
                return self._link()

    def poll(self):
        """Ask Plex for the PIN result at most once per second."""
        with self._network:
            with self._state:
                state = self.status()
                if not state["pending"] or time.monotonic() < self._next_poll:
                    return state
                client, pin_id = self.client_id, self._pin_id
                self._next_poll = time.monotonic() + 1
            try:
                data = _request(client, pin_id=pin_id)
            except _Expired:
                with self._state:
                    if self.client_id == client:
                        self._clear_pin()
                    return self.status()
            with self._state:
                if self.client_id != client or not self.status()["pending"]:
                    return self.status()
                if (data.get("id", pin_id) != pin_id or data.get("code", self._code) != self._code
                        or data.get("clientIdentifier", client) != client):
                    raise RuntimeError(_INVALID)
                if data.get("authToken"):
                    self._token = _credential(data["authToken"])
                    self._clear_pin()
                return self.status()

    def server_token(self, machine_identifier: str) -> str:
        """Get only the token for the server identified by local PMS /identity."""
        if not isinstance(machine_identifier, str) or not machine_identifier.strip():
            raise RuntimeError("Could not identify the local Plex Media Server.")
        with self._network:
            with self._state:
                if not self._token:
                    raise RuntimeError("Sign in to Plex first.")
                if self._server and self._server[0] == machine_identifier:
                    return self._server[1]
                client, account = self.client_id, self._token
            try:
                resources = _request(client, account=account)
            except _Expired:
                with self._state:
                    if self.client_id == client:
                        self.disconnect()
                raise
            for item in resources:
                if not isinstance(item, dict) or item.get("clientIdentifier") != machine_identifier:
                    continue
                if "server" not in str(item.get("provides", "")).split(","):
                    continue
                if not item.get("accessToken"):
                    break
                with self._state:
                    if self.client_id != client:
                        raise RuntimeError("Plex was disconnected.")
                    token = _credential(item["accessToken"])
                    self._server = machine_identifier, token
                    return token
            raise RuntimeError("This Plex account has no access to the local server. "
                               "Check the server is claimed and sign in with an authorized account.")
