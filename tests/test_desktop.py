from __future__ import annotations

import json
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from smart_sorter.config import load_settings
from smart_sorter.desktop import prepare_user_config
from smart_sorter.ui import SmartSorterApp


class DesktopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.source = self.base / "original" / "config.json"
        self.source.parent.mkdir()
        self.inbox = self.source.parent / "inbox"
        self.inbox.mkdir()
        self.source.write_text(json.dumps({
            "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "state/history.jsonl",
            "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
            "gemini": {"enabled": False}, "notifications": {"enabled": False}, "rules": [],
        }), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_import_preserves_destinations_history_and_existing_config(self) -> None:
        original = load_settings(self.source)
        target = prepare_user_config(self.source, data_dir=self.base / "installed")
        imported = load_settings(target)
        self.assertEqual(imported.inbox_folders, original.inbox_folders)
        self.assertEqual(imported.locations, original.locations)
        self.assertEqual(imported.log_file, original.log_file)
        changed = json.loads(target.read_text(encoding="utf-8"))
        changed["recursive"] = True
        target.write_text(json.dumps(changed), encoding="utf-8")
        before = target.read_bytes()
        prepare_user_config(self.source, data_dir=target.parent)
        self.assertEqual(target.read_bytes(), before)

    def test_default_stores_history_in_user_data_directory(self) -> None:
        target = prepare_user_config(data_dir=self.base / "installed")
        settings = load_settings(target)
        self.assertEqual(settings.log_file, target.parent / "history.jsonl")
        self.assertFalse(settings.gemini.enabled)

    def test_preview_move_undo_and_invalidation(self) -> None:
        root = tk.Tk()
        root.withdraw()
        app = SmartSorterApp(root, self.source)
        self.addCleanup(root.destroy)
        source = self.inbox / "hello.txt"
        source.write_text("A little note", encoding="utf-8")

        def wait_for_task() -> None:
            deadline = time.monotonic() + 10
            while app.busy and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertFalse(app.busy)
            root.update()

        app.preview()
        wait_for_task()
        self.assertTrue(source.exists(), "Preview must not move files")
        self.assertEqual(len(app.preview_moves), 1)
        self.assertEqual(app.tree.item("move-0", "values")[0], "hello.txt")
        app.extensions_var.set("txt")
        self.assertEqual(app.preview_moves, [])
        self.assertEqual(str(app.apply_button["state"]), "disabled")
        app.preview()
        wait_for_task()
        destination = app.preview_moves[0].destination
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            app.apply_selected()
        wait_for_task()
        self.assertFalse(source.exists())
        self.assertTrue(destination.exists())
        self.assertEqual(len(app.history.get_children()), 1)
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            app.undo_last_batch()
        wait_for_task()
        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

    def test_close_waits_for_running_work(self) -> None:
        root = tk.Tk()
        root.withdraw()
        app = SmartSorterApp(root, self.source)
        app.busy = True
        with patch("smart_sorter.ui.messagebox.showinfo") as info:
            app.close()
        self.assertTrue(root.winfo_exists())
        info.assert_called_once()
        app.busy = False
        app.close()


if __name__ == "__main__":
    unittest.main()
