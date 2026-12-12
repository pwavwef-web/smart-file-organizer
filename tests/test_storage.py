"""Storage manager engine: the walk, the guard, duplicates, old files and clean-up safety."""
from __future__ import annotations

import ctypes
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from smart_sorter import storage, winshell
from smart_sorter.config import load_settings
from smart_sorter.organizer import Organizer, ScanCancelled

MiB = 1024 * 1024
HOUR = 3600


def no_policy(root: str) -> tuple[bool, int | None]:
    return False, None


class _Tree(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.guard = storage.Guard(protect_appdata=False)  # %TEMP% lives under AppData

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, relative: str, data: bytes | int) -> Path:
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else os.urandom(data))
        return path

    def scan(self, **options) -> storage.StorageReport:
        options.setdefault("guard", self.guard)
        options.setdefault("min_dup_bytes", 1024)
        options.setdefault("bin_info", None)
        return storage.scan([storage.drive_for_folder(self.base, label="Temp")], **options)


class WalkTests(_Tree):
    def test_totals_tree_and_biggest_order(self) -> None:
        self.write("a/one.bin", 3000)
        self.write("a/b/two.bin", 2000)
        self.write("c/three.bin", 6000)
        self.write("top.bin", 100)
        report = self.scan(top_n=3)
        tree = report.drives[0].tree
        self.assertEqual((tree.size, tree.files), (11100, 4))
        self.assertEqual([child.name for child in tree.children], ["c", "a"])  # biggest first
        self.assertEqual(tree.children[1].children[0].name, "b")
        self.assertEqual([info.name for info in report.biggest], ["three.bin", "one.bin", "two.bin"])

    def test_small_deep_folders_are_pruned_but_counted(self) -> None:
        self.write("a/b/c/d/tiny.bin", 10)
        report = self.scan()
        tree = report.drives[0].tree
        a = tree.children[0]
        b = a.children[0]
        self.assertEqual(b.children, [])  # depth 3 and far below the keep threshold
        self.assertEqual((tree.size, b.size, b.files), (10, 10, 1))

    def test_unreadable_folder_is_counted_not_fatal(self) -> None:
        self.write("ok/file.bin", 50)
        self.write("locked/secret.bin", 50)
        real = os.scandir
        blocked = os.path.normcase(str(self.base / "locked"))

        def scandir(path):
            if os.path.normcase(str(path)).endswith(blocked):
                raise PermissionError(5, "Access is denied")
            return real(path)

        with patch("smart_sorter.storage.os.scandir", scandir):
            report = self.scan()
        drive = report.drives[0]
        self.assertEqual(drive.unreadable, 1)
        self.assertTrue(drive.unreadable_examples[0].endswith("locked"))
        self.assertEqual(drive.tree.size, 50)

    @unittest.skipUnless(os.name == "nt", "junctions are a Windows feature")
    def test_junctions_are_not_followed(self) -> None:
        import _winapi

        self.write("real/big.bin", 4000)
        _winapi.CreateJunction(str(self.base / "real"), str(self.base / "loop"))
        report = self.scan()
        self.assertEqual(report.drives[0].tree.size, 4000)
        self.assertEqual(report.drives[0].links_skipped, 1)
        self.assertEqual(len(report.biggest), 1)

    def test_cancel_during_walk_raises(self) -> None:
        for index in range(600):
            self.write(f"many/{index}.bin", 1)
        with self.assertRaises(ScanCancelled):
            self.scan(should_cancel=lambda: True)

    def test_progress_is_throttled(self) -> None:
        for index in range(2000):
            self.write(f"many/{index}.bin", 1)
        ticks = iter(range(10 ** 6))
        seen: list[storage.ScanProgress] = []
        # a clock that advances 0.01 s per call: far fewer messages than entries
        self.scan(on_progress=seen.append, clock=lambda: next(ticks) * 0.01)
        walk = [item for item in seen if item.phase == "walk"]
        self.assertLess(len(walk), 20)
        self.assertTrue(all(0 <= item.fraction <= 1 for item in seen))


