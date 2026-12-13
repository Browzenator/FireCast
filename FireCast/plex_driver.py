"""Plex Companion through a local Plex Media Server, without a third-party SDK.

Only the fixed loopback server receives the authentication header. The signed-in
player uses its own Plex access, including for legacy playMedia commands.
"""
from __future__ import annotations

import http.client
import ipaddress
import itertools
import json
import math
import re
import threading
import urllib.parse
from xml.etree import ElementTree


_ID = re.compile(r"[A-Za-z0-9._:-]{1,256}")
_NUMBER = re.compile(r"[1-9][0-9]{0,18}")
_READ_PATH = re.compile(
    r"/(?:clients|identity|status/sessions|search|hubs/search|library/(?:all|recentlyAdded|"
    r"sections(?:/[1-9][0-9]{0,18}(?:/(?:all|recentlyAdded|search))?)?|"
    r"metadata/[1-9][0-9]{0,18}(?:/children|/allLeaves)?))?"
)
_PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_ACTIONS = {"play": "play", "pause": "pause", "stop": "stop", "next": "skipNext",
            "previous": "skipPrevious", "seek": "seekTo"}
_MAX_RESPONSE = 16 * 1024 * 1024
_COMMANDS = itertools.count(1)
_COMMAND_LOCK = threading.Lock()
_BAD_RESPONSE = "Unexpected response from the local Plex Media Server."


class _Rejected(RuntimeError):
    """Preserve just the status for legacy endpoint detection."""

    def __init__(self, status):
        self.status = status
        if status in (401, 403):
            message = "Plex denied access. Sign in again with an account that can use this server."
        elif status == 404:
            message = "Plex could not find the requested item or player. Refresh the list and try again."
        elif 300 <= status < 400:
            message = "The local Plex server requested a redirect. Verify your local Plex setup."
        else:
            message = f"Plex rejected this request (status {status})."
        super().__init__(message)


def _request(path, params=None, *, token="", client_id="", target="", method="GET"):
    """No system proxies, redirects, arbitrary hosts or raw errors in the UI."""
    headers = {"Accept": "application/json", "X-Plex-Product": "FireCast",
               "X-Plex-Version": "1.0", "X-Plex-Platform": "Python"}
    if token:
        headers["X-Plex-Token"] = token
    if client_id:
        headers["X-Plex-Client-Identifier"] = client_id
    if target:
        headers["X-Plex-Target-Client-Identifier"] = target
    if params:
        path += "?" + urllib.parse.urlencode(params)
    conn = http.client.HTTPConnection("127.0.0.1", 32400, timeout=6)
    conn.set_debuglevel(0)
    try:
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise _Rejected(response.status)
        result = response.read(_MAX_RESPONSE + 1)
        if len(result) > _MAX_RESPONSE:
            raise RuntimeError("Plex returned too many items. Try a smaller selection.")
        return result.strip()
    except (OSError, http.client.HTTPException, ValueError, UnicodeError):
        raise RuntimeError("Open Plex Media Server on this PC and try again.") from None
    finally:
        conn.close()


def _decode(body):
    """Read the API JSON envelope or the XML form returned by older servers."""
    try:
        if body.startswith(b"<"):
            text = body.decode("utf-8")
            if "<!" in text or "\0" in text:
                raise ValueError
            root = ElementTree.fromstring(text)
            if root.tag != "MediaContainer":
                raise ValueError
            def convert(node):
                result = dict(node.attrib)
                for child in node:
                    tag = "Metadata" if child.tag in ("Video", "Track", "Photo") else child.tag
                    result.setdefault(tag, []).append(convert(child))
                return result
            return convert(root)
        container = json.loads(body)["MediaContainer"]
        if isinstance(container, dict):
            return container
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, ElementTree.ParseError):
        pass
    raise RuntimeError(_BAD_RESPONSE)


def _machine(info):
    value = info.get("machineIdentifier")
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RuntimeError("Could not identify the local Plex Media Server.")
    return value


def local_identity() -> str:
    """The unauthenticated server identity selects this PC's account resource."""
    return _machine(_decode(_request("/identity")))


def _rows(info, key):
    items = info.get(key) or []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise RuntimeError(_BAD_RESPONSE)
    return items


def _label(value, default):
    return " ".join(value.split())[:160] if isinstance(value, str) and value.strip() else default


def _rating_key(value):
    if isinstance(value, str):
        value = value.removeprefix("/library/metadata/")
    if not isinstance(value, (str, int)) or not _NUMBER.fullmatch(str(value)):
        raise ValueError("Choose a video from the Plex library.")
    return str(value)


def _check_command(body):
    # Fire TV may acknowledge with plain OK. Other players use a Response
    # element, sometimes without a closing tag, even on HTTP 200 errors.
    if not body or body.upper() == b"OK":
        return
    if body.startswith(b"<"):
        match = re.search(rb"""<Response\b[^>]*\bcode\s*=\s*["']([0-9]{3})["']""", body)
        if not match:
            raise RuntimeError(_BAD_RESPONSE)
        status = int(match.group(1))
    else:
        try:
            obj = json.loads(body)
            status = int(obj.get("Response", obj)["code"])
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            raise RuntimeError(_BAD_RESPONSE) from None
    if not 200 <= status < 300:
        raise _Rejected(status)


