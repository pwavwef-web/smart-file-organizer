"""The Storage page 2.1 in the real window: suggestions, deep clean, folder and photo copies,
low-space alerts, the weekly check, exclusions and Google Drive."""
from __future__ import annotations

import json
import os
import tempfile
import time
import tkinter as tk
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from smart_sorter import cloud, config_store, deepclean, storage
from smart_sorter.formatting import format_size
from smart_sorter.organizer import Organizer
from smart_sorter.ui import SmartSorterApp

try:
    from test_cloud import CLIENT, FakeDrive
    from test_storage_plus import age
except ImportError:  # run as tests.test_ui_storage
    from tests.test_cloud import CLIENT, FakeDrive
    from tests.test_storage_plus import age

MiB = 1024 * 1024
GiB = 1024 ** 3


class _App(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.disk = self.base / "disk"
        for folder in ("Downloads", "Desktop", "Pictures", "Videos"):
            (self.disk / folder).mkdir(parents=True)
        self.junk = self.base / "junk-temp"
        self.junk.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps({
            "inbox_folders": [str(self.disk / "Downloads")], "library_root": str(self.disk / "Library"),
            "log_file": "history.jsonl", "minimum_age_seconds": 0, "gemini": {"enabled": False},
            "notifications": {"enabled": False}}), encoding="utf-8")
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config)
        app = self.app
        app.list_drives = lambda: [storage.drive_for_folder(self.disk, label="Test disk")]
        app.guard_factory = lambda settings: replace(storage.default_guard(settings, config_path=self.config),
                                                     protect_appdata=False)
        app.recycle_policy = lambda root: (False, None)
        app.bin_info = lambda root: (3 * MiB, 2)
        app.recycler = lambda path, hwnd: os.replace(path, self.bin / f"{len(os.listdir(self.bin))}-{Path(path).name}")
        app.storage_cache_factory = lambda settings: None
        app.junk_kinds_factory = lambda settings: [
            deepclean.JunkKind("temp", "Temporary files", "Left behind by apps.", deepclean.DELETE, (str(self.junk),),
                               min_age_hours=0, units=True, auto=True),
            deepclean.JunkKind("recycle-bin", "Recycle Bin", "Deleted files.", deepclean.EMPTY_BIN, ("X:\\",),
                               group="Recycle Bin", min_age_hours=0, default=False)]
        app.precious_factory = lambda settings: deepclean.Precious()
        app.running_apps = lambda: set()
        app.in_use_check = lambda path: False
        self.emptied: list[str] = []
        app.bin_emptier = lambda root, hwnd: self.emptied.append(root)
        app.system_facts = lambda: (False, 0)
        self.notified: list[tuple[str, str]] = []
        app.notify_os = lambda title, message, **kwargs: self.notified.append((title, message))
        app.find_desktop = lambda: []
        # Never reach the real Google: every endpoint is a closed local port unless a test swaps in the fake.
        dead = "http://127.0.0.1:9"
        app.cloud_factory = lambda settings: cloud.GoogleDrive(
            cloud.TokenStore(self.base / "google-drive.bin"), auth_url=f"{dead}/auth", token_url=f"{dead}/token",
            api_url=f"{dead}/drive/v3", upload_url=f"{dead}/upload/drive/v3", revoke_url=f"{dead}/revoke",
            sleep=lambda seconds: None)
        app.cloud_drive = None  # the window made one while loading the settings form
        app.open_browser = lambda url: None

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.temp.cleanup()

    def wait(self, condition, timeout: float = 20) -> None:
        deadline = time.monotonic() + timeout
        while not condition() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.root.update()
        self.assertTrue(condition(), "timed out")

    def wait_task(self) -> None:
        self.wait(lambda: not self.app.busy)

    def wait_junk(self) -> None:
        self.wait(lambda: self.app.junk_scan is None and self.app.junk_report is not None)

    def wait_scan(self) -> None:
        self.wait(lambda: self.app.storage_scan is None and self.app.storage_report is not None)

    def put_junk(self, name: str, size: int) -> Path:
        path = self.junk / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(size))
        old = time.time() - 30
        os.utime(path, (old, old))
        return path


