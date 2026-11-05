"""Desktop flows added in 2.0: Find, teaching a rule, copy stacks, the tray and pausing auto-tidy."""
from __future__ import annotations

import json
import os
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from smart_sorter import config_store, locate, versions
from smart_sorter.config import load_settings
from smart_sorter.ui import SmartSorterApp
from smart_sorter.ui_state import load_state, state_path


class AppTestCase(unittest.TestCase):
    tray = False

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps({
            "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "history.jsonl",
            "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
            "minimum_age_seconds": 0, "scan_interval_seconds": 60,
            "gemini": {"enabled": False}, "notifications": {"enabled": False}, "rules": [],
        }), encoding="utf-8")
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config, tray=self.tray)

    def tearDown(self) -> None:
        try:
            self.app._cancel_timers()
            self.root.destroy()
        except tk.TclError:
            pass
        self.temp.cleanup()

    def wait(self) -> None:
        deadline = time.monotonic() + 10
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy)
        self.root.update()

    def organize_inbox(self) -> None:
        self.app.preview()
        self.wait()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.apply_selected()
        self.wait()


class FindTests(AppTestCase):
    def test_find_searches_history_and_puts_a_file_back(self) -> None:
        (self.inbox / "Quarterly plan.docx").write_text("plan", encoding="utf-8")
        (self.inbox / "holiday.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 100)
        self.organize_inbox()
        self.assertFalse((self.inbox / "Quarterly plan.docx").exists())

        self.app.open_find("quarterly")
        dialog = self.app.find_dialog
        self.assertIsNotNone(dialog)
        self.root.update()
        dialog.render()
        self.assertEqual([trail.name for trail in dialog.shown], ["Quarterly plan.docx"])
        self.assertIn("1 of 2", dialog.count_var.get())
        self.assertIn("General", dialog.tree.item("0", "values")[1])

        with patch("smart_sorter.ui_find.FindDialog.reveal") as reveal:
            dialog.entry.event_generate("<Return>")
        dialog.put_back()
        self.assertTrue((self.inbox / "Quarterly plan.docx").exists())
        self.assertIn("back where it was", dialog.detail_var.get())
        dialog.query_var.set("quarterly")
        dialog.render()
        self.assertEqual(dialog.states[0], locate.STATE_PUT_BACK)
        self.assertIn("disabled", dialog.back_button.state())

        # Ctrl+K again focuses the same window instead of opening a second one.
        self.app.open_find("holiday")
        self.assertIs(self.app.find_dialog, dialog)
        self.assertEqual(dialog.query_var.get(), "holiday")
        self.app.set_theme("dark")  # the window's colours are fixed, so a theme change closes it
        self.assertFalse(self.app._find_open())

    def test_find_index_is_cached_until_the_log_changes(self) -> None:
        (self.inbox / "notes.txt").write_text("n", encoding="utf-8")
        self.organize_inbox()
        first = self.app._find_trails()
        self.assertIs(self.app._find_trails(), first)
        with open(self.app.settings.log_file, "a", encoding="utf-8") as handle:
            handle.write("\n")
        self.assertIsNot(self.app._find_trails(), first)


class TeachTests(AppTestCase):
    def test_change_category_can_teach_a_rule(self) -> None:
        (self.inbox / "google-services.json").write_text("{}", encoding="utf-8")
        self.app.preview()
        self.wait()
        iid = self.app.tree.get_children()[0]
        self.app.tree.selection_set(iid)
        seen: dict[str, object] = {}

        class Picked:
            def __init__(self, *args: object, **kwargs: object) -> None:
                seen.update(kwargs)
                self.result = "Code"
                self.learned = (str(kwargs["keyword"]), str(kwargs["extension"]))

        with patch("smart_sorter.ui.CategoryDialog", Picked):
            self.app.change_category(teach=True)
        self.assertEqual((seen["keyword"], seen["extension"], seen["teach"]), ("google services", ".json", True))
        self.assertEqual(self.app.moves_by_iid[iid].classification.category, "Code")
        rules = config_store.read_raw(self.config)["rules"]
        self.assertEqual(rules, [{"name": "Code", "destination": "{Documents}\\Code", "keywords": ["google services"],
                                  "extensions": [".json"], "priority": 90}])
        self.assertEqual([rule.name for rule in self.app.settings.rules], ["Code"])

        # Next time it is recognised by the rule, without asking.
        self.app.preview()
        self.wait()
        move = self.app.moves_by_iid[self.app.tree.get_children()[0]]
        self.assertEqual((move.classification.category, move.classification.source), ("Code", "local rule"))

    def test_category_dialog_learned_value(self) -> None:
        from smart_sorter.ui_dialogs import CategoryDialog

        with patch.object(CategoryDialog, "present", lambda self, width, height: None):
            dialog = CategoryDialog(self.root, self.app.colors, categories=["Code", "Data"], current="Data", count=1,
                                    keyword="google services", extension=".json", teach=False)
        self.assertIsNone(dialog.learned)
        dialog.teach_var.set(True)
        self.assertEqual(dialog.learned, ("google services", ".json"))
        dialog.only_type_var.set(False)
        self.assertEqual(dialog.learned, ("google services", ""))
        dialog.keyword_var.set("  ")
        self.assertIsNone(dialog.learned)
        dialog.destroy()


class CopyStackPageTests(AppTestCase):
    def test_folders_page_lists_and_stacks_numbered_copies(self) -> None:
        general = self.base / "sorted" / "Documents" / "General"
        general.mkdir(parents=True)
        for index, name in enumerate(("Menu.docx", "Menu (1).docx", "Menu (2).docx")):
            path = general / name
            path.write_text(name, encoding="utf-8")
            stamp = time.time() - 1000 + index * 100
            os.utime(path, (stamp, stamp))
        self.app.refresh_folders()
        self.assertEqual([stack.plain_name for stack in self.app.copy_stacks], ["Menu.docx"])
        self.assertEqual(self.app.folder_stat_vars["stacks"].get(), "1")
        self.assertEqual(self.app.folder_stat_vars["files"].get(), "3")
        self.assertTrue(self.app.folder_tree.exists("stack-0-2"))

        self.app.folder_tree.selection_set("stack-0-1")
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True) as ask:
            self.app._tidy_selected()
        self.wait()
        self.assertIn("keeps the name", ask.call_args[0][1])
        self.assertEqual((general / "Menu.docx").read_text(encoding="utf-8"), "Menu (2).docx")
        self.assertEqual(len(list((general / versions.OLDER_VERSIONS).iterdir())), 2)
        self.assertEqual(self.app.copy_stacks, [])
        self.assertIn("Tidied folders and copies", self.app.status_var.get())

    def test_settings_switches_round_trip(self) -> None:
        self.app._load_settings_form()
        self.assertTrue(self.app.s_vars["versions"].get())
        self.assertTrue(self.app.s_vars["g_titles"].get())
        self.app.s_vars["versions"].set(False)
        self.app.s_vars["g_titles"].set(False)
        raw = self.app._collect_settings_raw()
        self.assertEqual(raw["on_name_clash"], "number")
        self.assertFalse(raw["gemini"]["describe_generic_names"])