class FlagTests(unittest.TestCase):
    def test_entry_flags(self) -> None:
        self.assertEqual(storage.entry_flags(0x20), 0)
        self.assertEqual(storage.entry_flags(0x10 | 0x400, 0xA0000003), storage.F_LINK)          # junction
        self.assertEqual(storage.entry_flags(0x400, 0xA000000C), storage.F_LINK)                 # symlink
        self.assertEqual(storage.entry_flags(0x400, 0x9000701A), storage.F_SYNCED)               # OneDrive
        self.assertEqual(storage.entry_flags(0x400 | 0x400000, 0x9000001A),
                         storage.F_SYNCED | storage.F_PLACEHOLDER)                              # online-only
        self.assertEqual(storage.entry_flags(0x1000), storage.F_PLACEHOLDER)                     # offline
        self.assertEqual(storage.entry_flags(0x10 | 0x40000), storage.F_RECALL)
        self.assertEqual(storage.entry_flags(0x2), storage.F_HIDDEN)
        self.assertEqual(storage.entry_flags(0x4), storage.F_HIDDEN)

    def test_guard_rules(self) -> None:
        guard = storage.Guard(skip_walk=frozenset({os.path.normcase(r"C:\Windows")}),
                              protected=frozenset({os.path.normcase(r"C:\Program Files")}),
                              synced=frozenset({os.path.normcase(r"C:\Users\me\OneDrive")}))
        self.assertIsNone(guard.path_flags(r"C:\Windows\System32\x.dll"))
        self.assertIsNone(guard.path_flags(r"C:\$Recycle.Bin\x"))
        self.assertIsNone(guard.path_flags(r"C:\System Volume Information\x"))
        self.assertTrue(guard.path_flags(r"C:\Program Files\App\a.exe") & storage.F_PROTECTED)
        self.assertTrue(guard.path_flags(r"C:\ProgramData\x") & storage.F_PROTECTED)
        self.assertTrue(guard.path_flags(r"C:\Users\me\AppData\Local\x") & storage.F_PROTECTED)
        self.assertTrue(guard.path_flags(r"C:\Users\me\.cache\vm.qcow2") & storage.F_PROTECTED)
        self.assertTrue(guard.path_flags(r"C:\Users\me\code\proj\node_modules\x.js") & storage.F_INTERNAL)
        self.assertTrue(guard.path_flags(r"C:\Users\me\OneDrive\Docs\a.pdf") & storage.F_SYNCED)
        self.assertEqual(guard.path_flags(r"C:\Users\me\Downloads\movie.mp4"), 0)
        self.assertEqual(guard.child_flags(os.path.normcase(r"C:\Users\me\AppData"), "appdata",
                                           os.path.normcase(r"C:\Users\me"), False), storage.F_PROTECTED)
        self.assertIsNone(guard.child_flags(os.path.normcase(r"C:\$WinREAgent"), "$winreagent",
                                            os.path.normcase("C:\\"), True))

    def test_default_guard_uses_the_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text(json.dumps({"inbox_folders": ["in"], "library_root": "lib", "log_file": "h.jsonl",
                                          "gemini": {"enabled": False}}), encoding="utf-8")
            settings = load_settings(config)
            guard = storage.default_guard(settings, config_path=config, environ={
                "SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files", "ProgramData": r"C:\ProgramData",
                "OneDrive": r"C:\Users\me\OneDrive", "LOCALAPPDATA": r"C:\Users\me\AppData\Local"})
        self.assertIn(os.path.normcase(r"C:\Windows"), guard.skip_walk)
        self.assertIn(os.path.normcase(r"C:\Program Files"), guard.protected)
        self.assertIn(os.path.normcase(r"C:\Users\me\AppData\Local\Smart File Organizer"), guard.protected)
        self.assertIn(os.path.normcase(r"C:\Users\me\OneDrive"), guard.synced)
        self.assertIn(os.path.normcase(str(config)), guard.protected_files)
        self.assertIn(os.path.normcase(str(settings.log_file)), guard.protected_files)
        self.assertEqual(guard.preferred[0], os.path.normcase(str(settings.library_root)))