class CleanUpTests(_App):
    def test_measures_ticks_cleans_and_logs(self) -> None:
        first = self.put_junk("setup.log", 5000)
        second = self.put_junk("app/cache.bin", 7000)
        self.app._show_page("storage")
        self.wait_junk()
        self.assertEqual(self.app.storage_stat_vars["junk"].get(), format_size(12000 + 3 * MiB))
        self.app.show_storage_tab("cleanup")
        tree = self.app.storage_trees["cleanup"]
        self.assertTrue(tree.exists("junk-temp") and tree.exists("junk-recycle-bin"))
        self.assertEqual(self.app.clean_button.cget("text"), f"Clean {format_size(12000)}")  # the bin isn't ticked
        self.app._toggle_junk("junk-recycle-bin")
        self.assertEqual(self.app.clean_button.cget("text"), f"Clean {format_size(12000 + 3 * MiB)}")
        with patch("smart_sorter.ui_cleanup.messagebox.askyesno", return_value=True) as ask:
            self.app.clean_selected()
            self.wait_task()
        self.assertIn("can't be undone", ask.call_args.args[1])
        self.assertFalse(first.exists() or second.exists())
        self.assertTrue(self.junk.exists())
        self.assertEqual(self.emptied, ["X:\\"])
        events = [record["event"] for record in Organizer(self.app.settings).records()]
        self.assertEqual(events, ["clean", "clean"])
        self.app.refresh_history()
        statuses = [self.app.history.item(iid, "values")[3] for iid in self.app.history.get_children()]
        self.assertTrue(statuses[0].startswith("Cleaned up"))
        # Ctrl+Z after a clean-up explains instead of undoing anything
        with patch("smart_sorter.ui.messagebox.showinfo") as info, \
                patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked to undo")):
            self.app.undo_last_batch()
        self.assertIn("can't be undone", info.call_args.args[0].casefold() + info.call_args.args[1].casefold())

    def test_activity_details_name_each_removed_folder(self) -> None:
        from smart_sorter.ui_dialogs import BatchDialog

        records = [{"event": "clean", "batch_id": "b", "category": "Empty folders", "files": 2,
                    "source": str(self.disk), "destination": "Removed",
                    "folders": [str(self.disk / "Library" / "Old"), str(self.disk / "Downloads" / "x")]}]
        dialog = BatchDialog(self.root, self.app.colors, batch={"batch_id": "b", "kind": "clean", "timestamp": ""},
                             records=records, on_open=lambda path: None, on_reveal=lambda path: None,
                             on_undo=lambda batch_id: None)
        try:
            rows = [dialog.tree.item(iid, "values") for iid in dialog.tree.get_children()]
            self.assertEqual([row[0] for row in rows], ["Empty folders", "Old", "x"])
            dialog.tree.selection_set("0-1")
            self.assertEqual(dialog._current(), self.disk / "Downloads")
        finally:
            dialog.destroy()

    def test_declining_changes_nothing(self) -> None:
        kept = self.put_junk("setup.log", 5000)
        self.app._show_page("storage")
        self.wait_junk()
        with patch("smart_sorter.ui_cleanup.messagebox.askyesno", return_value=False):
            self.app.clean_selected()
        self.assertTrue(kept.exists())
        self.assertFalse(self.app.busy)

    def test_an_open_app_blocks_its_row(self) -> None:
        cache = self.base / "cache"
        (cache / "data").mkdir(parents=True)
        (cache / "data" / "f").write_bytes(b"x" * 4000)
        self.app.junk_kinds_factory = lambda settings: [deepclean.JunkKind(
            "cache-edge", "Edge cache", "", deepclean.DELETE, (str(cache),), group="Browsers", min_age_hours=0,
            apps=("msedge.exe",), app_name="Edge")]
        self.app.running_apps = lambda: {"msedge.exe"}
        self.app._show_page("storage")
        self.wait_junk()
        tree = self.app.storage_trees["cleanup"]
        self.assertEqual(tree.item("junk-cache-edge", "values")[2], "Close Edge first")
        self.app._toggle_junk("junk-cache-edge")
        self.assertEqual(self.app.chosen_junk(), [])
        tips = [tip.key for tip in self.app._current_suggestions()]
        self.assertNotIn("junk-closed", tips)  # under 100 MB: not worth a suggestion


