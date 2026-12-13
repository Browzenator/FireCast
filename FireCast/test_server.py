"""Exercise both HTTP listeners on loopback. Run from FireCast with python -B -m unittest test_server."""
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import app
import session


class ServerTests(unittest.TestCase):
    # More than a single read, with stable byte offsets for seek tests.
    video = bytes(range(256)) * 1100

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.clip = root / "exports" / "Example.mp4"
        self.clip.parent.mkdir()
        self.clip.write_bytes(self.video)
        self.station = app.Station(root, root / "cache")
        self.addCleanup(self.station.close)
        self.pc = self.station.serve("127.0.0.1", "127.0.0.2", 0)
        self.tv = self.station.url
        self.assertTrue(self.tv, self.station.warning)
        self.key = self.api("scan")[0]["id"]

    def request(self, origin, route, *, method="GET", body=None, status=200, **headers):
        target = urlsplit(origin)
        conn = HTTPConnection(target.hostname, target.port, timeout=4)
        try:
            conn.request(method, route, body, headers)
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, status, (method, route, data[:120]))
            return response.headers, data
        finally:
            conn.close()

    def post(self, origin, route, payload, status=200, **headers):
        fields = {"Content-Type": "application/json", "Origin": origin, **headers}
        response, data = self.request(origin, route, method="POST", status=status,
                                      body=json.dumps(payload).encode(), **fields)
        return response, json.loads(data)

    def api(self, name, expected=200, **params):
        return self.post(self.pc, "/api/" + name, params, expected, **{"X-FireCast": "1"})[1]

    def test_reuse_controller_on_current_port(self):
        port = urlsplit(self.pc).port
        with patch.object(app, "PORT", port):
            second = Mock()
            second.serve.side_effect = OSError(app.errno.EADDRINUSE, "Busy")
            url, started = app.start_controller(second, "", self.clip)
        self.assertFalse(started)
        self.assertEqual(url, self.pc + "/#" + self.key)
        self.assertEqual(self.api("status")["focus"], self.key)

    def test_older_controller_uses_a_different_port(self):
        service = Mock()
        service.serve.side_effect = [OSError(app.errno.EADDRINUSE, "Busy"), "http://127.0.0.1:8788"]
        with patch.object(app.http.client, "HTTPConnection") as constructor:
            conn = constructor.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.headers.get_content_type.return_value = "application/json"
            response.read.return_value = b'{"app":"firecast","version":2}'
            url, started = app.start_controller(service, "", self.clip)
            conn.request.assert_called_once_with("GET", "/health")
        self.assertTrue(started)
        self.assertEqual(url, "http://127.0.0.1:8788/")
        service.serve.assert_called_with("127.0.0.1", "", app.PORT + 1)

    def hello(self):
        headers, response = self.post(self.tv, "/sync", {})
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertFalse(response["paired"])
        self.assertRegex(response["code"], r"^\d{4}$")
        return cookie.split(";")[0], response["code"]

    def sync(self, cookie, **feedback):
        return self.post(self.tv, "/sync", feedback, Cookie=cookie)[1]

    def cast(self):
        self.cookie, code = self.hello()
        self.api("pair", code=code)
        self.api("cast", id=self.key)
        self.media = self.sync(self.cookie)["media"]
        self.route = "/video/" + self.media

    def test_pairing_and_receiver_isolation(self):
        self.api("cast", expected=400, id=self.key)
        first, code = self.hello()
        second, other = self.hello()
        self.assertNotEqual(code, other)
        self.assertEqual(self.sync(first)["code"], code)
        self.assertCountEqual(self.api("status")["waiting"], [code, other])
        self.api("pair", expected=400, code="wrong")
        self.api("pair", code=code)
        self.api("pair", expected=400, code=other)
        self.api("cast", id=self.key)
        state = self.api("status")
        self.assertTrue(state["connected"])
        self.assertEqual(state["waiting"], [])
        self.assertEqual(state["tv"], self.tv)
        media = self.sync(first)["media"]
        self.assertEqual(media, state["media"])
        self.assertNotEqual(media, self.key)
        outsider = self.sync(second, media=media, status="playing")
        self.assertEqual(set(outsider), {"paired", "code"})
        self.assertFalse(outsider["paired"])
        self.assertEqual(self.api("status")["status"], "loading")
        for cookie in ("", "fc_screen=broken", second):
            self.request(self.tv, "/video/" + media, Cookie=cookie, status=404)
        token = first.partition("=")[2]
        self.assertIsNone(self.station.players.access(token, "127.0.0.3", media))
        self.request(self.tv, "/video/" + self.key, Cookie=first, status=404)
        self.request(self.pc, "/video/" + media, Cookie=first, status=404)
        for route in ("/health", "/preview/" + self.key, "/thumb/" + self.key, "/console.js"):
            self.request(self.tv, route, Cookie=first, status=404)
        for route in ("/api/status", "/api/scan", "/api/quit", "/drop/test.mp4"):
            self.post(self.tv, route, {}, 404, Cookie=first, **{"X-FireCast": "1"})
        self.assertFalse(self.station.quit.is_set())

    def test_head_and_byte_ranges(self):
        self.cast()
        size = len(self.video)
        for method in ("HEAD", "GET"):
            headers, data = self.request(self.tv, self.route, method=method, Cookie=self.cookie)
            self.assertEqual(headers["Content-Type"], "video/mp4")
            self.assertEqual(headers["Accept-Ranges"], "bytes")
            self.assertEqual(int(headers["Content-Length"]), size)
            self.assertEqual(data, self.video if method == "GET" else b"")
            for span, start, end in (("0-0", 0, 1), ("4-12", 4, 13), ("-8", size-8, size),
                                     ("15-", 15, size), ("53-999999", 53, size)):
                with self.subTest(method=method, span=span):
                    headers, data = self.request(self.tv, self.route, method=method, Cookie=self.cookie,
                                                 Range="bytes=" + span, status=206)
                    self.assertEqual(headers["Content-Range"], f"bytes {start}-{end-1}/{size}")
                    self.assertEqual(int(headers["Content-Length"]), end - start)
                    self.assertEqual(data, self.video[start:end] if method == "GET" else b"")
        for value in ("bytes=-", "bytes=-0", "bytes=2-1", f"bytes={size}-", "bytes=0-1,3-5", "bad"):
            headers, data = self.request(self.tv, self.route, Cookie=self.cookie, Range=value, status=416)
            self.assertEqual(headers["Content-Range"], f"bytes */{size}")
            self.assertEqual(data, b"")

    def test_controls_feedback_and_acknowledgement(self):
        self.cast()
        self.api("control", media=self.media, action="pause")
        self.api("control", media=self.media, action="seek", value=31.5)
        self.api("control", media=self.media, action="volume", value=2)
        self.api("control", media=self.media, action="loop", value=1)
        self.api("control", media=self.media, action="bogus", expected=400)
        commands = self.sync(self.cookie)["commands"]
        self.assertEqual([(c["action"], c["value"]) for c in commands],
                         [("pause", 0), ("seek", 31.5), ("volume", 1), ("loop", 1)])
        self.assertEqual(self.sync(self.cookie, seq=commands[0]["seq"])["commands"], commands[1:])
        reply = self.sync(self.cookie, media=self.media, status="paused", position=31.5,
                          duration=100, seq=commands[-1]["seq"])
        self.assertEqual(reply["commands"], [])
        state = self.api("status")
        self.assertEqual((state["status"], state["position"], state["duration"]), ("paused", 31.5, 100))
        self.assertTrue(state["loop"])
        self.api("control", media=self.media, action="play")
        pending = self.sync(self.cookie, seq=reply["seq"])["commands"]
        self.assertEqual([c["action"] for c in pending], ["play"])

    def test_recast_stop_and_disconnect_revoke_streams(self):
        self.cast()
        self.api("control", media=self.media, action="pause")
        self.api("cast", id=self.key)
        current = self.sync(self.cookie, media=self.media, status="ended")
        self.assertNotEqual(current["media"], self.media)
        self.assertEqual(current["commands"], [])
        self.assertEqual(self.api("status")["status"], "loading")
        self.api("control", media=self.media, action="stop", expected=400)
        self.request(self.tv, self.route, Cookie=self.cookie, status=404)
        self.api("control", media=current["media"], action="stop")
        self.request(self.tv, "/video/" + current["media"], Cookie=self.cookie, status=404)
        self.assertTrue(self.api("status")["paired"])
        self.api("cast", id=self.key)
        route = "/video/" + self.sync(self.cookie)["media"]
        self.api("disconnect")
        self.assertFalse(self.api("status")["paired"])
        self.request(self.tv, route, Cookie=self.cookie, status=404)
        self.assertFalse(self.sync(self.cookie)["paired"])

    def test_expired_screen_and_session(self):
        with patch.object(session, "time") as clock:
            clock.monotonic.return_value = 100
            _, code = self.hello()
            clock.monotonic.return_value = 110
            self.api("pair", expected=400, code=code)
            self.cast()
            clock.monotonic.return_value = 120
            self.assertFalse(self.api("status")["connected"])
            self.assertTrue(self.api("status")["paired"])
            self.api("cast", expected=400, id=self.key)
            clock.monotonic.return_value = 235
            self.request(self.tv, self.route, Cookie=self.cookie, status=404)
            self.assertFalse(self.api("status")["paired"])

    def test_compatible_copy_and_stale_catalog_id(self):
        self.cast()
        self.api("cast", expected=400, id=self.key, compatible=True)
        (self.station.library.cache / (self.key + ".mp4")).write_bytes(b"converted video")
        self.api("cast", id=self.key, compatible=True)
        route = "/video/" + self.sync(self.cookie)["media"]
        self.assertEqual(self.request(self.tv, route, Cookie=self.cookie)[1], b"converted video")
        self.assertEqual(self.request(self.pc, "/preview/" + self.key)[1], self.video)
        self.clip.write_bytes(b"different file")
        self.api("cast", expected=400, id=self.key)
        self.request(self.tv, route, Cookie=self.cookie, status=400)
        self.assertNotEqual(self.key, self.api("scan")[0]["id"])

    def auto_cast(self):
        self.cookie, code = self.hello()
        self.api("pair", code=code)
        self.uhd = self.station.library.cache / (self.key + "-4k.mp4")
        self.hd = self.station.library.cache / (self.key + ".mp4")
        self.uhd.write_bytes(b"optimized 4k")
        self.hd.write_bytes(b"hd copy")
        with patch.object(self.station.library, "probe", return_value={"auto":"4k"}):
            job = self.api("prepare", id=self.key, mode="auto")
        self.assertEqual((job["state"], job["profile"]), ("ready", "4k"))
        self.api("cast", id=self.key, mode="auto", profile=job["profile"])
        self.media = self.sync(self.cookie)["media"]
        self.route = "/video/" + self.media

    def test_auto_4k_error_switches_stream_and_resumes_once(self):
        self.auto_cast()
        self.assertEqual(self.request(self.tv, self.route, Cookie=self.cookie)[1], b"optimized 4k")
        self.api("control", media=self.media, action="loop", value=1)
        self.sync(self.cookie, media=self.media, status="playing", position=32, volume=.45)
        backup = self.sync(self.cookie, media=self.media, status="error", position=0, volume=.45)
        self.assertNotEqual(backup["media"], self.media)
        self.assertEqual(backup["fallback"]["state"], "ready")
        self.assertEqual([(v["action"], v["value"]) for v in backup["commands"]],
                         [("seek",32), ("volume",.45), ("loop",1)])
        self.request(self.tv, self.route, Cookie=self.cookie, status=404)
        self.assertEqual(self.request(self.tv, "/video/"+backup["media"], Cookie=self.cookie)[1], b"hd copy")
        after = self.sync(self.cookie, media=backup["media"], status="error")
        self.assertEqual(backup["media"], after["media"])
        self.assertEqual(self.api("status")["profile"], "hd")
        with patch.object(self.station.library, "probe", return_value={"auto":"4k"}):
            self.assertEqual(self.api("prepare", id=self.key, mode="auto")["profile"], "hd")
            self.assertEqual(self.api("prepare", id=self.key, mode="4k")["profile"], "4k")
            self.api("disconnect")
            self.assertEqual(self.api("prepare", id=self.key, mode="auto")["profile"], "4k")

    def test_auto_waits_for_stall_and_does_not_override_remote(self):
        with patch.object(session, "time") as clock:
            clock.monotonic.return_value = 100
            self.auto_cast()
            for status in ("paused", "blocked", "ended", "playing", "loading"):
                for tick in range(18):
                    clock.monotonic.return_value += 1
                    position = tick+1 if status=="playing" else 0
                    out = self.sync(self.cookie, media=self.media, status=status, position=position)
                    if status=="loading" and tick>=14:
                        self.assertNotEqual(self.media,out["media"])
                        return
                    self.assertEqual(self.media,out["media"])
            self.fail("A long stall did not switch to HD")

    def test_recovery_can_be_stopped_and_manual_cast_is_unchanged(self):
        self.auto_cast()
        job = dict(state="working", percent=25, message="Preparing")
        with patch.object(self.station.library, "prepare", return_value=job):
            pending = self.sync(self.cookie, media=self.media, status="error")
        self.assertEqual(pending["fallback"], job)
        self.api("control", media=self.media, action="stop")
        self.assertFalse(self.sync(self.cookie, media=self.media, status="error")["media"])
        for mode in ("4k", "original", "hd"):
            self.api("cast", id=self.key, mode=mode)
            manual = self.sync(self.cookie)["media"]
            self.assertEqual(self.sync(self.cookie, media=manual, status="error")["media"],manual)
            self.assertIsNone(self.api("status")["fallback"])
        self.api("prepare",id=self.key,mode="../4k",expected=400)

    def test_request_guards(self):
        for origin, route in ((self.tv, "/sync"), (self.pc, "/api/quit")):
            for invalid in ({"Host": "invalid.test"}, {"Origin": "null"}, {"Origin": self.tv + ".invalid"},
                            {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
                self.post(origin, route, {}, 403, **{"X-FireCast": "1", **invalid})
        self.post(self.pc, "/api/quit", {}, 403)
        self.assertFalse(self.station.quit.is_set())
        self.post(self.tv, "/sync", [], 400)
        self.post(self.tv, "/sync", {}, 400, **{"Content-Type": "text/plain"})
        self.post(self.tv, "/sync", {"data": "x" * 16384}, 400)
        self.api("open", expected=400, path="relative.mp4")
        self.api("cast", expected=400, id="../Example.mp4")
        self.post(self.pc, "/drop/..%2FExample.mp4", {}, 400, **{"X-FireCast": "1"})
        self.assertEqual(self.clip.read_bytes(), self.video)


if __name__ == "__main__":
    unittest.main()
