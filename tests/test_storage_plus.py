"""Storage 2.1: hash cache, duplicate folders, similar photos, exclusions, deep clean and space alerts."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

from smart_sorter import deepclean, similar, space_watch, storage
from smart_sorter.config import load_settings
from smart_sorter.organizer import Organizer, ScanCancelled
from smart_sorter.storecache import StorageCache

MiB = 1024 * 1024
DAY = 86400


def no_policy(root: str) -> tuple[bool, int | None]:
    return False, None


def age(path: Path, days: float) -> None:
    """Make a file or folder look ``days`` old: changed *and* created then (deep clean checks both)."""
    moment = time.time() - days * DAY
    os.utime(path, (moment, moment))
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(path), 0x100, 0x7, None, 3, 0x02000000, None)  # WRITE_ATTRIBUTES, BACKUP
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_last_error(), f"can't open {path}")
    try:
        ticks = ctypes.c_ulonglong(int((moment + 11644473600) * 10_000_000))
        if not kernel32.SetFileTime(handle, ctypes.byref(ticks), None, ctypes.byref(ticks)):
            raise OSError(ctypes.get_last_error(), f"can't set times on {path}")
    finally:
        kernel32.CloseHandle(handle)


class _Disk(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.guard = storage.Guard(protect_appdata=False)
        self.bin = self.base / "_bin"
        self.bin.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, relative: str, data: bytes | int, *, age_days: float = 0) -> Path:
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else os.urandom(data))
        if age_days:
            moment = time.time() - age_days * DAY
            os.utime(path, (moment, moment))
        return path

    def settings(self, **storage_options):
        config = self.base / "config.json"
        config.write_text(json.dumps({"inbox_folders": ["disk/Downloads"], "library_root": "disk/Library",
                                      "log_file": "history.jsonl", "gemini": {"enabled": False},
                                      "storage": storage_options}), encoding="utf-8")
        return load_settings(config)

    def scan(self, root: str = "disk", **options) -> storage.StorageReport:
        options.setdefault("guard", self.guard)
        options.setdefault("min_dup_bytes", 1024)
        options.setdefault("bin_info", None)
        (self.base / root).mkdir(exist_ok=True)
        return storage.scan([storage.drive_for_folder(self.base / root, label="Disk")], **options)

    def recycler(self, path: str) -> None:
        os.replace(path, self.bin / f"{len(os.listdir(self.bin))}-{Path(path).name}")


# --------------------------------------------------------------------------- cache
class CacheTests(_Disk):
    def test_remembers_until_the_file_changes(self) -> None:
        with StorageCache(self.base / "cache.sqlite3") as cache:
            cache.put_digest("C:/a/b.bin", 10, 111, "abc")
            cache.put_picture("C:/a/b.bin", 10, 111, "10x10:00:00")
            self.assertEqual(cache.digest("c:\\A\\b.bin", 10, 111), "abc")
            self.assertEqual(cache.picture("C:/a/b.bin", 10, 111), "10x10:00:00")
            self.assertIsNone(cache.digest("C:/a/b.bin", 10, 222))  # changed since
            cache.put_digest("C:/a/b.bin", 11, 222, "def")
            self.assertIsNone(cache.picture("C:/a/b.bin", 11, 222))  # the old answers were forgotten
        with StorageCache(self.base / "cache.sqlite3") as again:
            self.assertEqual(again.digest("C:/a/b.bin", 11, 222), "def")

    def test_a_damaged_cache_is_set_aside(self) -> None:
        path = self.base / "cache.sqlite3"
        path.write_bytes(b"this is not a database" * 100)
        with StorageCache(path) as cache:
            self.assertTrue(cache.available)
            cache.put_digest("x", 1, 1, "d")
            self.assertEqual(cache.digest("x", 1, 1), "d")
        self.assertTrue(any(name.startswith("cache.sqlite3.broken-") for name in os.listdir(self.base)))

    def test_no_cache_is_fine(self) -> None:
        cache = StorageCache(None)
        self.assertFalse(cache.available)
        cache.put_digest("x", 1, 1, "d")
        self.assertIsNone(cache.digest("x", 1, 1))
        cache.close()

    def test_second_scan_reads_nothing_again(self) -> None:
        blob = os.urandom(300_000)
        for folder in ("a", "b", "c"):
            self.write(f"disk/{folder}/same.bin", blob)
        with StorageCache(self.base / "cache.sqlite3") as cache:
            first = self.scan(cache=cache)
        with StorageCache(self.base / "cache.sqlite3") as cache:
            reads = []
            original = storage.file_digest
            storage.file_digest = lambda *args, **kwargs: reads.append(args[0]) or original(*args, **kwargs)
            try:
                second = self.scan(cache=cache)
            finally:
                storage.file_digest = original
        self.assertEqual(len(first.duplicates), 1)
        self.assertEqual(len(second.duplicates), 1)
        self.assertEqual(second.duplicates[0].reclaimable, first.duplicates[0].reclaimable)
        self.assertEqual(reads, [])
        self.assertGreaterEqual(second.cache_hits, 3)

    def test_a_changed_file_is_read_again_and_compared_correctly(self) -> None:
        blob = os.urandom(200_000)
        self.write("disk/a/same.bin", blob)
        changed = self.write("disk/b/same.bin", blob)
        with StorageCache(self.base / "cache.sqlite3") as cache:
            self.assertEqual(len(self.scan(cache=cache).duplicates), 1)
        changed.write_bytes(os.urandom(200_000))
        with StorageCache(self.base / "cache.sqlite3") as cache:
            self.assertEqual(self.scan(cache=cache).duplicates, [])


# --------------------------------------------------------------------------- folders
class DuplicateFolderTests(_Disk):
    def make_album(self, name: str, photos: dict[str, bytes]) -> Path:
        for relative, data in photos.items():
            self.write(f"disk/{name}/{relative}", data)
        return self.base / "disk" / name

    def album(self) -> dict[str, bytes]:
        return {"a.jpg": os.urandom(3 * MiB), "b.jpg": os.urandom(2 * MiB + 7), "notes.txt": b"tiny text",
                "raw/c.dng": os.urandom(MiB + 3)}

    def test_copied_folder_is_found_once_at_the_top(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        self.make_album("Photos - Copy", photos)
        report = self.scan(folders=True)
        self.assertEqual(len(report.folders), 1)
        group = report.folders[0]
        self.assertEqual(group.keeper.name, "Photos")
        self.assertEqual([copy.name for copy in group.extras], ["Photos - Copy"])
        self.assertEqual(group.keeper.files, 4)
        # the files inside aren't offered a second time as single duplicates
        self.assertEqual(report.duplicates, [])
        self.assertEqual(report.reclaimable, group.reclaimable)

    def test_a_folder_with_one_different_file_is_not_a_copy(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        changed = dict(photos)
        changed["notes.txt"] = b"tiny tex!"  # same size, different bytes
        self.make_album("Photos 2", changed)
        report = self.scan(folders=True)
        self.assertEqual(report.folders, [])
        self.assertEqual(len(report.duplicates), 3)  # the big files are still duplicates one by one

    def test_extra_or_renamed_files_break_the_match(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        self.make_album("Other", {**photos, "extra.bin": b"x"})
        self.assertEqual(self.scan(folders=True).folders, [])

    def test_small_folders_are_ignored(self) -> None:
        small = {"a.txt": b"x" * 1000, "b.txt": b"y" * 1000}
        self.make_album("One", small)
        self.make_album("Two", small)
        self.assertEqual(self.scan(folders=True).folders, [])

    def test_clearing_a_copied_folder_checks_every_file_and_logs_it(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        copy = self.make_album("Photos - Copy", photos)
        settings = self.settings()
        report = self.scan(folders=True)
        group = report.folders[0]
        items = [storage.RecycleItem(extra, "Duplicate folder", f"Copy of {group.keeper.path}", keeper=group.keeper)
                 for extra in group.extras]
        ready, refused = storage.plan_recycle(items, self.guard, policy=no_policy)
        self.assertEqual((len(ready), refused), (1, []))
        verified, stale = storage.verify_recycle(ready)
        self.assertEqual((len(verified), stale), (1, []))
        result = storage.recycle_items(verified, organizer=Organizer(settings), recycler=self.recycler)
        self.assertFalse(copy.exists())
        self.assertTrue((self.base / "disk" / "Photos" / "raw" / "c.dng").exists())
        record = Organizer(settings).records()[-1]
        self.assertEqual((record["event"], record["kind"], record["files"]), ("recycle", "folder", 4))
        after = report.without([item.info.path for item in result.recycled], self.guard)
        self.assertEqual(after.folders, [])
        tree = after.drives[0].tree
        self.assertNotIn("Photos - Copy", [child.name for child in tree.children])
        self.assertEqual(tree.size, report.drives[0].tree.size)  # the same tree object was updated in place

    def test_a_folder_that_changed_after_the_scan_stays(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        copy = self.make_album("Photos - Copy", photos)
        group = self.scan(folders=True).folders[0]
        (copy / "new.txt").write_text("added later", encoding="utf-8")
        item = storage.RecycleItem(group.extras[0], "Duplicate folder", "", keeper=group.keeper)
        verified, stale = storage.verify_recycle([item])
        self.assertEqual(verified, [])
        self.assertIn("changed since the scan", stale[0][1])

    def test_a_copy_whose_bytes_differ_now_stays(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        copy = self.make_album("Photos - Copy", photos)
        group = self.scan(folders=True).folders[0]
        target = copy / "a.jpg"
        stat = target.stat()
        data = bytearray(target.read_bytes())
        data[MiB] ^= 0xFF  # same size, same time, different middle
        target.write_bytes(bytes(data))
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        item = storage.RecycleItem(group.extras[0], "Duplicate folder", "", keeper=group.keeper)
        verified, stale = storage.verify_recycle([item])
        self.assertEqual(verified, [])
        self.assertIn("no longer identical", stale[0][1])

    def test_a_kept_copy_inside_a_folder_being_cleared_protects_it(self) -> None:
        photos = self.album()
        self.make_album("Photos", photos)
        self.make_album("Photos - Copy", photos)
        group = self.scan(folders=True).folders[0]
        folder_item = storage.RecycleItem(group.extras[0], "Duplicate folder", "", keeper=group.keeper)
        inner = storage.FileInfo(str(Path(group.extras[0].path) / "a.jpg"), 1, 1, 0, 0.0, 0, 0)
        file_item = storage.RecycleItem(storage.FileInfo(str(self.base / "x.jpg"), 1, 1, 0, 0.0, 0, 0), "Duplicate",
                                        "", keeper=inner)
        ready, refused = storage.plan_recycle([folder_item, file_item], self.guard, policy=no_policy)
        self.assertIn("a copy being kept is inside it", dict((item.info.path, why) for item, why in refused)
                      [group.extras[0].path])


# --------------------------------------------------------------------------- photos
def _scene(seed: int, size=(900, 700)):
    import random

    from PIL import Image, ImageDraw, ImageFilter

    rnd = random.Random(seed)
    image = Image.new("RGB", size, tuple(rnd.randint(0, 255) for _ in range(3)))
    draw = ImageDraw.Draw(image)
    for _ in range(30):
        x, y, r = rnd.randint(0, size[0]), rnd.randint(0, size[1]), rnd.randint(20, 200)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=tuple(rnd.randint(0, 255) for _ in range(3)))
    return image.filter(ImageFilter.GaussianBlur(2))


class SimilarPhotoTests(_Disk):
    def photos(self) -> tuple[Path, Path, Path]:
        scene = _scene(1)
        big = self.base / "disk" / "Pictures" / "beach.png"
        big.parent.mkdir(parents=True, exist_ok=True)
        scene.save(big)
        small = self.base / "disk" / "Downloads" / "beach small.jpg"
        small.parent.mkdir(parents=True, exist_ok=True)
        scene.resize((450, 350)).save(small, quality=60)
        with small.open("ab") as handle:
            handle.write(os.urandom(20_000))  # big enough to be compared (data after the image is ignored)
        other = self.base / "disk" / "Pictures" / "forest.png"
        _scene(2).save(other)
        return big, small, other

    def test_resized_copy_groups_with_the_original_kept(self) -> None:
        big, small, other = self.photos()
        report = self.scan(photos=True)
        self.assertEqual(len(report.similar), 1)
        group = report.similar[0]
        self.assertEqual(Path(group.keeper.path), big)
        self.assertEqual([Path(copy.path) for copy in group.extras], [small])
        self.assertEqual(group.dimensions(0), "900 × 700")
        self.assertEqual(report.photos_checked, 3)
        self.assertEqual(report.similar_reclaimable, small.stat().st_size)

    def test_fingerprints_are_cached(self) -> None:
        self.photos()
        with StorageCache(self.base / "cache.sqlite3") as cache:
            self.scan(photos=True, cache=cache)
        calls = []
        original = similar.fingerprint
        similar.fingerprint = lambda path: calls.append(path) or original(path)
        try:
            with StorageCache(self.base / "cache.sqlite3") as cache:
                report = self.scan(photos=True, cache=cache)
        finally:
            similar.fingerprint = original
        self.assertEqual(calls, [])
        self.assertEqual(len(report.similar), 1)

    def test_clearing_a_similar_photo_looks_at_both_again(self) -> None:
        big, small, other = self.photos()
        group = self.scan(photos=True).similar[0]
        item = storage.RecycleItem(group.extras[0], "Similar photo", "", keeper=group.keeper, match="similar")
        self.assertEqual(len(storage.verify_recycle([item])[0]), 1)
        stat = small.stat()
        _scene(3, (450, 350)).save(small, quality=60)  # a different picture now, maybe even the same size
        os.utime(small, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        verified, stale = storage.verify_recycle([item])
        self.assertEqual(verified, [])

    def test_keep_and_without(self) -> None:
        big, small, other = self.photos()
        report = self.scan(photos=True)
        chosen = report.similar[0].keep(str(small))
        self.assertEqual(Path(chosen.keeper.path), small)
        self.assertEqual(chosen.prints[0].width, 450)
        report.similar[0] = chosen
        after = report.without([str(big)], self.guard)
        self.assertEqual(after.similar, [])

    def test_exact_copies_are_left_to_the_duplicate_list(self) -> None:
        big, small, other = self.photos()
        twin = self.base / "disk" / "Desktop" / "beach.png"
        twin.parent.mkdir(parents=True, exist_ok=True)
        twin.write_bytes(big.read_bytes())
        report = self.scan(photos=True)
        self.assertEqual(len(report.duplicates), 1)
        self.assertEqual(sum(len(group.copies) for group in report.similar), 2)  # one of the twins + the small one

    def test_flat_pictures_never_match(self) -> None:
        from PIL import Image

        for name in ("white.png", "white2.png"):
            path = self.base / "disk" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (800, 600), (255, 255, 255)).save(path)
            path.write_bytes(path.read_bytes() + os.urandom(60_000))  # big enough to be compared
        self.assertEqual(self.scan(photos=True).similar, [])


# --------------------------------------------------------------------------- exclusions and settings
class ExclusionTests(_Disk):
    def test_excluded_folders_are_sized_but_never_offered(self) -> None:
        blob = os.urandom(50_000)
        self.write("disk/Keep/a.bin", blob)
        self.write("disk/Other/a.bin", blob)
        self.write("disk/Other2/a.bin", blob)
        guard = storage.Guard(protect_appdata=False,
                              excluded=frozenset({os.path.normcase(str(self.base / "disk" / "Keep"))}))
        report = self.scan(guard=guard)
        group = report.duplicates[0]
        self.assertNotIn("Keep", [Path(copy.path).parent.name for copy in group.extras])
        self.assertEqual(report.drives[0].tree.size, 150_000)
        locked = {Path(info.path).parent.name: info.locked() for info in report.biggest}
        self.assertEqual(locked["Keep"], "in a folder you excluded")

    def test_storage_settings_load_with_defaults_and_validation(self) -> None:
        settings = self.settings(low_space_percent=80, exclude=["disk/Keep"], cloud_folder="Archive")
        options = settings.storage
        self.assertEqual(options.low_space_percent, 50)  # capped
        self.assertEqual(options.exclude, ((self.base / "disk" / "Keep").resolve(),))
        self.assertEqual(options.cloud_folder, "Archive")
        self.assertTrue(options.similar_photos and options.duplicate_folders and options.alerts)
        guard = storage.default_guard(settings, config_path=self.base / "config.json")
        self.assertIn(os.path.normcase(str((self.base / "disk" / "Keep").resolve())), guard.excluded)
        with self.assertRaises(ValueError):
            self.settings(cloud_folder="a:b")
        with self.assertRaises(ValueError):
            self.settings(min_duplicate_kb="lots")

    def test_minimum_duplicate_size_comes_from_settings(self) -> None:
        tiny = os.urandom(5000)
        self.write("disk/a/x.bin", tiny)
        self.write("disk/b/x.bin", tiny)
        settings = self.settings(min_duplicate_kb=4, similar_photos=False, duplicate_folders=False)
        report = storage.scan([storage.drive_for_folder(self.base / "disk")], guard=self.guard, settings=settings,
                              bin_info=None)
        self.assertEqual(len(report.duplicates), 1)


# --------------------------------------------------------------------------- deep clean
class DeepCleanTests(_Disk):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.base / "home"
        self.local = self.home / "AppData" / "Local"
        self.roaming = self.home / "AppData" / "Roaming"
        self.downloads = self.home / "Downloads"
        for folder in (self.local / "Temp", self.roaming, self.downloads):
            folder.mkdir(parents=True)
        self.env = {"USERPROFILE": str(self.home), "LOCALAPPDATA": str(self.local), "APPDATA": str(self.roaming),
                    "TEMP": str(self.local / "Temp"), "TMP": str(self.local / "Temp")}
        config = self.home / "config.json"
        config.write_text(json.dumps({"inbox_folders": [str(self.downloads)], "library_root": str(self.home / "Sorted"),
                                      "log_file": str(self.home / "history.jsonl"),
                                      "gemini": {"enabled": False}}), encoding="utf-8")
        self.settings_obj = load_settings(config)
        (self.home / "Sorted").mkdir()
        self.precious = deepclean.Precious(
            around=tuple(os.path.normcase(str(path)) for path in (self.home, self.downloads, self.home / "Sorted")),
            inside=tuple(os.path.normcase(str(path)) for path in (self.downloads, self.home / "Sorted")))

    def put(self, path: Path, size: int = 1000, age_days: float = 10) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(size))
        age(path, age_days)
        folder = path.parent
        while age_days and folder != self.home and self.home in folder.parents:
            age(folder, min(age_days, 5))  # folders look as old as what's in them
            folder = folder.parent
        return path

    def kinds(self) -> list[deepclean.JunkKind]:
        return deepclean.junk_kinds(self.settings_obj, env=self.env, downloads=str(self.downloads), drives=["X:\\"])

    def analyze(self, **options) -> deepclean.JunkReport:
        options.setdefault("running", set())
        options.setdefault("bin_info", lambda root: (5000, 2))
        return deepclean.analyze(self.kinds(), precious=self.precious, **options)

    def test_finds_each_kind_of_junk(self) -> None:
        temp = self.local / "Temp"
        self.put(temp / "old.log", 4000)
        self.put(temp / "setup123" / "a.cab", 6000)
        self.put(temp / "new.log", 999, age_days=0)
        chrome = self.local / "Google" / "Chrome" / "User Data"
        self.put(chrome / "Default" / "Cache" / "Cache_Data" / "data_1", 7000, age_days=0)
        self.put(chrome / "Default" / "History", 3000)  # not a cache: never touched
        self.put(self.local / "CrashDumps" / "app.dmp", 5000, age_days=3)
        self.put(self.downloads / "movie.mp4.crdownload", 8000, age_days=5)
        self.put(self.downloads / "tool-setup.exe", 9000, age_days=60)
        self.put(self.downloads / "fresh-setup.exe", 9000, age_days=2)
        (self.home / "Sorted" / "Empty" / "Inner").mkdir(parents=True)
        age(self.home / "Sorted" / "Empty" / "Inner", 2)
        age(self.home / "Sorted" / "Empty", 2)
        report = self.analyze()
        found = {finding.kind.key: finding for finding in report.findings}
        self.assertEqual((found["temp"].bytes, found["temp"].files), (10000, 2))
        self.assertEqual(found["cache-chrome"].bytes, 7000)
        self.assertEqual(found["crash-reports"].bytes, 5000)
        self.assertEqual([Path(info.path).name for info in found["partial-downloads"].items], ["movie.mp4.crdownload"])
        self.assertEqual([Path(info.path).name for info in found["old-installers"].items], ["tool-setup.exe"])
        self.assertEqual(len(found["empty-folders"].folders), 2)
        self.assertEqual(found["recycle-bin"].bytes, 5000)
        self.assertFalse(found["recycle-bin"].kind.default)  # emptying is never pre-ticked
        self.assertEqual(report.total, 10000 + 7000 + 5000 + 8000 + 9000 + 5000)

    def test_an_app_that_is_open_blocks_its_cache(self) -> None:
        self.put(self.local / "Microsoft" / "Edge" / "User Data" / "Default" / "Cache" / "Cache_Data" / "f", 5000)
        report = self.analyze(running={"msedge.exe"})
        edge = report.by_key("cache-edge")
        self.assertEqual(edge.blocked, "Close Edge first")
        self.assertEqual(edge.bytes, 5000)
        self.assertFalse(edge.cleanable)
        self.assertEqual(report.total, 5000)  # only the Recycle Bin (never pre-ticked) is left to count

    def test_a_temp_folder_with_anything_recent_is_left_whole(self) -> None:
        temp = self.local / "Temp"
        self.put(temp / "busy-app" / "old.dat", 5000)
        self.put(temp / "busy-app" / "now.dat", 10, age_days=0)
        self.put(temp / "done-app" / "old.dat", 3000)
        finding = self.analyze().by_key("temp")
        self.assertEqual(finding.bytes, 3000)

    def test_clean_deletes_only_what_is_old_and_writes_history(self) -> None:
        temp = self.local / "Temp"
        old = self.put(temp / "old.log", 4000)
        unit = self.put(temp / "setup" / "a.cab", 6000)
        fresh = self.put(temp / "new.log", 999, age_days=0)
        cache = self.put(self.roaming / "Code" / "Cache" / "Cache_Data" / "x", 2000, age_days=0)
        report = self.analyze()
        chosen = [report.by_key("temp"), report.by_key("cache-vscode")]
        result = deepclean.run_clean(chosen, organizer=Organizer(self.settings_obj), precious=self.precious,
                                     running=set(), in_use=lambda path: False)
        self.assertFalse(old.exists() or unit.exists() or cache.exists())
        self.assertFalse((temp / "setup").exists())  # the emptied folder went too
        self.assertTrue(fresh.exists())
        self.assertTrue(temp.exists() and (self.roaming / "Code" / "Cache" / "Cache_Data").exists())  # roots stay
        self.assertEqual((result.bytes, result.files), (12000, 3))
        records = [record for record in Organizer(self.settings_obj).records() if record.get("event") == "clean"]
        self.assertEqual(sorted(record["key"] for record in records), ["cache-vscode", "temp"])
        batches = Organizer(self.settings_obj).history(kinds=("clean",))
        self.assertEqual((batches[0]["count"], batches[0]["bytes"]), (3, 12000))
        self.assertEqual(Organizer(self.settings_obj).newest_batch()["kind"], "clean")

    def test_a_unit_with_a_file_in_use_is_skipped_whole(self) -> None:
        temp = self.local / "Temp"
        first = self.put(temp / "app" / "a.dll", 100)
        second = self.put(temp / "app" / "b.dat", 100)
        report = self.analyze()
        result = deepclean.run_clean([report.by_key("temp")], organizer=Organizer(self.settings_obj),
                                     precious=self.precious, running=set(),
                                     in_use=lambda path: path.endswith("a.dll"))
        self.assertTrue(first.exists() and second.exists())
        self.assertEqual(result.outcomes[0].in_use, 2)

    def test_an_app_opened_after_the_check_stops_its_cache_clean(self) -> None:
        cache = self.put(self.roaming / "discord" / "Cache" / "Cache_Data" / "x", 2000)
        finding = self.analyze().by_key("cache-discord")
        result = deepclean.run_clean([finding], organizer=Organizer(self.settings_obj), precious=self.precious,
                                     running={"discord.exe"}, in_use=lambda path: False)
        self.assertTrue(cache.exists())
        self.assertEqual(result.outcomes[0].note, "Discord is open")

    def test_folders_that_hold_your_files_are_never_cleared(self) -> None:
        documents = self.home / "Documents"
        self.put(documents / "thesis.docx", 500)
        for root in (str(self.home), str(documents), str(self.downloads / "sub")):
            kind = deepclean.JunkKind("bad", "Bad", "", deepclean.DELETE, (root,), min_age_hours=0)
            precious = deepclean.Precious(around=(*self.precious.around, os.path.normcase(str(documents))),
                                          inside=(*self.precious.inside, os.path.normcase(str(documents))))
            finding = deepclean.analyze([kind], precious=precious, running=set()).findings[0]
            self.assertTrue(finding.blocked.startswith("Left alone"), root)
            deepclean.run_clean([deepclean.JunkFinding(kind)], organizer=Organizer(self.settings_obj),
                                precious=precious, running=set(), in_use=lambda path: False)
        self.assertTrue((documents / "thesis.docx").exists())
        self.assertIsNotNone(deepclean.root_problem("C:\\Users", deepclean.DELETE, deepclean.Precious()))

    def test_links_are_never_followed(self) -> None:
        if os.name != "nt":
            self.skipTest("junctions are a Windows feature")
        import _winapi

        precious_file = self.put(self.base / "elsewhere" / "keep.txt", 100)
        _winapi.CreateJunction(str(self.base / "elsewhere"), str(self.local / "Temp" / "link"))
        report = self.analyze()
        deepclean.run_clean([report.by_key("temp")], organizer=Organizer(self.settings_obj), precious=self.precious,
                            running=set(), in_use=lambda path: False)
        self.assertTrue(precious_file.exists())

    def test_read_only_and_system_files_stay(self) -> None:
        temp = self.local / "Temp"
        locked = self.put(temp / "ro.txt", 100)
        os.chmod(locked, 0o444)
        try:
            finding = self.analyze().by_key("temp")
            self.assertEqual(finding.files, 0)
        finally:
            os.chmod(locked, 0o666)

    def test_empty_folders_bin_and_downloads(self) -> None:
        empty = self.home / "Sorted" / "Gone"
        empty.mkdir()
        age(empty, 2)
        keep = self.home / "Sorted" / "Full"
        self.put(keep / "file.txt", 10)
        partial = self.put(self.downloads / "x.part", 3000, age_days=5)
        emptied = []
        report = self.analyze()
        guard = storage.Guard(protect_appdata=False)
        result = deepclean.run_clean(
            [report.by_key("empty-folders"), report.by_key("recycle-bin"), report.by_key("partial-downloads")],
            organizer=Organizer(self.settings_obj), precious=self.precious, guard=guard, recycler=self.recycler,
            policy=no_policy, running=set(), in_use=lambda path: False,
            empty_bin=lambda root, hwnd: emptied.append(root))
        self.assertFalse(empty.exists())
        self.assertTrue(keep.exists())
        self.assertFalse(partial.exists())
        self.assertFalse(report.by_key("empty-folders").kind.default)  # frees nothing, so never pre-ticked
        removed = next(record for record in Organizer(self.settings_obj).records()
                       if record.get("key") == "empty-folders")
        self.assertEqual(removed["folders"], [str(empty)])  # the history says exactly which folders went
        self.assertEqual(len(os.listdir(self.bin)), 1)  # the partial download is in the "Recycle Bin"
        self.assertEqual(emptied, ["X:\\"])
        self.assertEqual(len(result.recycle.recycled), 1)
        events = [record["event"] for record in Organizer(self.settings_obj).records()]
        self.assertEqual(sorted(events), ["clean", "clean", "recycle"])

    def test_cancel_stops_cleanly(self) -> None:
        self.put(self.local / "Temp" / "old.log", 4000)
        with self.assertRaises(ScanCancelled):
            self.analyze(should_cancel=lambda: True)
        report = self.analyze()
        result = deepclean.run_clean([report.by_key("temp")], organizer=Organizer(self.settings_obj),
                                     precious=self.precious, running=set(), should_cancel=lambda: True)
        self.assertTrue(result.cancelled)
        self.assertTrue((self.local / "Temp" / "old.log").exists())

    def test_weekly_auto_clean_only_touches_safe_kinds(self) -> None:
        keys = {kind.key for kind in deepclean.auto_kinds(self.kinds())}
        self.assertEqual(keys, {"temp"} | ({"crash-reports"} if any(k.key == "crash-reports" for k in self.kinds())
                                           else set()))

    def test_real_precious_folders_include_home_and_library(self) -> None:
        precious = deepclean.precious_folders(self.settings_obj, env=self.env)
        self.assertIn(os.path.normcase(str(self.home)), precious.around)
        self.assertNotIn(os.path.normcase(str(self.home)), precious.inside)
        self.assertIn(os.path.normcase(str(self.home / "Sorted")), precious.inside)
        temp_problem = deepclean.root_problem(str(self.local / "Temp"), deepclean.DELETE, precious)
        self.assertIsNone(temp_problem)


# --------------------------------------------------------------------------- free space
class SpaceWatchTests(unittest.TestCase):
    def test_levels_scale_with_the_drive(self) -> None:
        GiB = 1024 ** 3
        self.assertEqual(space_watch.space_level(60 * GiB, 240 * GiB), "ok")
        self.assertEqual(space_watch.space_level(20 * GiB, 240 * GiB), "low")
        self.assertEqual(space_watch.space_level(5 * GiB, 240 * GiB), "critical")
        self.assertEqual(space_watch.space_level(150 * GiB, 2000 * GiB), "ok")  # 7.5 % of a big disk is plenty
        self.assertEqual(space_watch.space_level(3 * GiB, 32 * GiB), "low")
        self.assertEqual(space_watch.space_level(1 * GiB, 32 * GiB), "critical")
        self.assertEqual(space_watch.space_level(0, 0), "ok")

    def test_trend_and_forecast(self) -> None:
        state = space_watch.SpaceState()
        today = date(2026, 11, 7)
        GiB = 1024 ** 3
        for days_ago in range(10, -1, -1):
            state.record("C:", (50 - (10 - days_ago)) * GiB, 240 * GiB, today=today - timedelta(days=days_ago))
        state.record("C:", 40 * GiB, 240 * GiB, today=today)  # a second sample the same day replaces the first
        self.assertEqual(len(state.samples["C:"]), 11)
        forecast = state.forecast("C:", today=today)
        self.assertAlmostEqual(forecast.per_day / GiB, -1.0, places=3)
        self.assertAlmostEqual(forecast.days_left, 40.0, places=1)
        self.assertIn("full in about 40 days", forecast.describe())
        flat = space_watch.SpaceState()
        for days_ago in range(5):
            flat.record("D:", 100 * GiB, 200 * GiB, today=today - timedelta(days=days_ago))
        self.assertEqual(flat.forecast("D:", today=today).describe(), "Free space has held steady")
        self.assertIsNone(space_watch.SpaceState().forecast("C:"))

    def test_alerts_repeat_rarely_and_escalate(self) -> None:
        state = space_watch.SpaceState()
        now = 1_000_000.0
        self.assertTrue(state.should_alert("C:", "low", now=now))
        self.assertFalse(state.should_alert("C:", "low", now=now + 3600))
        self.assertTrue(state.should_alert("C:", "critical", now=now + 3600))  # got worse
        self.assertFalse(state.should_alert("C:", "critical", now=now + 2 * 3600))
        self.assertTrue(state.should_alert("C:", "critical", now=now + 8 * 3600))
        self.assertFalse(state.should_alert("C:", "ok", now=now + 9 * 3600))
        self.assertTrue(state.should_alert("C:", "low", now=now + 9 * 3600))  # cleared, then low again

    def test_state_round_trip_and_bad_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = space_watch.state_path(Path(temp) / "config.json")
            state = space_watch.SpaceState(last_junk_check=5.0, last_junk_bytes=7)
            state.record("C:", 10, 20)
            space_watch.save_state(path, state)
            loaded = space_watch.load_state(path)
            self.assertEqual((loaded.last_junk_check, loaded.last_junk_bytes), (5.0, 7))
            self.assertEqual(loaded.samples["C:"][0][1:], [10, 20])
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(space_watch.load_state(path).samples, {})

    def test_suggestions_put_warnings_first_then_biggest(self) -> None:
        GiB = 1024 ** 3
        drive = storage.Drive("C:\\", "Local Disk", "NTFS", 240 * GiB, 236 * GiB, 4 * GiB)
        junk = deepclean.JunkReport([
            deepclean.JunkFinding(deepclean.JunkKind("temp", "Temporary files", "", deepclean.DELETE, ("x",)),
                                  bytes=2 * GiB, files=10),
            deepclean.JunkFinding(deepclean.JunkKind("recycle-bin", "Recycle Bin", "", deepclean.EMPTY_BIN, ("C:\\",)),
                                  bytes=3 * GiB, files=4)])
        tips = space_watch.suggestions(drives=[drive], junk=junk, storage_sense=False)
        self.assertEqual(tips[0].level, "warn")
        self.assertIn("almost full", tips[0].title)
        keys = [tip.key for tip in tips]
        self.assertLess(keys.index("bin"), keys.index("junk"))
        self.assertIn("storage-sense", keys)
        self.assertIn("scan", keys)

    def test_cloud_candidates_skip_recent_and_locked_files(self) -> None:
        now = time.time()
        old = storage.FileInfo("C:\\v\\old.mp4", 500 * MiB, 500 * MiB, int((now - 400 * DAY) * 1e9), 0.0, 0, 0)
        recent = storage.FileInfo("C:\\v\\new.mp4", 900 * MiB, 900 * MiB, int(now * 1e9), 0.0, 0, 0)
        synced = storage.FileInfo("C:\\o\\x.mp4", 900 * MiB, 900 * MiB, int((now - 400 * DAY) * 1e9), 0.0, 0,
                                  storage.F_SYNCED)
        small = storage.FileInfo("C:\\v\\s.mp4", 1 * MiB, 1 * MiB, int((now - 400 * DAY) * 1e9), 0.0, 0, 0)
        found = space_watch.cloud_candidates([old, recent, synced, small], min_bytes=50 * MiB, untouched_days=180)
        self.assertEqual(found, [old])


if __name__ == "__main__":
    unittest.main()
