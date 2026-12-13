"""Controller integration tests. Both listeners use loopback, with no real Plex or Tk calls."""
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import app


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "exports").mkdir()
        self.clip = self.root / "Home movies" / "Demo.mp4"
        self.clip.parent.mkdir()
        self.clip.write_bytes(b"fixture")

        plex = patch.object(app, "PlexPlugin", autospec=True)
        self.plex = plex.start().return_value
        self.addCleanup(plex.stop)
        picker = patch.object(app.subprocess, "check_output", return_value=b'""')
        self.picker = picker.start()
        self.addCleanup(picker.stop)

        self.station = app.Station(self.root, self.root / "cache")
        self.addCleanup(self.station.close)
        self.pc = self.station.serve("127.0.0.1", "127.0.0.2", 0)
        self.tv = self.station.url
        self.assertTrue(self.tv, self.station.warning)

    def request(self, base, path, data=None, expected=200, **headers):
        url = urlsplit(base)
        conn = HTTPConnection(url.hostname, url.port, timeout=4)
        try:
            if data is None:
                conn.request("GET", path, headers=headers)
            else:
                conn.request("POST", path, json.dumps(data).encode(), {
                    "Origin": base, "Content-Type": "application/json", "X-FireCast": "1", **headers,
                })
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, expected, (path, response.status, body[:100]))
            return response.headers, body
        finally:
            conn.close()

    def api(self, route, expected=200, **data):
        return json.loads(self.request(self.pc, "/api/" + route, data, expected)[1])

    def test_pc_assets_are_not_served_on_the_receiver(self):
        controller = self.request(self.pc, "/")[1]
        receiver = self.request(self.tv, "/")[1]
        for asset, kind in (("integrations.js", "javascript"), ("integrations.css", "css")):
            with self.subTest(asset=asset):
                self.assertIn(asset.encode(), controller)
                self.assertNotIn(asset.encode(), receiver)
                headers, body = self.request(self.pc, "/" + asset)
                self.assertIn(kind, headers["Content-Type"])
                self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
                self.assertEqual(body, (app.HERE / asset).read_bytes())
                self.assertTrue(body)
                self.request(self.tv, "/" + asset, expected=404)
        for base in (self.pc, self.tv):
            for path in ("/folders.json", "/cache/folders.json", "/plex_plugin.py"):
                self.request(base, path, expected=404)

    def test_only_the_local_controller_can_manage_integrations(self):
        headers, reply = self.request(self.tv, "/sync", {})
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.api("pair", code=json.loads(reply)["code"])
        routes = ["folders", "folder/add", "folder/remove"]
        routes.extend("plex/" + action for action in (
            "status", "start", "poll", "disconnect", "discover", "browse", "match",
            "refresh", "play", "control",
        ))
        for route in routes:
            path = "/api/" + route
            with self.subTest(route=route):
                self.request(self.tv, path, {}, 404, Cookie=cookie)
                self.request(self.pc, path, {}, 403, Origin=self.tv)
                self.request(self.pc, path, {}, 403, **{"X-FireCast": ""})
                self.request(self.pc, path, {}, 403, **{"Sec-Fetch-Site": "cross-site"})
        self.picker.assert_not_called()
        self.plex.api.assert_not_called()

    def test_folder_picker_scan_and_forget(self):
        self.assertEqual(self.api("folders"), [])
        self.assertEqual(self.api("scan"), [])
        self.picker.return_value = json.dumps(str(self.clip.parent)).encode()
        folder = self.api("folder/add", path=str(self.root))
        args = self.picker.call_args.args[0]
        self.assertIn("--folder", args)
        self.assertEqual(args[args.index("--choose") + 1], str(self.root / "exports"))
        self.assertEqual(folder["path"], str(self.clip.parent))
        self.assertEqual(self.api("folders"), [folder])
        items = self.api("scan")
        self.assertEqual([item["name"] for item in items], [self.clip.name])
        self.assertNotIn(str(self.root), repr(items))
        self.assertEqual(self.api("folder/remove", id=folder["id"]), {"ok": True})
        self.assertEqual(self.api("folders"), [])
        self.assertEqual(self.api("scan"), [])
        self.request(self.pc, "/preview/" + items[0]["id"], expected=400)
        self.api("folder/remove", expected=400, id=folder["id"])
        self.assertEqual(self.clip.read_bytes(), b"fixture")

    def test_picker_failure_cancel_and_recovery(self):
        self.picker.side_effect = [OSError("synthetic failure"), b"invalid", b'""',
                                   json.dumps(str(self.clip)).encode()]
        with self.station.picker:
            self.api("folder/add", expected=400)
            self.picker.assert_not_called()
        for _ in range(2):
            error = self.api("folder/add", expected=400)
            self.assertIn("error", error)
            self.assertNotIn("synthetic failure", error["error"])
        self.assertIsNone(self.api("folder/add"))
        self.assertEqual(self.api("folders"), [])
        self.assertEqual(self.api("pick")["name"], self.clip.name)
        self.assertNotIn("--folder", self.picker.call_args.args[0])

    def test_picker_subprocess_arguments_reach_the_right_dialog(self):
        for route, folder in (("pick", False), ("folder/add", True)):
            with self.subTest(route=route):
                self.assertIsNone(self.api(route))
                command = self.picker.call_args.args[0]
                argv = command[command.index("--choose") - 1:]
                with patch.object(app.sys, "argv", argv), patch.object(app, "choose_file") as picker:
                    app.launch()
                    picker.assert_called_once_with(str(self.root / "exports"), folder)

    def test_plex_dispatch_uses_the_station_address(self):
        self.plex.api.return_value = {"ok": True}
        request = {"client": "screen", "keys": ["2", "3"]}
        self.assertEqual(self.api("plex/play", **request), {"ok": True})
        self.plex.api.assert_called_once_with("play", request, urlsplit(self.tv).hostname)
        self.plex.api.side_effect = RuntimeError("Plex unavailable.")
        self.assertEqual(self.api("plex/status", expected=400), {"error": "Plex unavailable."})
        self.assertEqual(self.api("folders"), [])


if __name__ == "__main__":
    unittest.main()
