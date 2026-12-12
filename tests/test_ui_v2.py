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
from smart_sorter.tray import TrayIcon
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

    def test_ai_service_round_trip(self) -> None:
        from smart_sorter.ui import AI_CHOICES

        self.app._load_settings_form()
        self.assertEqual(self.app.s_vars["ai"].get(), AI_CHOICES["gemini"])
        self.assertEqual(self.app.s_vars["claude_model"].get(), "claude-opus-5-5")
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "set"}):
            self.app.s_vars["ai"].set(AI_CHOICES["claude"])
            self.assertIn("No ANTHROPIC_API_KEY", self.app.gemini_key_label.cget("text"))
            self.app.s_vars["ai"].set(AI_CHOICES["gemini"])
            self.assertIn("✓", self.app.gemini_key_label.cget("text"))
        self.app.s_vars["ai"].set(AI_CHOICES["claude"])
        self.app.s_vars["claude_model"].set("  claude-haiku-5-5 ")
        self.assertTrue(self.app.settings_dirty)
        raw = self.app._collect_settings_raw()
        self.assertEqual(raw["ai_provider"], "claude")
        self.assertEqual(raw["claude"]["model"], "claude-haiku-5-5")
        self.config.write_text(json.dumps(raw), encoding="utf-8")
        settings = load_settings(self.config)
        self.assertEqual((settings.ai_provider, settings.claude.model), ("claude", "claude-haiku-5-5"))
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "set"}):
            self.assertEqual(self.app._gemini_state(settings), "Claude: off · sorting uses your rules and file types")
        self.app.s_vars["claude_model"].set("")
        self.assertEqual(self.app._collect_settings_raw()["claude"]["model"], "claude-opus-5-5")