class TrayTests(AppTestCase):
    tray = True

    def test_close_hides_to_the_tray_and_quit_ends_the_app(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows notification area")
        self.assertIsNotNone(self.app.tray)
        self.assertTrue(self.app.tray.available)
        self.root.deiconify()
        with patch("smart_sorter.ui.notifier.notify"):
            self.app.close()
            self.root.update()
        self.assertTrue(self.root.winfo_exists())
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertTrue(load_state(state_path(self.config)).tray_hint_shown)

        self.app.tray.commands.put("open")
        self.app._poll_tray()
        self.assertEqual(self.root.state(), "normal")

        self.app.tray.commands.put("quit")
        self.app._poll_tray()
        with self.assertRaises(tk.TclError):
            self.root.winfo_exists()

    def test_an_installer_closing_the_tray_closes_the_app_without_asking(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows notification area")
        import ctypes

        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._set_auto_tidy(True)
        self.root.withdraw()  # hidden in the tray, as after sign-in
        ctypes.windll.user32.PostMessageW(self.app.tray._hwnd, 0x0010, 0, 0)  # WM_CLOSE from outside
        deadline = time.monotonic() + 5
        with patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked")),                 patch("smart_sorter.ui.messagebox.showinfo", side_effect=AssertionError("asked")):
            while time.monotonic() < deadline:
                try:
                    self.root.update()
                except tk.TclError:
                    break
                time.sleep(0.02)
        with self.assertRaises(tk.TclError):
            self.root.winfo_exists()
        self.assertTrue(load_state(state_path(self.config)).auto_tidy)  # back on at the next start

    def test_pause_from_the_tray_and_resume(self) -> None:
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._set_auto_tidy(True)
        self.assertTrue(self.app.auto_tidy.running)
        self.app._tray_command("pause")
        self.assertIsNone(self.app.auto_tidy)
        self.assertGreater(self.app.paused_until, time.time() + 3000)
        self.assertEqual(self.app.sidebar.auto_title, "Auto-tidy paused")
        self.assertEqual(self.app.tray_menu_state, (False, True, False))
        self.app._save_ui_state()
        self.assertTrue(load_state(state_path(self.config)).auto_tidy)  # still on for next time

        self.app.paused_until = time.time() - 1  # the hour is up
        self.app._tick()
        self.assertTrue(self.app.auto_tidy.running)
        self.assertEqual(self.app.paused_until, 0.0)

        self.app._tray_command("pause")
        with patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked")):
            self.app._tray_command("auto")  # "Resume auto-tidy" doesn't ask again
        self.assertTrue(self.app.auto_tidy.running)
        self.app._tray_command("auto")
        self.assertIsNone(self.app.auto_tidy)
        self.assertFalse(load_state(state_path(self.config)).auto_tidy)


if __name__ == "__main__":
    unittest.main()