class SuggestionTests(_App):
    def test_cards_and_their_buttons(self) -> None:
        self.put_junk("setup.log", 30 * MiB)
        self.app.bin_info = lambda root: (300 * MiB, 40)
        roomy = replace(storage.drive_for_folder(self.disk, label="Test disk"), total=500 * GiB, used=100 * GiB,
                        free=400 * GiB)  # however full the real drive is, no low-space card comes first
        self.app.list_drives = lambda: [roomy]
        self.app._show_page("storage")
        self.wait_junk()
        tips = self.app._current_suggestions()
        keys = [tip.key for tip in tips]
        self.assertEqual(keys[:2], ["bin", "junk"])  # biggest first
        self.assertIn("storage-sense", keys)
        self.assertIn("scan", keys)
        self.assertTrue(self.app.suggestion_widgets)
        self.app.run_suggestion("clean:recycle-bin")
        self.assertEqual(self.app.storage_tab_var.get(), "cleanup")
        self.assertTrue(self.app.junk_checked["recycle-bin"])
        self.assertEqual(self.app.storage_trees["cleanup"].focus(), "junk-recycle-bin")
        self.app.run_suggestion("tab:duplicates:similar")
        self.assertEqual((self.app.storage_tab_var.get(), self.app.storage_dup_view), ("duplicates", "similar"))
        self.assertTrue(self.app.storage_intro.winfo_manager())  # duplicates need a scan first

    def test_tray_free_up_space_opens_suggestions(self) -> None:
        self.app.storage_tab_var.set("old")
        self.app._tray_command("space")
        self.root.update()
        self.assertEqual((self.app.current_page, self.app.storage_tab_var.get()), ("storage", "suggest"))


class CopiesTests(_App):
    def make_copies(self) -> None:
        from PIL import Image, ImageDraw

        album = {"a.jpg": os.urandom(3 * MiB), "b.jpg": os.urandom(2 * MiB), "c.txt": b"notes"}
        for folder in ("Pictures/Trip", "Desktop/Trip - Copy"):
            for name, data in album.items():
                (self.disk / folder).mkdir(parents=True, exist_ok=True)
                (self.disk / folder / name).write_bytes(data)
        image = Image.new("RGB", (800, 600), (30, 90, 160))
        draw = ImageDraw.Draw(image)
        for step in range(0, 800, 37):
            draw.ellipse((step, step % 600, step + 120, step % 600 + 90), fill=(step % 255, 200, 40))
        image.save(self.disk / "Pictures" / "sunset.png")
        small = self.disk / "Downloads" / "sunset small.jpg"
        image.resize((400, 300)).save(small, quality=70)
        for picture in (self.disk / "Pictures" / "sunset.png", small):
            with picture.open("ab") as handle:
                handle.write(os.urandom(20_000 if picture == small else 40_000))  # big enough to be compared

    def test_folder_and_photo_views(self) -> None:
        self.make_copies()
        self.app._show_page("storage")
        self.app.start_storage_scan()
        self.wait_scan()
        report = self.app.storage_report
        self.assertEqual(len(report.folders), 1)
        self.assertEqual(len(report.similar), 1)
        self.assertEqual(report.duplicates, [])  # the files inside the copied folder aren't listed twice
        self.assertEqual(self.app.storage_stat_vars["duplicates"].get(), format_size(report.folders[0].reclaimable))
        self.app.show_storage_tab("duplicates")
        self.app.set_dup_view("folders")
        tree = self.app.storage_trees["duplicates"]
        self.assertIn("3 files", tree.item("dup-0", "text"))
        self.assertTrue(self.app.storage_dup_view_var.get().startswith("Copied folders (1)"))
        self.app.set_dup_view("similar")
        self.assertTrue(self.app.storage_preview_frame.winfo_manager())
        tree.selection_set("dup-0-1")
        self.root.update()
        self.assertTrue(str(self.app.storage_preview_labels[1][0].cget("image")))  # a real preview is shown
        self.assertIn("400 × 300", self.app.storage_preview_labels[1][1].cget("text"))
        with patch("smart_sorter.ui_storage.messagebox.askyesno", return_value=True) as ask:
            self.app._recycle_duplicates(selected=False)
            self.wait_task()
        self.assertIn("aren't byte-for-byte the same", ask.call_args.args[1])
        self.assertFalse((self.disk / "Downloads" / "sunset small.jpg").exists())
        self.assertTrue((self.disk / "Pictures" / "sunset.png").exists())
        self.app.set_dup_view("folders")
        with patch("smart_sorter.ui_storage.messagebox.askyesno", return_value=True) as ask:
            self.app._recycle_duplicates(selected=False)
            self.wait_task()
        self.assertIn("Move 1 folder", ask.call_args.args[1])
        self.assertFalse((self.disk / "Desktop" / "Trip - Copy").exists())
        self.assertTrue((self.disk / "Pictures" / "Trip" / "a.jpg").exists())
        self.assertEqual(self.app.storage_report.folders, [])

    def test_excluding_a_folder_locks_what_is_in_it(self) -> None:
        self.make_copies()
        self.app._show_page("storage")
        self.app.start_storage_scan()
        self.wait_scan()
        with patch("smart_sorter.ui_storage.messagebox.askyesno", return_value=True):
            self.app.exclude_folder(str(self.disk / "Desktop"))
        raw = config_store.read_raw(self.config)
        self.assertEqual(raw["storage"]["exclude"], [str(self.disk / "Desktop")])
        group = self.app.storage_report.folders[0]
        self.assertEqual(group.copies[1].locked(duplicate=True), "in a folder you excluded")
        self.assertEqual(group.extras, ())


