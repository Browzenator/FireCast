"""Exercise Plex discovery and playback with fake loopback responses only."""
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import plex_driver as driver


def envelope(**fields):
    return json.dumps({"MediaContainer": fields}).encode()


SERVER = envelope(machineIdentifier="test-server", friendlyName="Local movies",
                  myPlexUsername="not-for-display")
TV = dict(name="Den", machineIdentifier="test-player", product="Plex for Android (TV)",
          protocolCapabilities="timeline,playback,playqueues")
CLIENTS = envelope(Server=[TV, TV, dict(TV, machineIdentifier="other", protocolCapabilities="timeline")])
LIBRARIES = envelope(Directory=[
    dict(type="movie", title="Exports", key="4", Location=[dict(path="not-for-display")]),
    dict(type="show", title="Shows", key=7), dict(type="artist", title="Music", key=3)])


class PlexDriverTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.replies = [], []
        http = patch.object(driver.http.client, "HTTPConnection")
        self.http = http.start()
        self.addCleanup(http.stop)
        self.http.side_effect = self.connect
        self.pms = driver.PlexDriver("fake-secret", "test-controller", "192.168.0.9")

    def connect(self, host, port, timeout):
        self.assertEqual((host, port), ("127.0.0.1", 32400))
        self.assertTrue(0 < timeout <= 10)
        self.assertTrue(self.replies, "Unexpected HTTP request")
        status, payload = self.replies.pop(0)
        owner = self

        class Response:
            def set_debuglevel(self, level):
                owner.assertEqual(level, 0)

            def request(self, method, url, headers):
                parts = urlsplit(url)
                owner.assertFalse(parts.netloc)
                owner.assertNotIn("fake-secret", url)
                owner.calls.append((method, parts.path, parse_qs(parts.query), headers))

            def getresponse(self):
                if isinstance(payload, Exception):
                    raise payload
                self.status = status
                return self

            def read(self, size):
                owner.assertTrue(0 < size <= 32 * 1024 * 1024)
                return payload[:size]

            def close(self):
                pass

        return Response()

    def respond(self, *values):
        self.replies.extend(v if isinstance(v, tuple) else (200, v) for v in values)

    def test_identity_discovery_and_visibility(self):
        self.respond(SERVER, SERVER, CLIENTS, LIBRARIES)
        self.assertEqual(driver.local_identity(), "test-server")
        self.assertNotIn("X-Plex-Token", self.calls[0][3])
        info = self.pms.discover()
        self.assertEqual(info["name"], "Local movies")
        self.assertEqual(info["clients"], [dict(id="test-player", name="Den", product=TV["product"])])
        self.assertEqual(info["sections"], [dict(id="4", name="Exports", type="movie"),
                                            dict(id="7", name="Shows", type="show")])
        self.assertNotIn("not-for-display", json.dumps(info))
        self.assertEqual([c[1] for c in self.calls], ["/identity", "/", "/clients", "/library/sections"])
        for _, _, _, headers in self.calls[1:]:
            self.assertEqual(headers["X-Plex-Token"], "fake-secret")
            self.assertEqual(headers["X-Plex-Client-Identifier"], "test-controller")

    def test_old_xml_servers_and_paged_library(self):
        self.respond(b'<MediaContainer machineIdentifier="media-pc"/>',
                     b'<MediaContainer><Video ratingKey="17"><Media><Part file="clip.mp4"/>'
                     b'</Media></Video></MediaContainer>')
        self.assertEqual(driver.local_identity(), "media-pc")
        query = {"X-Plex-Container-Start": 50, "X-Plex-Container-Size": 50, "title": "A & B"}
        info = self.pms.get_json("/library/sections/4/all", query)
        self.assertEqual(info["Metadata"][0]["Media"][0]["Part"][0]["file"], "clip.mp4")
        self.assertEqual(self.calls[1][2]["title"], ["A & B"])

    def test_modern_queue_order_and_command_ids(self):
        self.respond(CLIENTS, SERVER, b"OK", CLIENTS, SERVER, b'<Response code="200" status="OK"/>')
        self.assertEqual(self.pms.play("test-player", ["17"]), {"ok": True})
        self.assertEqual(self.pms.play("test-player", ["17", "/library/metadata/8", "999"]), {"ok": True})
        command, queue = self.calls[2], self.calls[5]
        self.assertEqual(command[1], "/player/playback/createPlayQueue")
        self.assertEqual(command[3]["X-Plex-Target-Client-Identifier"], "test-player")
        self.assertEqual(command[2]["address"], ["192.168.0.9"])
        self.assertEqual(command[2]["machineIdentifier"], ["test-server"])
        self.assertEqual(command[2]["uri"], ["server://test-server/com.plexapp.plugins.library/library/metadata/17"])
        self.assertEqual(queue[2]["uri"], ["library:///directory/%2Flibrary%2Fmetadata%2F17%2C8%2C999"])
        self.assertGreater(int(queue[2]["commandID"][0]), int(command[2]["commandID"][0]))
        self.assertNotIn("token", command[2])

    def test_legacy_client_has_no_delegation_or_account_token_in_command(self):
        self.respond(CLIENTS, SERVER, (405, b"unsupported"), CLIENTS, envelope(playQueueID=99), b"OK")
        self.pms.play("test-player", ["2", "4"])
        self.assertEqual(self.calls[-2][:2], ("POST", "/playQueues"))
        _, path, params, _ = self.calls[-1]
        self.assertEqual(path, "/player/playback/playMedia")
        self.assertEqual(params["containerKey"], ["/playQueues/99?window=100&own=1"])
        self.assertEqual(params["key"], ["/library/metadata/2"])
        self.assertNotIn("token", params)
        self.assertNotIn("/security/token", [c[1] for c in self.calls])

    def test_controls_and_library_rescan(self):
        for action, endpoint in (("seek", "seekTo"), ("play", "play"), ("pause", "pause"),
                                 ("next", "skipNext"), ("previous", "skipPrevious"), ("stop", "stop")):
            self.respond(CLIENTS, b'{"Response":{"code":"200"}}')
            self.assertEqual(self.pms.control("test-player", action, 27.25), {"ok": True})
            _, path, params, headers = self.calls[-1]
            self.assertEqual(path, "/player/playback/" + endpoint)
            self.assertEqual(headers["X-Plex-Target-Client-Identifier"], "test-player")
            if action == "seek":
                self.assertEqual(params["offset"], ["27250"])
        self.respond(LIBRARIES, (204, b""))
        self.assertEqual(self.pms.refresh("4"), {"ok": True})
        self.assertEqual(self.calls[-1][:2], ("POST", "/library/sections/4/refresh"))

    def test_reject_unknown_targets_and_unsafe_paths(self):
        for key in ("", "../12", "0", "1&extra=2", "/library/metadata/2/children", True):
            with self.assertRaises(ValueError):
                self.pms.play("test-player", [key])
        for path in ("//outside.invalid/", "http://outside.invalid", "/library/sections/1/refresh",
                     "/library/sections/../../plugins", "/clients?token=abc", "/clients\n"):
            with self.assertRaises(ValueError):
                self.pms.get_json(path)
        for value in (None, float("inf"), float("nan"), -1):
            with self.assertRaises(ValueError):
                self.pms.control("test-player", "seek", value)
        with self.assertRaises(ValueError):
            self.pms.control("tv\r\ninvalid", "stop")
        with self.assertRaises(ValueError):
            self.pms.get_json("/clients", {"X-Plex-Token": "invalid"})
        with self.assertRaises(RuntimeError):
            driver.PlexDriver("fake-secret", "test-controller", "127.0.0.1").play("test-player", ["2"])
        self.assertFalse(self.calls)
        self.respond(CLIENTS, LIBRARIES)
        with self.assertRaises(ValueError):
            self.pms.play("not-a-player", ["2"])
        with self.assertRaises(ValueError):
            self.pms.refresh("3")
        self.assertEqual([c[1] for c in self.calls], ["/clients", "/library/sections"])

    def test_fail_closed_and_sanitize_errors(self):
        for response in ((302, b"fake-secret"), (401, b"fake-secret"), (500, b"fake-secret"),
                         OSError("fake-secret"), b'{"error":"fake-secret"}',
                         b'<!DOCTYPE foo><MediaContainer/>'):
            self.respond(response)
            with self.assertRaises(RuntimeError) as err:
                self.pms.get_json("/")
            self.assertNotIn("fake-secret", str(err.exception))
        self.respond(CLIENTS, SERVER, TimeoutError("fake-secret"))
        with self.assertRaises(RuntimeError):
            self.pms.play("test-player", ["7"])
        self.assertFalse(self.replies)
        self.respond(CLIENTS, b'<Response code="500" status="fake-secret"/>')
        with self.assertRaises(RuntimeError) as err:
            self.pms.control("test-player", "play")
        self.assertNotIn("fake-secret", str(err.exception))


if __name__ == "__main__":
    unittest.main()
