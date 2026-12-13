"""Exercise local folder selection and catalog scanning with disposable fixtures."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __package__:
    from . import folders
    from .media import Catalog
else:
    import folders
    from media import Catalog


class FolderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cache = self.root / "private"
        self.settings = self.cache / "folders.json"
        self.store = folders.FolderStore(self.settings)
        self.catalog = Catalog(self.root, self.cache, folder_store=self.store)
        self.clips = self.root / "Local clips"
        self.clips.mkdir()

    def file(self, relative):
        video = self.root / relative
        video.parent.mkdir(exist_ok=True, parents=True)
        video.write_bytes(b"sample")
        return video

    def test_persistence_deduplication_and_removal(self):
        self.file("exports/Default.mp4")
        clip = self.file("Local clips/Nested/Favorite.Movie.MKV")
        self.file("Local clips/.hidden/Skip.mp4")
        self.file("Local clips/.Skip.mp4")
        self.file("Local clips/Skip.txt")
        self.assertEqual([row["name"] for row in self.catalog.scan()], ["Default.mp4"])
        self.assertFalse(self.settings.exists())
        row = self.store.add(self.clips)
        self.assertEqual(set(row), {"name", "id", "path"})
        self.assertEqual(row["name"], self.clips.name)
        self.assertEqual(row["path"], str(self.clips))
        self.assertNotIn(str(self.root), row["id"])
        self.assertEqual(self.store.add(self.clips), row)
        self.assertEqual(folders.FolderStore(self.settings).list(), [row])
        self.assertEqual(folders.FolderStore(self.settings).paths(), [self.clips])
        nested = self.store.add(clip.parent)
        items = self.catalog.scan()
        self.assertCountEqual([v["name"] for v in items], ["Default.mp4", clip.name])
        self.assertNotIn(str(self.root), repr(items))
        key = next(v["id"] for v in items if v["name"] == clip.name)
        self.assertEqual(self.catalog.path(key), clip)
        self.store.remove(nested["id"])
        self.store.remove(row["id"])
        self.assertFalse(folders.FolderStore(self.settings).list())
        self.assertEqual([v["name"] for v in self.catalog.scan()], ["Default.mp4"])
        with self.assertRaises(ValueError):
            self.catalog.path(key)
        self.assertEqual(clip.read_bytes(), b"sample")

    def test_rejects_unsafe_paths(self):
        for candidate in (Path(self.root.anchor), Path("relative"), self.root / "missing",
                          self.clips / "..", self.file("test.mp4"), Path(r"\\example\share\Videos"),
                          Path(r"\\?\C:\Videos")):
            with self.subTest(path=candidate), self.assertRaises(ValueError):
                self.store.add(candidate)
        with patch.object(folders, "_local_drive", return_value=False):
            with self.assertRaises(ValueError):
                self.store.add(self.clips)
        with self.assertRaises(ValueError):
            self.store.remove(str(self.clips))
        self.assertFalse(self.store.list())

    def test_offline_folders_remain_removable(self):
        row = self.store.add(self.clips)
        self.clips.rmdir()
        again = folders.FolderStore(self.settings)
        self.assertFalse(again.paths())
        self.assertEqual(again.list(), [row])
        again.remove(row["id"])
        self.assertFalse(again.list())

    def test_excludes_cache_and_linked_directories(self):
        cached = self.file("private/deep/cache.mp4")
        self.store.add(self.cache)
        self.store.add(cached.parent)
        self.store.add(self.root)
        self.assertFalse(self.catalog.scan())
        self.file("Local clips/one.mp4")
        with patch.object(Path, "lstat", autospec=True, side_effect=self._mock_link()):
            self.assertFalse(self.catalog.scan())
            with self.assertRaises(ValueError):
                self.store.add(self.clips)

    def _mock_link(self):
        original = Path.lstat
        def lstat(path):
            if path == self.clips:
                from types import SimpleNamespace
                import stat
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return original(path)
        return lstat

    def test_bad_config_and_failed_write(self):
        self.settings.write_text("broken", encoding="utf-8")
        self.assertFalse(folders.FolderStore(self.settings).list())
        self.settings.write_text(json.dumps({"folders": [None, {}, "relative", str(self.clips)]}),
                                 encoding="utf-8")
        again = folders.FolderStore(self.settings)
        self.assertEqual(again.paths(), [self.clips])
        before = self.settings.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("Test failure")):
            with self.assertRaises(OSError):
                again.remove(again.list()[0]["id"])
        self.assertEqual(again.paths(), [self.clips])
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(list(self.cache.iterdir()), [self.settings])

    def test_concurrent_changes(self):
        children = [self.clips / str(i) for i in range(6)]
        for directory in children:
            directory.mkdir()
        with ThreadPoolExecutor(max_workers=4) as pool:
            entries = list(pool.map(self.store.add, children))
            list(pool.map(self.store.remove, [row["id"] for row in entries[:3]]))
        self.assertCountEqual(folders.FolderStore(self.settings).paths(), children[3:])


if __name__ == "__main__":
    unittest.main()