class SpaceWatchTests(_App):
    def test_low_space_notifies_once_and_badges(self) -> None:
        drive = storage.Drive("Z:\\", "Data", "NTFS", 240 * GiB, 236 * GiB, 4 * GiB)
        self.app.list_drives = lambda: [drive]
        self.app.storage_drives = [drive]
        self.app.storage_watch_tick(now=1_000_000)
        self.assertEqual(len(self.notified), 1)  # the window is hidden: a Windows notification
        self.assertIn("almost full", self.notified[0][0])
        self.app.storage_watch_tick(now=1_000_000 + 600)
        self.assertEqual(len(self.notified), 1)  # not again so soon
        self.assertEqual(self.app.sidebar.badges.get("storage"), "1")
        self.assertTrue(self.app.space_warnings)
        self.app._sync_tray()  # no tray in tests, but nothing breaks
        self.assertEqual(self.app.space_state.samples["Z:"][-1][1], 4 * GiB)

    def test_alerts_can_be_switched_off(self) -> None:
        raw = config_store.read_raw(self.config)
        raw["storage"] = {"alerts": False, "weekly_check": False}
        config_store.save_raw(self.config, raw)
        self.app._load_config_from_entry(show_errors=False)
        drive = storage.Drive("Z:\\", "Data", "NTFS", 240 * GiB, 236 * GiB, 4 * GiB)
        self.app.list_drives = lambda: [drive]
        self.app.storage_watch_tick(now=1_000_000)
        self.assertEqual(self.notified, [])

    def test_weekly_check_and_optional_auto_clean(self) -> None:
        raw = config_store.read_raw(self.config)
        raw["storage"] = {"auto_clean": True}
        config_store.save_raw(self.config, raw)
        self.app._load_config_from_entry(show_errors=False)
        junk = self.put_junk("old.log", 9000)
        self.app.space_state.last_junk_check = 0
        self.app.space_state.last_auto_clean = 0
        self.app.storage_watch_tick()
        self.wait(lambda: self.app.junk_scan is None and self.app.auto_clean_thread is None
                  and self.app.space_state.last_auto_clean > 0)
        self.wait(lambda: not junk.exists())
        self.wait(lambda: any("Weekly clean-up" in title for title, _ in self.notified))
        records = Organizer(self.app.settings).records()
        self.assertEqual([(record["event"], record["key"]) for record in records], [("clean", "temp")])
        self.assertEqual(self.emptied, [])  # the Recycle Bin is never emptied by itself

    def test_settings_round_trip(self) -> None:
        self.app._load_settings_form()
        self.app.s_vars["st_low"].set("15")
        self.app.s_vars["st_photos"].set(False)
        self.app.s_vars["st_cloud_folder"].set("Archive")
        self.app.exclude_items = [str(self.disk / "Videos")]
        with patch("smart_sorter.ui.messagebox.showerror") as error:
            self.app.save_settings()
        error.assert_not_called()
        options = self.app.settings.storage
        self.assertEqual((options.low_space_percent, options.similar_photos, options.cloud_folder),
                         (15, False, "Archive"))
        self.assertEqual(options.exclude, ((self.disk / "Videos").resolve(),))
        self.app.s_vars["st_cloud_folder"].set("bad:name")
        with patch("smart_sorter.ui.messagebox.showerror") as error:
            self.app.save_settings()
        error.assert_called_once()


