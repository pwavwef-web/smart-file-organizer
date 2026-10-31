from __future__ import annotations

import csv
import json
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from smart_sorter.config import load_settings
from smart_sorter.models import Classification, PlannedMove
from smart_sorter.ui import (
    ALL_CATEGORIES,
    VIEW_DUPLICATES,
    VIEW_LOW,
    SmartSorterApp,
    matches_filters,
    shorten_path,
)
from smart_sorter.ui_state import UIState, load_state, save_state, state_path
from smart_sorter.watcher import TidyRound


class FilterHelperTests(unittest.TestCase):
    def _move(self, name: str, category: str, confidence: float = 0.9, note: str = "") -> PlannedMove:
        return PlannedMove(Path(f"C:/in/{name}"), Path(f"C:/out/{category}/{name}"),
                           Classification(category, "{Documents}", confidence, "because", "unit"), note=note)

    def test_matches_filters_search_category_and_views(self) -> None:
        move = self._move("tax return.pdf", "PDFs")
        self.assertTrue(matches_filters(move, query="tax pdfs"))
        self.assertFalse(matches_filters(move, query="invoice"))
        self.assertTrue(matches_filters(move, category=ALL_CATEGORIES))
        self.assertFalse(matches_filters(move, category="Images"))
        self.assertFalse(matches_filters(move, view=VIEW_LOW))
        self.assertTrue(matches_filters(self._move("x.bin", "Other", 0.4), view=VIEW_LOW))
        self.assertTrue(matches_filters(self._move("d.txt", "Documents", note="duplicate -> Duplicates"),
                                        view=VIEW_DUPLICATES))

    def test_shorten_path_keeps_both_ends(self) -> None:
        value = "C:\\" + "very-long-folder\\" * 10 + "file.txt"
        short = shorten_path(value, 40)
        self.assertEqual(len(short), 40)
        self.assertTrue(short.startswith("C:\\very"))
        self.assertTrue(short.endswith("file.txt"))
        self.assertEqual(shorten_path("C:\\a.txt"), "C:\\a.txt")

    def test_ui_state_round_trip_and_bad_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = state_path(Path(temp) / "config.json")
            state = UIState(theme="dark", welcomed=True)
            for index in range(12):
                state.remember_folder(f"C:/folder{index}")
            state.remember_folder("c:/FOLDER11")
            save_state(path, state)
            loaded = load_state(path)
            self.assertEqual(loaded.theme, "dark")
            self.assertTrue(loaded.welcomed)
            self.assertEqual(loaded.recent_folders[0], "c:/FOLDER11")
            self.assertEqual(len(loaded.recent_folders), 8)
            path.write_text(json.dumps({"theme": 5, "welcomed": "yes", "page": "rules"}), encoding="utf-8")
            loaded = load_state(path)
            self.assertEqual((loaded.theme, loaded.welcomed, loaded.page), ("light", False, "rules"))
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(load_state(path), UIState())


class UIFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps({
            "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "history.jsonl",
            "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
            "minimum_age_seconds": 0, "gemini": {"enabled": False}, "notifications": {"enabled": False},
            "rules": [{"name": "Invoices", "destination": "{Documents}\\Invoices", "keywords": ["invoice"],
                       "extensions": [], "priority": 80}],
        }), encoding="utf-8")
        for name, text in (("a-notes.txt", "notes"), ("b-invoice.txt", "invoice amount due"),
                           ("c-data.json", "{}"), ("d-sheet.csv", "a,b")):
            (self.inbox / name).write_text(text, encoding="utf-8")
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config)

    def tearDown(self) -> None:
        try:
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

    def preview(self) -> None:
        self.app.preview()
        self.wait()

    def names(self) -> list[str]:
        return [self.app.tree.item(iid, "values")[0] for iid in self.app.tree.get_children()]

    def test_search_category_filter_and_sorting(self) -> None:
        self.preview()
        self.assertEqual(len(self.names()), 4)
        self.app.search_var.set("invoice")
        self.app._render_plan()
        self.assertEqual(self.names(), ["b-invoice.txt"])
        self.app.search_var.set("")
        self.app.category_filter_var.set("Data")
        self.assertEqual(self.names(), ["c-data.json"])
        self.app.category_filter_var.set(ALL_CATEGORIES)
        self.app._sort_by("file")
        self.assertEqual(self.names(), sorted(self.names(), key=str.casefold))
        self.app._sort_by("file")
        self.assertEqual(self.names(), sorted(self.names(), key=str.casefold, reverse=True))
        self.assertIn("▼", self.app.tree.heading("file", "text"))

    def test_remove_rows_and_change_category(self) -> None:
        self.preview()
        first = self.app.tree.get_children()[0]
        self.app.tree.selection_set(first)
        self.app.remove_selected_rows()
        self.assertEqual(len(self.app.preview_moves), 3)
        target = next(iid for iid in self.app.tree.get_children()
                      if self.app.moves_by_iid[iid].source.name == "d-sheet.csv")
        self.app.tree.selection_set(target)

        class Picked:
            def __init__(self, *args: object, **kwargs: object) -> None:
                self.result = "Invoices"

        with patch("smart_sorter.ui.CategoryDialog", Picked):
            self.app.change_category()
        move = self.app.moves_by_iid[target]
        self.assertEqual(move.classification.category, "Invoices")
        self.assertEqual(move.classification.source, "manual")
        self.assertIn("Invoices", str(move.destination))

    def test_organize_marks_rows_moved_and_keeps_the_rest(self) -> None:
        self.preview()
        rows = self.app.tree.get_children()
        self.app.tree.selection_set(rows[:2])
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True) as ask:
            self.app.apply_selected()
        self.wait()
        self.assertIn("Organize 2 files", ask.call_args.args[1])
        states = sorted(self.app.row_state.values())
        self.assertEqual(states, ["moved", "moved", "pending", "pending"])
        self.assertEqual(len(self.app.preview_moves), 2)
        self.assertEqual(len(self.app.history.get_children()), 1)
        self.assertIsNotNone(self.app.toast.frame)

    def test_failed_move_is_reported_on_its_row(self) -> None:
        self.preview()
        locked = self.inbox / "a-notes.txt"
        real_move = __import__("shutil").move

        def fussy(source: str, destination: str) -> str:
            if Path(source) == locked:
                raise PermissionError(13, "The file is in use")
            return real_move(source, destination)

        self.app._select_all()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True), \
                patch("smart_sorter.organizer.shutil.move", fussy), \
                patch("smart_sorter.ui.messagebox.showwarning") as warn:
            self.app.apply_selected()
            self.wait()
        warn.assert_called_once()
        failed = [iid for iid, state in self.app.row_state.items() if state == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("in use", self.app.row_error[failed[0]])
        self.assertTrue(locked.exists())

    def test_undo_specific_older_batch_from_activity(self) -> None:
        self.preview()
        rows = list(self.app.tree.get_children())
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.tree.selection_set(rows[0])
            self.app.apply_selected()
            self.wait()
            self.app.tree.selection_set(rows[1])
            self.app.apply_selected()
            self.wait()
        self.assertEqual(len(self.app.history.get_children()), 2)
        older = self.app.history.get_children()[-1]
        self.app.history.selection_set(older)
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._undo_selected_batch()
        self.wait()
        statuses = [self.app.history.item(iid, "values")[3] for iid in self.app.history.get_children()]
        self.assertEqual(statuses, ["Kept", "Undone"])

    def test_ignore_kind_updates_config_and_plan(self) -> None:
        self.preview()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.ignore_kind(extension=".json")
        raw = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertIn(".json", raw["ignored_extensions"])
        self.assertIn(".part", raw["ignored_extensions"])  # defaults kept
        self.assertNotIn("c-data.json", self.names())
        self.assertTrue((self.base / "config.json.bak").exists())

    def test_settings_form_saves_and_reloads(self) -> None:
        self.app.s_vars["interval"].set("42")
        self.app.s_vars["cleanup"].set(True)
        self.assertTrue(self.app.settings_dirty)
        self.app.save_settings()
        settings = load_settings(self.config)
        self.assertEqual(settings.scan_interval_seconds, 42)
        self.assertTrue(settings.cleanup_empty_folders)
        self.assertFalse(self.app.settings_dirty)
        self.app.s_vars["interval"].set("soon")
        with patch("smart_sorter.ui.messagebox.showerror") as error:
            self.app.save_settings()
        error.assert_called_once()
        self.assertEqual(load_settings(self.config).scan_interval_seconds, 42)

    def test_add_and_delete_rule(self) -> None:
        new_rule = {"name": "Notes", "destination": "{Documents}\\Notes", "keywords": ["notes"],
                    "extensions": ["txt"], "priority": 90}
        with patch.object(SmartSorterApp, "_rule_dialog", return_value=new_rule):
            self.app.add_rule()
        names = [rule["name"] for rule in json.loads(self.config.read_text(encoding="utf-8"))["rules"]]
        self.assertEqual(names, ["Invoices", "Notes"])
        self.assertEqual(len(self.app.rules_tree.get_children()), 2)
        self.app.rules_tree.selection_set("rule-1")
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app.delete_rule()
        names = [rule["name"] for rule in json.loads(self.config.read_text(encoding="utf-8"))["rules"]]
        self.assertEqual(names, ["Invoices"])

    def test_export_plan_writes_csv(self) -> None:
        self.preview()
        target = self.base / "plan.csv"
        with patch("smart_sorter.ui.filedialog.asksaveasfilename", return_value=str(target)):
            self.app.export_plan()
        with target.open(encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["status"] for row in rows}, {"pending"})

    def test_auto_tidy_round_updates_history_and_toast(self) -> None:
        self.app._set_auto_tidy(True, confirm=False)
        try:
            self.assertTrue(self.app.auto_tidy is not None and self.app.auto_tidy.running)
            deadline = time.monotonic() + 10
            while any(self.inbox.iterdir()) and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.05)
            for _ in range(5):
                self.app._tick()
                self.root.update()
        finally:
            self.app._set_auto_tidy(False)
        self.assertFalse(any(self.inbox.iterdir()))
        self.assertEqual(len(self.app.history.get_children()), 1)
        self.assertTrue(self.app.last_auto_round.startswith("Last sorted 4 file(s)"))
        self.app._handle_auto_round(TidyRound(batch_id=None, error="disk full"))
        self.assertIn("disk full", self.app.status_var.get())

    def test_theme_switch_and_state_saved_on_close(self) -> None:
        self.app.set_theme("dark")
        self.assertEqual(self.app.colors["bg"], "#1b211f")
        self.app._show_page("insights")
        self.app.close()
        state = load_state(state_path(self.config.resolve()))
        self.assertEqual((state.theme, state.page), ("dark", "insights"))

    def test_open_folder_request_previews_that_folder(self) -> None:
        other = self.base / "elsewhere"
        other.mkdir()
        (other / "photo.png").write_bytes(b"\x89PNG")
        self.app.open_folder_request(str(other))
        self.wait()
        self.assertEqual(self.names(), ["photo.png"])
        self.assertIn(str(other), self.app.ui_state.recent_folders)


if __name__ == "__main__":
    unittest.main()