class BatchCopyTests(AppTestCase):
    """The Copy button beside each path in Batch details. The real clipboard is left alone."""

    def open_batch(self, records: list[dict], kind: str = "move"):
        from smart_sorter.ui_dialogs import BatchDialog

        self.root.geometry("900x600+-4000+-4000")  # shown, so the rows get a place, but off screen
        self.root.deiconify()
        dialog = BatchDialog(self.root, self.app.colors, batch={"batch_id": "b", "kind": kind, "timestamp": ""},
                             records=records, on_open=lambda path: None, on_reveal=lambda path: None,
                             on_undo=lambda batch_id: None)
        self.settle(lambda: dialog.button_rows)
        self.copied: list[str] = []
        for name, stand_in in (("clipboard_clear", lambda: self.copied.clear()),
                               ("clipboard_append", self.copied.append)):
            patcher = patch.object(dialog, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        return dialog

    def settle(self, condition) -> None:
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.root.update()
        self.assertTrue(condition(), "timed out")

    def moved(self, name: str, **extra) -> dict:
        return {"source": str(self.inbox / name), "destination": str(self.base / "sorted" / "Music" / name),
                "category": "Audio", **extra}

    def test_each_row_copies_its_whole_file_path(self) -> None:
        records = [self.moved("Ko Ye Tε_ Greetings in Kasem.wav"), self.moved("back.wav", undone=True)]
        dialog = self.open_batch(records)
        self.assertEqual(dialog.button_rows, ["0", "1"])
        dialog.copy_buttons[0].invoke()
        self.assertEqual(self.copied, [records[0]["destination"]])
        dialog.copy_buttons[1].invoke()
        self.assertEqual(self.copied, [records[1]["source"]])  # put back, so it's where it came from
        self.settle(lambda: dialog.copy_buttons[1].cget("text") == "Copied")
        self.assertEqual(dialog.copy_buttons[0].cget("text"), "Copy")
        dialog.after_cancel(dialog.copied_job)  # stands in for the timer running out
        dialog._copied_over()
        self.settle(lambda: dialog.copy_buttons[1].cget("text") == "Copy")
        dialog.tree.selection_set("0")  # a selected row's button is drawn for that row's colour
        self.settle(lambda: dialog.copy_buttons[0].cget("style") == "Selected.Small.TButton")
        self.assertEqual(dialog.copy_buttons[1].cget("style"), "Small.TButton")

    def test_the_button_sits_right_beside_a_short_path(self) -> None:
        dialog = self.open_batch([{"source": r"C:\in\a.wav", "destination": r"C:\Music\a.wav", "category": "Audio"}])
        tree = dialog.tree
        path_x, _, path_width, _ = tree.bbox("0", "folder")
        self.assertLessEqual(path_x + path_width, int(dialog.copy_buttons[0].place_info()["x"]))
        self.assertLess(path_width, int(350 * dialog.scale))
        self.assertLessEqual(int(dialog.copy_buttons[0].place_info()["x"]), path_x + path_width + int(4 * dialog.scale))

    def test_recycled_rows_and_removed_folders_copy_where_they_were(self) -> None:
        dialog = self.open_batch([self.moved("gone.pdf", event="recycle")], kind="recycle")
        self.assertEqual(dialog._full_path("0"), str(self.inbox / "gone.pdf"))
        dialog.destroy()
        folders = [str(self.base / "one"), str(self.base / "two")]
        dialog = self.open_batch([{"event": "clean", "category": "Empty folders", "files": 2, "source": str(self.base),
                                   "destination": "Removed", "folders": folders}], kind="clean")
        self.assertEqual(dialog._full_path("0-1"), folders[1])
        self.assertEqual(dialog._full_path("0"), str(self.base))

    def test_the_buttons_follow_the_rows_when_the_list_scrolls(self) -> None:
        records = [self.moved(f"song {number}.wav") for number in range(60)]
        dialog = self.open_batch(records)
        self.assertLess(len(dialog.button_rows), 60)
        dialog.copy_buttons[0].event_generate("<MouseWheel>", delta=-120)  # the wheel still scrolls over a button
        self.settle(lambda: dialog.button_rows[0] != "0")
        dialog.tree.yview_moveto(1.0)
        self.settle(lambda: dialog.button_rows[-1] == "59")
        self.assertEqual(len([button for button in dialog.copy_buttons if button.winfo_manager()]),
                         len(dialog.button_rows))
        first = dialog.button_rows[0]
        inset = int(2 * dialog.scale)
        self.assertEqual(int(dialog.copy_buttons[0].place_info()["y"]), dialog.tree.bbox(first, "copy")[1] + inset)
        dialog.copy_buttons[0].invoke()
        self.assertEqual(self.copied, [records[int(first)]["destination"]])

    def test_closing_while_it_says_copied_leaves_no_timer(self) -> None:
        dialog = self.open_batch([self.moved("a.wav")])
        dialog.copy_buttons[0].invoke()
        job = dialog.copied_job
        self.assertIsNotNone(job)
        dialog.destroy()
        self.root.update()
        self.assertNotIn(job, self.root.tk.splitlist(self.root.tk.call("after", "info")))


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
        self.assertEqual(self.app.tray_menu_state, (False, True, False, False, False))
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


class SlowTaskbarTests(AppTestCase):
    """Right after sign-in the taskbar can refuse the icon for a while. On 18 Nov 2026 one
    refusal left the app without a tray until it was restarted, so closing it offered to quit."""
    tray = True

    def setUp(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows notification area")
        self.taskbar_ready = False
        real_add = TrayIcon._shell_add

        def add(shell32: object, data: object) -> bool:
            return real_add(shell32, data) if self.taskbar_ready else False

        for patcher in (patch.object(TrayIcon, "_shell_add", side_effect=add),
                        patch.object(TrayIcon, "retry_first_ms", 40), patch.object(TrayIcon, "retry_max_ms", 160),
                        patch("smart_sorter.ui.notifier.notify")):
            patcher.start()
            self.addCleanup(patcher.stop)
        super().setUp()

    def pump_until(self, done) -> None:
        deadline = time.monotonic() + 5
        while not done() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.02)
        self.assertTrue(done())

    def test_closing_waits_on_the_taskbar_then_moves_to_the_tray(self) -> None:
        self.assertIsNotNone(self.app.tray)
        self.assertTrue(self.app.tray.running)
        self.assertFalse(self.app.tray.available)
        self.root.deiconify()
        with patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked to quit")):
            self.app.close()
        self.root.update()
        self.assertEqual(self.root.state(), "iconic")  # still running, from the taskbar

        self.taskbar_ready = True
        self.pump_until(lambda: self.root.state() == "withdrawn")
        self.assertTrue(self.app.tray.available)
        self.assertGreater(self.app.tray.tries, 1)
        self.assertFalse(self.app.hide_when_tray_ready)

        self.app.tray.commands.put("open")
        self.app._poll_tray()
        self.assertEqual(self.root.state(), "normal")

    def test_sign_in_start_moves_to_the_tray_once_the_icon_shows(self) -> None:
        self.root.deiconify()
        self.app._hide_at_sign_in()
        self.root.update()
        self.assertEqual(self.root.state(), "iconic")
        self.taskbar_ready = True
        self.pump_until(lambda: self.root.state() == "withdrawn")

    def test_a_window_opened_meanwhile_stays_open(self) -> None:
        self.root.deiconify()
        self.app.close()
        self.root.update()
        self.app._bring_to_front()
        self.root.update()
        self.taskbar_ready = True
        self.pump_until(lambda: self.app.tray.available)
        self.root.update()
        self.root.after(300)
        self.root.update()
        self.assertEqual(self.root.state(), "normal")


if __name__ == "__main__":
    unittest.main()