class PlexDriver:
    """Local PMS API and named Companion players. Never connect to a player URL."""

    def __init__(self, token: str, client_id: str, lan_ip: str):
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
            raise RuntimeError("Sign in to Plex before using this server.")
        if not isinstance(client_id, str) or not _ID.fullmatch(client_id):
            raise RuntimeError("Reconnect FireCast to Plex.")
        self._token = token
        self._client_id = client_id
        self._lan_ip = lan_ip

    def _send(self, path, params=None, **kwargs):
        return _request(path, params, token=self._token, client_id=self._client_id, **kwargs)

    def get_json(self, path, params=None):
        """Return a MediaContainer for internal use. Only expose projected fields."""
        if not isinstance(path, str) or not _READ_PATH.fullmatch(path):
            raise ValueError("Unsupported Plex library request.")
        if params is not None and (
            not isinstance(params, dict) or any(
                not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", key)
                or key.lower() in ("token", "x-plex-token", "x-plex-target-client-identifier")
                for key in params
            )
        ):
            raise ValueError("Unsupported Plex library parameters.")
        return _decode(self._send(path, params))

    def _clients(self):
        info = self.get_json("/clients")
        clients = {}
        for item in _rows(info, "Server") + _rows(info, "Player"):
            ident = item.get("machineIdentifier")
            if not isinstance(ident, str) or not _ID.fullmatch(ident) or ident == self._client_id:
                continue
            caps = item.get("protocolCapabilities")
            if isinstance(caps, str):
                caps = [c.strip().lower() for c in caps.split(",")]
            if caps and (not isinstance(caps, list) or "playback" not in caps):
                continue
            product = _label(item.get("product"), "Plex")
            name = _label(item.get("name") or item.get("title"), product)
            clients[ident] = dict(id=ident, name=name, product=product)
        return list(clients.values())

    def _sections(self):
        result = []
        for section in _rows(self.get_json("/library/sections"), "Directory"):
            key, kind = str(section.get("key", "")), section.get("type")
            if _NUMBER.fullmatch(key) and kind in ("movie", "show", "video", "clip"):
                result.append(dict(id=key, name=_label(section.get("title"), "Videos"), type=kind))
        return result

    def discover(self):
        server = self.get_json("/")
        return dict(name=_label(server.get("friendlyName"), "Plex Media Server"),
                    clients=self._clients(), sections=self._sections())

    def _verify_client(self, client):
        if (not isinstance(client, str) or not _ID.fullmatch(client)
                or not any(item["id"] == client for item in self._clients())):
            raise ValueError("Open Plex on the TV, enable remote control and refresh the player list.")

    def refresh(self, section: str):
        if (not isinstance(section, str) or not _NUMBER.fullmatch(section)
                or not any(item["id"] == section for item in self._sections())):
            raise ValueError("Choose an available Plex video library.")
        path = f"/library/sections/{section}/refresh"
        try:
            self._send(path, method="POST")
        except _Rejected as exc:
            if exc.status != 405:
                raise
            self._send(path)
        return {"ok": True}

    def _command(self, client, endpoint, params):
        with _COMMAND_LOCK:
            args = dict(params, commandID=next(_COMMANDS))
            body = self._send("/player/playback/" + endpoint, args, target=client)
        _check_command(body)

    def control(self, client: str, action: str, value: float = 0):
        if not isinstance(action, str) or action not in _ACTIONS:
            raise ValueError("Unsupported Plex player command.")
        params = {"type": "video"}
        if action == "seek":
            try:
                seconds = float(value)
            except (TypeError, ValueError, OverflowError):
                seconds = -1
            if not math.isfinite(seconds) or not 0 <= seconds <= 2147483:
                raise ValueError("Choose a valid position in the video.")
            params["offset"] = round(1000 * seconds)
        self._verify_client(client)
        self._command(client, _ACTIONS[action], params)
        return {"ok": True}

    def play(self, client: str, keys: list[str]):
        if not isinstance(keys, list) or not 1 <= len(keys) <= 100:
            raise ValueError("Choose between 1 and 100 Plex videos.")
        ids = [_rating_key(key) for key in keys]
        try:
            address = ipaddress.IPv4Address(self._lan_ip)
        except ValueError:
            address = None
        if not address or not any(address in net for net in _PRIVATE):
            raise RuntimeError("Connect this PC to the TV's home network and restart FireCast.")
        self._verify_client(client)
        machine = _machine(self.get_json("/"))
        provider = "com.plexapp.plugins.library"
        key = "/library/metadata/" + ids[0]
        if len(ids) == 1:
            uri = f"server://{machine}/{provider}{key}"
        else:
            path = "/library/metadata/" + ",".join(ids)
            uri = "library:///directory/" + urllib.parse.quote(path, safe="")
        server = dict(machineIdentifier=machine, address=str(address), port=32400, protocol="http")
        queue = dict(type="video", uri=uri, continuous=0, shuffle=0, repeat=0)
        try:
            self._command(client, "createPlayQueue", dict(server, **queue, source=machine, paused=0, offset=0))
        except _Rejected as exc:
            # Don't duplicate a command after a timeout or an unknown response.
            if exc.status not in (404, 405, 501):
                raise
            self._verify_client(client)
            created = _decode(self._send("/playQueues", queue, method="POST"))
            number = str(created.get("playQueueID", ""))
            if not _NUMBER.fullmatch(number):
                raise RuntimeError("Plex could not create a queue for the selected videos.")
            self._command(client, "playMedia", dict(
                server, type="video", offset=0, key=key, providerIdentifier=provider,
                containerKey=f"/playQueues/{number}?window=100&own=1"))
        return {"ok": True}