class ProjectAndLockTests(_Tree):
    def test_work_trees_and_tool_folders_are_locked(self) -> None:
        blob = os.urandom(4096)
        self.write("Videos/clip.mp4", blob)
        self.write("code/app/.git/HEAD", b"ref")
        self.write("code/app/assets/clip.mp4", blob)
        self.write("code/web/node_modules/pkg/clip.mp4", blob)
        report = self.scan()
        self.assertEqual(report.duplicates, [])  # only one ordinary copy, so nothing to clear
        locked = {info.path: info.locked() for info in report.biggest}
        self.assertEqual(locked[str(self.base / "Videos" / "clip.mp4")], None)
        self.assertEqual(locked[str(self.base / "code" / "app" / "assets" / "clip.mp4")], "part of a project or app")
        self.assertEqual(locked[str(self.base / "code" / "web" / "node_modules" / "pkg" / "clip.mp4")],
                         "part of a project or app")

    @unittest.skipUnless(os.name == "nt", "file attributes are Windows-only")
    def test_hidden_files_are_never_candidates(self) -> None:
        blob = os.urandom(4096)
        self.write("a/copy.bin", blob)
        hidden = self.write("b/copy.bin", blob)
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 0x2)
        report = self.scan()
        self.assertEqual(report.duplicates, [])
        self.assertEqual({info.path: info.locked() for info in report.biggest}[str(hidden)], "hidden or system file")


class DuplicateTests(_Tree):
    def test_identical_files_group_with_one_keeper(self) -> None:
        blob = os.urandom(200_000)
        self.write("Music/song.mp3", blob)
        self.write("Downloads/song (1).mp3", blob)
        self.write("Desktop/song - Copy.mp3", blob)
        report = self.scan()
        self.assertEqual(len(report.duplicates), 1)
        group = report.duplicates[0]
        self.assertEqual(group.keeper.name, "song.mp3")
        self.assertEqual(sorted(copy.name for copy in group.extras), ["song (1).mp3", "song - Copy.mp3"])
        self.assertEqual(group.reclaimable, 400_000)
        self.assertEqual(report.reclaimable, 400_000)

    def test_same_size_but_different_middle_is_not_a_duplicate(self) -> None:
        head, tail = os.urandom(100_000), os.urandom(100_000)
        self.write("a.bin", head + b"A" * 100_000 + tail)
        self.write("b.bin", head + b"B" * 100_000 + tail)
        self.assertEqual(self.scan().duplicates, [])

    def test_hard_links_are_not_duplicates(self) -> None:
        original = self.write("a/one.bin", 50_000)
        os.link(original, self.base / "a" / "two.bin")
        self.assertEqual(self.scan().duplicates, [])

    def test_small_files_and_program_files_are_skipped(self) -> None:
        tiny = os.urandom(500)
        self.write("x/a.txt", tiny)
        self.write("y/a.txt", tiny)
        program = os.urandom(5000)
        self.write("x/tool.dll", program)
        self.write("y/tool.dll", program)
        self.assertEqual(self.scan().duplicates, [])

    def test_keeper_prefers_the_library_over_the_parked_copy_and_inboxes(self) -> None:
        guard = replace(self.guard, preferred=(os.path.normcase(str(self.base / "Library")),),
                        parked=(os.path.normcase(str(self.base / "Library" / "Duplicates")),),
                        inboxes=(os.path.normcase(str(self.base / "Downloads")),))
        blob = os.urandom(20_000)
        self.write("Library/Duplicates/Docs/report.pdf", blob)
        self.write("Downloads/report.pdf", blob)
        self.write("Library/Docs/report.pdf", blob)
        group = self.scan(guard=guard).duplicates[0]
        self.assertEqual(Path(group.keeper.path).parent.name, "Docs")
        self.assertNotIn("Duplicates", group.keeper.path)

    def test_keep_and_without(self) -> None:
        blob = os.urandom(20_000)
        for folder in ("a", "b", "c"):
            self.write(f"{folder}/same.bin", blob)
        report = self.scan()
        group = report.duplicates[0]
        chosen = group.keep(group.copies[2].path)
        self.assertEqual(chosen.keeper.path, group.copies[2].path)
        self.assertTrue(chosen.chosen)
        after = report.without([chosen.copies[1].path], self.guard)
        self.assertEqual(len(after.duplicates[0].copies), 2)
        gone = after.without([after.duplicates[0].copies[1].path], self.guard)
        self.assertEqual(gone.duplicates, [])  # a single copy left is no longer a group
        self.assertEqual(gone.drives[0].tree.size, 20_000)

    def test_cancel_while_comparing_keeps_the_walk(self) -> None:
        blob = os.urandom(3 * MiB)
        self.write("a/big.bin", blob)
        self.write("b/big.bin", blob)
        calls = {"count": 0}

        def cancel() -> bool:
            calls["count"] += 1
            return calls["count"] > 3  # let the walk finish, stop inside hashing

        report = self.scan(should_cancel=cancel)
        self.assertTrue(report.hash_cancelled)
        self.assertEqual(report.drives[0].tree.size, 6 * MiB)


