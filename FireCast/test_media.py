"""Run with python -B -m unittest test_media from the FireCast directory."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest

if __package__:
    from .media import Catalog
else:
    from media import Catalog


class MediaTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.catalog = Catalog(self.root, self.root / "cache")

    def file(self, relative, seconds=100):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        os.utime(path, (seconds, seconds))
        return path

    def test_catalog_scope_titles_order_and_mutation(self):
        self.file("exports/Shows/01--First_clip.mp4")
        self.file("Forge/Workspace/Exports/1234567890abcdef/preview.mp4", 200)
        self.file("projects/sample/assemblies/parts/001.mp4")
        render = f"projects/blue-sky/assemblies/renders/{'a'*32}/"
        self.file(render + "s01.mp4")
        self.file(render + "edit-034.mp4")
        newest = self.file(render + "assembled.MP4", 300)
        self.file("projects/sample/scenes/footage.mp4")
        self.file("exports/Shows/chapter.txt")
        rows = self.catalog.scan()
        self.assertEqual([r["title"] for r in rows], ["blue sky", "preview", "01 First clip"])
        self.assertEqual(rows[1]["folder"], "Slopularity Forge")
        self.assertEqual(set(rows[0]), {"id", "title", "name", "folder", "size", "mtime"})
        self.assertNotIn(str(self.root), repr(rows))
        key = rows[0]["id"]
        self.assertEqual(self.catalog.path(key), newest)
        newest.write_bytes(b"updated fixture")
        with self.assertRaises(ValueError):
            self.catalog.path(key)
        self.assertNotEqual(self.catalog.scan()[0]["id"], key)

    def test_add_and_invalid_ids(self):
        external = self.file("Personal/Film.mkv")
        row = self.catalog.add(external)
        self.assertEqual(self.catalog.scan(), [row])
        self.assertEqual(self.catalog.path(row["id"]), external)
        self.assertIsNone(self.catalog.prepared(row["id"]))
        with self.assertRaises(ValueError):
            self.catalog.add(self.file("Personal/wrong.txt"))
        for name in ("path", "probe", "thumb", "prepared", "prepare"):
            with self.assertRaises(ValueError):
                getattr(self.catalog, name)("../Personal/Film")
        external.unlink()
        self.assertFalse(self.catalog.scan())

    def wait_for_copy(self, key, profile="hd"):
        end = time.monotonic() + 30
        while time.monotonic() < end:
            result = self.catalog.prepare(key, profile)
            self.assertIn(result["percent"], range(101))
            if result["state"] != "working":
                return result
            time.sleep(0.05)
        self.fail("Timed out waiting for conversion")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Needs FFmpeg")
    def test_real_video_conversion_concurrency_and_cache(self):
        clip = self.root / "Sample movie.mkv"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "color=c=blue:size=2048x1152:rate=12:duration=0.5", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=0.5", "-c:v", "libx264", "-preset", "ultrafast",
            "-threads", "2", "-c:a", "pcm_s16le", str(clip),
        ], check=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        original = clip.stat()
        key = self.catalog.add(clip)["id"]
        meta = self.catalog.probe(key)
        self.assertTrue(meta["recommended"])
        self.assertAlmostEqual(meta["duration"], 0.5, places=1)
        with ThreadPoolExecutor(4) as pool:
            thumbs = list(pool.map(self.catalog.thumb, [key] * 4))
            statuses = list(pool.map(self.catalog.prepare, [key] * 4))
        self.assertEqual(len(set(thumbs)), 1)
        self.assertTrue(thumbs[0].read_bytes().startswith(b"\xff\xd8"))
        self.assertTrue(all(r["state"] in ("working", "ready") for r in statuses))
        self.assertEqual(self.wait_for_copy(key)["state"], "ready")
        output = self.catalog.prepared(key)
        self.assertEqual(output.parent, self.catalog.cache)
        self.assertEqual(set(output.parent.iterdir()), {output, thumbs[0]})
        data = output.read_bytes()
        self.assertLess(data.index(b"moov"), data.index(b"mdat"))
        tv = self.catalog.probe(self.catalog.add(output)["id"])
        self.assertEqual((tv["width"], tv["height"]), (1920, 1080))
        self.assertEqual((tv["video"], tv["audio"]), ("h264", "aac"))
        self.assertFalse(tv["recommended"])
        self.assertEqual(tv["auto"], "original")
        self.assertEqual(clip.stat().st_mtime_ns, original.st_mtime_ns)
        again = Catalog(self.root, self.catalog.cache)
        self.assertEqual(again.add(clip)["id"], key)
        self.assertEqual(again.prepare(key)["state"], "ready")
        self.assertEqual(again.thumb(key), thumbs[0])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Needs FFmpeg")
    def test_4k_playback_queue_and_cache(self):
        clip = self.root / "Sample 4K.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "color=c=red:size=3840x2160:rate=24:duration=0.25", "-f", "lavfi", "-i",
            "sine=frequency=220:duration=0.25", "-c:v", "libx264", "-preset", "ultrafast",
            "-threads", "2", "-c:a", "aac", str(clip),
        ], check=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        key = self.catalog.add(clip)["id"]
        source = self.catalog.probe(key)
        self.assertIsInstance(source["bitrate"], int)
        self.assertGreater(source["bitrate"], 0)
        self.assertEqual(source["auto"], "4k")
        with self.assertRaises(ValueError):
            self.catalog.prepare(key, "../other")
        self.catalog.prepare(key, "4k")
        self.catalog.prepare(key)
        self.assertEqual(self.wait_for_copy(key, "4k")["state"], "ready")
        self.assertEqual(self.wait_for_copy(key)["state"], "ready")
        uhd = self.catalog.prepared(key, "4k")
        hd = self.catalog.prepared(key)
        self.assertEqual(uhd.name, key + "-4k.mp4")
        self.assertEqual(hd.name, key + ".mp4")
        self.assertEqual(self.catalog.prepared(key, "hd"), hd)
        self.assertEqual(set(self.catalog.cache.iterdir()), {hd, uhd})
        tv = self.catalog.probe(self.catalog.add(uhd)["id"])
        self.assertEqual((tv["width"], tv["height"], tv["fps"]), (3840, 2160, 24))
        self.assertEqual((tv["video"], tv["audio"]), ("h264", "aac"))
        data = uhd.read_bytes()
        self.assertLess(data.index(b"moov"), data.index(b"mdat"))
        streams = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=profile,level,pix_fmt,channels",
            "-of", "json", str(uhd),
        ], timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))["streams"]
        self.assertEqual(streams[0]["profile"], "High")
        self.assertEqual(streams[0]["level"], 51)
        self.assertEqual(streams[0]["pix_fmt"], "yuv420p")
        self.assertEqual(streams[1]["channels"], 2)
        again = Catalog(self.root, self.catalog.cache)
        self.assertEqual(again.add(clip)["id"], key)
        self.assertEqual(again.prepare(key, "4k")["state"], "ready")
        self.assertEqual(again.prepare(key)["state"], "ready")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Needs FFmpeg")
    def test_4k_profile_caps_fps_without_upscaling(self):
        clip = self.root / "Small fast clip.mkv"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "color=c=green:size=640x360:rate=60:duration=1", "-c:v", "libx264",
            "-preset", "ultrafast", "-threads", "2", str(clip),
        ], check=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        key = self.catalog.add(clip)["id"]
        self.assertEqual(self.catalog.probe(key)["auto"], "hd")
        self.assertEqual(self.wait_for_copy(key, "4k")["state"], "ready")
        tv = self.catalog.probe(self.catalog.add(self.catalog.prepared(key, "4k"))["id"])
        self.assertEqual((tv["width"], tv["height"], tv["fps"]), (640, 360, 30))
        self.assertEqual(tv["audio"], "")
        self.assertIsNone(self.catalog.prepared(key))

    def test_broken_clip(self):
        bad = self.catalog.add(self.file("exports/incomplete.mp4"))
        result = self.wait_for_copy(bad["id"])
        self.assertEqual(result["state"], "error")
        self.assertNotIn(str(self.root), result["message"])
        self.assertIsNone(self.catalog.prepared(bad["id"]))


if __name__ == "__main__":
    unittest.main()
