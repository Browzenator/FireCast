"""Plex controller tests with no network, account or real video files."""
import unittest
from pathlib import PureWindowsPath
from unittest.mock import Mock, patch

from plex_plugin import PlexPlugin


def video(key="12", path=r"D:\Videos\Export.mp4"):
    return dict(ratingKey=key, type="movie", title="Export", duration="9615",
                Media=[dict(videoResolution="4k", Part=[dict(file=path)])])


class PlexPluginTests(unittest.TestCase):
    def setUp(self):
        def mock(name):
            patcher = patch("plex_plugin." + name)
            self.addCleanup(patcher.stop)
            return patcher.start()

        self.identity = mock("local_identity")
        self.identity.return_value = "machine"
        self.link = mock("PlexLink").return_value
        self.link.client_id = "firecast"
        self.link.status.return_value = dict(connected=True, pending=False)
        self.link.server_token.return_value = "server-credential"
        self.factory = mock("PlexDriver")
        self.driver = self.factory.return_value
        self.driver.discover.return_value = dict(
            name="PC", clients=[dict(id="tv", name="TV", product="Plex")],
            sections=[dict(id="2", name="Exports", type="movie"),
                      dict(id="3", name="Series", type="show")])
        self.library = Mock()
        self.library.path.return_value = PureWindowsPath(r"D:\Videos\Export.mp4")
        self.plugin = PlexPlugin(self.library)

    def api(self, op, **req):
        return self.plugin.api(op, req, "192.168.1.2")

    def test_no_network_beyond_loopback_until_opt_in(self):
        self.link.status.return_value = dict(connected=False, pending=False)
        self.identity.side_effect = RuntimeError("PMS unavailable")
        self.assertEqual(self.api("status"), dict(available=False, connected=False, pending=False))
        with self.assertRaises(RuntimeError):
            self.api("start")
        self.link.start.assert_not_called()
        self.identity.side_effect = None
        self.assertTrue(self.api("status")["available"])
        with self.assertRaises(RuntimeError):
            self.api("discover")
        self.link.server_token.assert_not_called()
        self.assertEqual(self.api("start"), self.link.start.return_value)
        self.assertEqual(self.api("poll"), self.link.poll.return_value)

    def test_discovery_cache_and_session_reset(self):
        self.api("discover")
        self.api("discover")
        self.link.server_token.assert_called_once_with("machine")
        self.factory.assert_called_once_with("server-credential", "firecast", "192.168.1.2")
        self.driver.get_json.return_value = dict(Metadata=[video()])
        self.api("browse", section="2")
        self.api("play", client="tv", keys=["12"])
        self.driver.play.assert_called_once_with("tv", ["12"])
        self.assertEqual(self.api("disconnect"), {"ok": True})
        self.link.disconnect.assert_called_once_with()
        with self.assertRaises(RuntimeError):
            self.api("browse", section="2")
        self.api("discover")
        self.assertEqual(self.factory.call_count, 2)
        with self.assertRaises(ValueError):
            self.api("play", client="tv", keys=["12"])

    def test_browse_paged_search_exposes_only_public_fields(self):
        self.api("discover")
        item = dict(video(), type="episode", parentIndex=2, index=5, grandparentTitle="Series")
        self.driver.get_json.return_value = dict(totalSize="62", Metadata=[
            item, dict(video("13"), librarySectionID="4"), video("invalid")])
        result = self.api("browse", query="  port ", offset=50, section="3")
        self.driver.get_json.assert_called_once_with("/library/sections/3/all", {
            "type": 4, "sort": "addedAt:desc", "X-Plex-Container-Start": 50,
            "X-Plex-Container-Size": 50, "title": "port"})
        self.assertEqual(result, dict(total=62, more=True, items=[
            dict(key="12", title="Series · S02E05 Export", seconds=9, resolution="4K")]))
        with self.assertRaises(ValueError):
            self.api("play", client="tv", keys=["12", "13"])
        self.driver.play.assert_not_called()

    def test_only_discovered_targets_and_returned_keys(self):
        self.api("discover")
        for op, req in (("browse", dict(section="1")),
                        ("browse", dict(section="2", offset=-1)),
                        ("refresh", dict(section="../2")),
                        ("play", dict(client="tv", keys=["12"])),
                        ("control", dict(client="unknown", action="pause"))):
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.api(op, **req)
        self.driver.refresh.assert_not_called()
        self.driver.control.assert_not_called()
        self.driver.play.assert_not_called()
        self.driver.get_json.assert_not_called()
        self.api("control", client="tv", action="seek", value=4.5)
        self.driver.control.assert_called_once_with("tv", "seek", 4.5)
        self.api("refresh", section="2")
        self.driver.refresh.assert_called_once_with("2")

    def test_match_requires_catalog_file_and_exact_path(self):
        self.api("discover")
        self.driver.get_json.side_effect = [
            dict(totalSize=2, Metadata=[video("31", r"D:\Other\Export.mp4")]),
            dict(totalSize=2, Metadata=[video("32", "d:/videos/EXPORT.mp4")])]
        result = self.api("match", section="2", id="known")
        self.library.path.assert_called_once_with("known")
        self.assertEqual(result, dict(key="32", title="Export", seconds=9, resolution="4K"))
        self.assertEqual(self.driver.get_json.call_args.args[1]["type"], 1)
        self.assertEqual(self.driver.get_json.call_args.args[1]["X-Plex-Container-Start"], 1)
        self.api("play", client="tv", keys=["32"])
        with self.assertRaises(ValueError):
            self.api("play", client="tv", keys=["31"])
        self.library.path.side_effect = ValueError("Unknown ID")
        with self.assertRaises(ValueError):
            self.api("match", section="2", id="unknown")

    def test_no_match_for_alternate_version_or_multipart(self):
        self.api("discover")
        multi, parts = video(), video()
        multi["Media"].append(dict(Part=[dict(file=r"D:\Other\Export.mp4")]))
        parts["Media"][0]["Part"].append(dict(file=r"D:\Other\Export2.mp4"))
        for row in (multi, parts, video(path=r"D:\Other\Export.mp4")):
            self.driver.get_json.return_value = dict(Metadata=[row])
            with self.assertRaisesRegex(ValueError, "browser mode"):
                self.api("match", section="2", id="known")
        with self.assertRaises(ValueError):
            self.api("play", client="tv", keys=["12"])

    def test_match_stops_at_scan_limit_and_never_authorizes_scanned_titles(self):
        self.api("discover")
        self.driver.get_json.return_value = dict(
            totalSize=5000, Metadata=[video(path="D:/Other/Export.mp4")] * 200)
        with self.assertRaisesRegex(ValueError, "2,000"):
            self.api("match", section="2", id="known")
        self.assertEqual(self.driver.get_json.call_count, 10)
        with self.assertRaises(ValueError):
            self.api("play", client="tv", keys=["12"])


if __name__ == "__main__":
    unittest.main()