class InboxTests(_Tree):
    def settings(self, **extra):
        config = self.base / "config.json"
        config.write_text(json.dumps({"inbox_folders": ["Downloads", "Desktop"], "library_root": "Library",
                                      "log_file": "history.jsonl", "gemini": {"enabled": False}, **extra}),
                          encoding="utf-8")
        return load_settings(config)

    def test_old_files_and_what_is_left_out(self) -> None:
        now = time.time()
        old = self.write("Downloads/old.zip", 100)
        fresh = self.write("Downloads/new.zip", 100)
        future = self.write("Downloads/future.zip", 100)
        nested = self.write("Downloads/Telegram/old-video.mp4", 100)
        self.write("Desktop/Shortcut.lnk", 10)
        self.write("Desktop/~$lock.docx", 10)
        self.write("Desktop/project/.git/HEAD", 10)
        self.write("Desktop/project/old.txt", 10)
        self.write("Desktop/sub/old-desktop.txt", 10)
        for path, age_days in ((old, 400), (fresh, 1), (nested, 400)):
            stamp = now - age_days * 86400
            os.utime(path, (stamp, stamp))
        os.utime(future, (now + 86400 * 30, now + 86400 * 30))
        files = storage.scan_inboxes(self.settings(), self.guard, deep=[str(self.base / "Downloads")])
        names = {info.name for info in files}
        self.assertEqual(names, {"old.zip", "new.zip", "future.zip", "old-video.mp4"})
        # created just now, so "old" means modified long ago AND added long ago: birth time keeps these fresh
        aged = [replace(info, birth=now - 400 * 86400) for info in files]
        found = {info.name for info in storage.old_files(aged, older_than_days=182, now=now)}
        self.assertEqual(found, {"old.zip", "old-video.mp4"})

    @unittest.skipUnless(os.name == "nt", "file attributes are Windows-only")
    def test_desktop_ini_is_left_out(self) -> None:
        ini = self.write("Desktop/desktop.ini", 10)
        ctypes.windll.kernel32.SetFileAttributesW(str(ini), 0x2 | 0x4)
        files = storage.scan_inboxes(self.settings(), self.guard, deep=[])
        self.assertEqual(files, [])