class GoogleDriveTests(_App):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeDrive()
        base = self.fake.base
        self.drive = cloud.GoogleDrive(cloud.TokenStore(self.base / "google-drive.bin"), auth_url=f"{base}/auth",
                                       token_url=f"{base}/token", api_url=f"{base}/drive/v3",
                                       upload_url=f"{base}/upload/drive/v3", revoke_url=f"{base}/revoke",
                                       sleep=lambda seconds: None)
        self.app.cloud_factory = lambda settings: self.drive
        self.app.cloud_drive = None
        self.app.open_browser = self.fake.browser
        self.app.cloud_in_use = lambda path: False

    def tearDown(self) -> None:
        self.fake.close()
        super().tearDown()

    def test_connect_move_and_bring_back(self) -> None:
        movie = self.disk / "Videos" / "holiday.mp4"
        movie.write_bytes(os.urandom(2 * MiB))
        age(movie, 400)  # created and changed a year ago
        raw = config_store.read_raw(self.config)
        raw["storage"] = {"cloud_min_mb": 1}
        config_store.save_raw(self.config, raw)
        self.app._load_config_from_entry(show_errors=False)
        self.app._show_page("storage")
        self.app.show_storage_tab("cloud")
        self.assertEqual(self.app.cloud_connect_button.cget("text"), "Connect…")
        with patch("smart_sorter.ui_cloud.ConnectDialog") as dialog:
            dialog.return_value.result = ("google", CLIENT, "secret")
            self.app.connect_cloud()
            self.wait_task()
        self.assertEqual(self.app.ui_state.cloud_target, "google")
        self.assertIn("me@example.com", self.app.storage_hint.cget("text"))
        self.assertEqual(self.app.cloud_connect_button.cget("text"), "Disconnect")
        self.app.start_storage_scan()
        self.wait_scan()
        tree = self.app.storage_trees["cloud"]
        self.assertEqual(tree.item("cloud-c-0", "text").strip(), "holiday.mp4")  # suggested: big and untouched for a year
        self.app._tick_rows("cloud", "cloud-ready")  # the group's box ticks every file in it
        self.root.update()
        self.assertEqual(tree.selection(), ("cloud-c-0",))
        self.assertIn("1 file selected", self.app.storage_hint.cget("text"))
        self.assertIn("me@example.com", self.app.storage_hint.cget("text"))
        with patch("smart_sorter.ui_cloud.messagebox.askyesno", return_value=True):
            self.app.offload_selected("cloud")
            self.wait_task()
        self.assertFalse(movie.exists())
        self.assertEqual(len(os.listdir(self.bin)), 1)
        self.assertTrue(tree.exists("cloud-m-0"))
        self.assertEqual(tree.item("cloud-m-0", "text").strip(), "holiday.mp4")
        trail = next(item for item in self.app._find_trails() if item.name == "holiday.mp4")
        self.assertEqual(trail.state, "in Google Drive")
        tree.selection_set("cloud-m-0")
        self.app.bring_back_selected()
        self.wait_task()
        self.assertTrue(movie.exists())
        self.assertFalse(tree.exists("cloud-m-0"))

    def test_moving_without_a_connection_offers_to_connect(self) -> None:
        movie = self.disk / "Videos" / "holiday.mp4"
        movie.write_bytes(os.urandom(2 * MiB))
        self.app._show_page("storage")
        self.app.start_storage_scan()
        self.wait_scan()
        tree = self.app.storage_trees["biggest"]
        tree.selection_set(tree.get_children()[0])
        with patch("smart_sorter.ui_cloud.messagebox.askyesno", return_value=False) as ask:
            self.app.offload_selected("biggest")
        self.assertIn("isn't connected", ask.call_args.args[1])
        self.assertTrue(movie.exists())

    def test_drive_for_desktop_needs_no_sign_in(self) -> None:
        my_drive = self.base / "G" / "My Drive"
        my_drive.mkdir(parents=True)
        self.app.find_desktop = lambda: [cloud.DesktopDrive(my_drive, streamed=True)]
        with patch("smart_sorter.ui_cloud.ConnectDialog") as dialog:
            dialog.return_value.result = ("desktop", str(my_drive), True)
            self.app.connect_cloud()
        self.assertEqual(self.app.ui_state.cloud_target, f"desktop:{my_drive}|stream")
        target = self.app.cloud_target()
        self.assertIsInstance(target, cloud.DesktopDrive)
        self.assertTrue(target.streamed)
        self.assertTrue(self.app.cloud_ready())


if __name__ == "__main__":
    unittest.main()