class RecycleTests(_Tree):
    def setUp(self) -> None:
        super().setUp()
        config = self.base / "config.json"
        config.write_text(json.dumps({"inbox_folders": ["Downloads"], "library_root": "Library",
                                      "log_file": "history.jsonl", "gemini": {"enabled": False}}),
                          encoding="utf-8")
        self.settings = load_settings(config)
        self.organizer = Organizer(self.settings)
        self.bin = self.base / "bin"
        self.bin.mkdir()

    def recycler(self, path: str) -> None:
        os.replace(path, self.bin / f"{len(list(self.bin.iterdir()))}-{os.path.basename(path)}")

    def group(self) -> storage.DuplicateGroup:
        blob = os.urandom(20_000)
        self.write("Music/a.mp3", blob)
        self.write("Downloads/a (1).mp3", blob)
        self.write("Desktop/a (2).mp3", blob)
        return self.scan().duplicates[0]

    def run_all(self, items):
        ready, refused = storage.plan_recycle(items, self.guard, policy=no_policy)
        verified, stale = storage.verify_recycle(ready)
        result = storage.recycle_items(verified, organizer=self.organizer, recycler=self.recycler)
        return result, refused + stale

    def test_duplicate_extras_go_and_the_keeper_stays_logged_in_history(self) -> None:
        group = self.group()
        items = [storage.RecycleItem(copy, "Duplicate", "dup", keeper=group.keeper) for copy in group.extras]
        result, refused = self.run_all(items)
        self.assertEqual(refused, [])
        self.assertEqual(len(result.recycled), 2)
        self.assertEqual(result.bytes, 40_000)
        self.assertTrue(os.path.exists(group.keeper.path))
        self.assertEqual(len(list(self.bin.iterdir())), 2)
        records = [record for record in self.organizer.records() if record.get("event") == "recycle"]
        self.assertEqual(len(records), 2)
        self.assertEqual({record["keeper"] for record in records}, {group.keeper.path})
        self.assertEqual(self.organizer.history(), [])  # sort history is unchanged by default
        batches = self.organizer.history(kinds=("move", "recycle"))
        self.assertEqual((batches[0]["kind"], batches[0]["count"], batches[0]["bytes"]), ("recycle", 2, 40_000))
        self.assertEqual(self.organizer.undo_batch(None), (None, 0, []))  # undo never touches clean-ups
        self.assertEqual(self.organizer.newest_batch()["kind"], "recycle")

    def test_every_copy_selected_still_leaves_one(self) -> None:
        group = self.group()
        everything = [storage.RecycleItem(copy, "Duplicate", "dup", keeper=group.keeper) for copy in group.copies]
        result, refused = self.run_all(everything)
        self.assertEqual(len(result.recycled), 2)
        self.assertEqual(len(refused), 1)
        self.assertIn("being kept", refused[0][1])
        self.assertTrue(os.path.exists(group.keeper.path))

    def test_keeper_inside_the_same_batch_is_refused(self) -> None:
        group = self.group()
        extra = group.extras[0]
        items = [storage.RecycleItem(extra, "Duplicate", "dup", keeper=group.keeper),
                 storage.RecycleItem(group.keeper, "Big file", "big")]
        ready, refused = storage.plan_recycle(items, self.guard, policy=no_policy)
        self.assertEqual([item.info.path for item in ready], [group.keeper.path])
        self.assertIn("same clean-up", refused[0][1])

    def test_changed_or_missing_files_and_keepers_are_refused(self) -> None:
        group = self.group()
        changed, missing = group.extras
        Path(changed.path).write_bytes(os.urandom(20_000))
        os.utime(changed.path, ns=(changed.mtime_ns + 10 ** 9, changed.mtime_ns + 10 ** 9))
        os.remove(missing.path)
        items = [storage.RecycleItem(copy, "Duplicate", "dup", keeper=group.keeper) for copy in group.extras]
        result, refused = self.run_all(items)
        self.assertEqual(result.recycled, [])
        self.assertEqual(sorted(why for _, why in refused), ["kept: it changed since the scan", "kept: the file is gone"])

        group = self.group()
        os.remove(group.keeper.path)
        result, refused = self.run_all([storage.RecycleItem(group.extras[0], "Duplicate", "dup", keeper=group.keeper)])
        self.assertEqual(result.recycled, [])
        self.assertIn("being kept is gone", refused[0][1])

    def test_locked_long_and_policy_refusals(self) -> None:
        path = self.write("Downloads/big.iso", 5000)
        report = self.scan()
        info = next(item for item in report.biggest if item.path == str(path))
        for flags, expected in ((storage.F_PROTECTED, "program or app"), (storage.F_INTERNAL, "project"),
                                (storage.F_HIDDEN, "hidden"), (storage.F_LONG, "too long")):
            _, refused = storage.plan_recycle([storage.RecycleItem(replace(info, flags=flags), "Big file", "big")],
                                              self.guard, policy=no_policy)
            self.assertIn(expected, refused[0][1])
        protected = replace(self.guard, protected_files=frozenset({os.path.normcase(str(path))}))
        _, refused = storage.plan_recycle([storage.RecycleItem(info, "Big file", "big")], protected, policy=no_policy)
        self.assertIn("program or app", refused[0][1])
        _, refused = storage.plan_recycle([storage.RecycleItem(info, "Big file", "big")], self.guard,
                                          policy=lambda root: (True, None))
        self.assertIn("Recycle Bin is off", refused[0][1])
        _, refused = storage.plan_recycle([storage.RecycleItem(info, "Big file", "big")], self.guard,
                                          policy=lambda root: (False, 100))
        self.assertIn("too big for the Recycle Bin", refused[0][1])
        relative = replace(info, path="big.iso")
        _, refused = storage.plan_recycle([storage.RecycleItem(relative, "Big file", "big")], self.guard,
                                          policy=no_policy)
        self.assertIn("not a full path", refused[0][1])

    def test_a_refusing_recycler_and_cancel(self) -> None:
        path = self.write("Downloads/a.bin", 3000)
        info = next(item for item in self.scan().biggest if item.path == str(path))

        def refuse(target: str) -> None:
            raise winshell.RecycleError("Not recycled: the file is open in another program")

        result = storage.recycle_items([storage.RecycleItem(info, "Big file", "big")], organizer=self.organizer,
                                       recycler=refuse)
        self.assertEqual(result.recycled, [])
        self.assertIn("open in another program", result.refused[0][1])
        result = storage.recycle_items([storage.RecycleItem(info, "Big file", "big")], organizer=self.organizer,
                                       recycler=self.recycler, should_cancel=lambda: True)
        self.assertTrue(result.cancelled)
        self.assertTrue(path.exists())

    def test_unwritable_log_stops_before_anything_moves(self) -> None:
        path = self.write("Downloads/a.bin", 3000)
        info = next(item for item in self.scan().biggest if item.path == str(path))
        with patch.object(Organizer, "log_writable", return_value=False):
            with self.assertRaises(OSError):
                storage.recycle_items([storage.RecycleItem(info, "Big file", "big")], organizer=self.organizer,
                                      recycler=self.recycler)
        self.assertTrue(path.exists())


class ShellStructTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "shell32 is Windows-only")
    def test_struct_layouts(self) -> None:
        operation, query = winshell._shell_structs()
        wide = ctypes.sizeof(ctypes.c_void_p) == 8
        self.assertEqual(ctypes.sizeof(operation), 56 if wide else 30)
        self.assertEqual(ctypes.sizeof(query), 24 if wide else 20)
        buffer = ctypes.create_unicode_buffer("C:\\x.txt" + "\0")
        self.assertEqual(buffer[len("C:\\x.txt"):], "\0\0")

    def test_path_problems(self) -> None:
        self.assertIn("full path", winshell.recycle_path_problem("relative.txt"))
        self.assertIn("device prefix", winshell.recycle_path_problem("\\\\?\\C:\\x.txt"))
        self.assertIn("too long", winshell.recycle_path_problem("C:\\" + "x" * 300))
        with tempfile.TemporaryDirectory() as temp:
            self.assertIn("not a file", winshell.recycle_path_problem(temp))
            self.assertIn("gone", winshell.recycle_path_problem(os.path.join(temp, "missing.txt")))

    @unittest.skipUnless(os.environ.get("SMART_SORTER_LIVE_RECYCLE") == "1", "set SMART_SORTER_LIVE_RECYCLE=1")
    def test_live_recycle_bin(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "smart-sorter-live-recycle-test.txt"
            target.write_text("safe to delete", encoding="utf-8")
            with winshell.com_apartment():
                winshell.recycle(str(target))
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
