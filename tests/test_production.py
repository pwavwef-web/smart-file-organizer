"""Hardening for everyday use: logging, recovery from damaged files, loops that survive errors."""
from __future__ import annotations

import json
import logging
import sys
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path

from smart_sorter import applog
from smart_sorter.config import load_settings
from smart_sorter.desktop import prepare_user_config, repair_user_config
from smart_sorter.organizer import Organizer
from smart_sorter.ui import SmartSorterApp
from smart_sorter.watcher import TidyRound


def write_config(path: Path, **overrides: object) -> None:
    raw = {
        "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "state/history.jsonl",
        "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
        "gemini": {"enabled": False}, "notifications": {"enabled": False}, "rules": [],
    }
    raw.update(overrides)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw), encoding="utf-8")


class AppLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        saved = (sys.excepthook, threading.excepthook, sys.stdout, sys.stderr)

        def restore() -> None:
            applog.shutdown()
            sys.excepthook, threading.excepthook, sys.stdout, sys.stderr = saved
            logging.captureWarnings(False)
            self.temp.cleanup()

        self.addCleanup(restore)

    def test_setup_writes_start_line_and_thread_errors(self) -> None:
        path = applog.setup(self.data, version="9.9.9")
        self.assertEqual(path, self.data / "logs" / "app.log")

        def boom() -> None:
            raise RuntimeError("worker exploded")

        worker = threading.Thread(target=boom, name="test-worker")
        worker.start()
        worker.join()
        applog.shutdown()
        text = path.read_text(encoding="utf-8")
        self.assertIn("Smart File Organizer 9.9.9 starting", text)
        self.assertIn("Unhandled error in thread test-worker", text)
        self.assertIn("RuntimeError: worker exploded", text)

    def test_missing_console_streams_go_to_the_log(self) -> None:
        sys.stdout = None  # what a windowed exe gets
        sys.stderr = None
        path = applog.setup(self.data, version="1")
        print("a stray print", file=sys.stderr)
        applog.shutdown()
        self.assertIn("a stray print", path.read_text(encoding="utf-8"))

    def test_setup_twice_adds_one_handler(self) -> None:
        before = len(logging.getLogger().handlers)
        applog.setup(self.data, version="1")
        applog.setup(self.data, version="1")
        self.assertEqual(len(logging.getLogger().handlers), before + 1)


class RepairConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / "installed"
        self.target = self.data / "config.json"

    def broken_copies(self) -> list[Path]:
        return sorted(self.data.glob("config.broken-*.json"))

    def test_settings_saved_with_a_byte_order_mark_load(self) -> None:
        write_config(self.target, recursive=True)
        self.target.write_bytes(b"\xef\xbb\xbf" + self.target.read_bytes())  # Notepad / PowerShell 5 style
        self.assertTrue(load_settings(self.target).recursive)
        self.assertIsNone(repair_user_config(self.target))
        self.assertEqual(self.broken_copies(), [])
        from smart_sorter import config_store
        self.assertFalse(config_store.update(self.target, {"recursive": False}).recursive)

    def test_good_settings_are_left_alone(self) -> None:
        write_config(self.target)
        before = self.target.read_bytes()
        self.assertIsNone(repair_user_config(self.target))
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(self.broken_copies(), [])

    def test_broken_file_comes_back_from_backup(self) -> None:
        write_config(self.target.with_name("config.json.bak"), recursive=True)
        self.target.write_text('{"inbox_folders": ["inbox"], "library_ro', encoding="utf-8")  # torn write
        with self.assertLogs("smart_sorter.desktop", level="WARNING"):
            notice = repair_user_config(self.target)
        self.assertIn("last good copy", notice or "")
        self.assertTrue(load_settings(self.target).recursive)
        kept = self.broken_copies()
        self.assertEqual(len(kept), 1)
        self.assertIn("library_ro", kept[0].read_text(encoding="utf-8"))

    def test_without_backup_defaults_keep_the_history_file(self) -> None:
        history = Path(self.temp.name) / "elsewhere" / "history.jsonl"
        write_config(self.target, log_file=str(history), library_root=5)  # parses, but makes no sense
        with self.assertLogs("smart_sorter.desktop", level="WARNING"):
            notice = repair_user_config(self.target)
        self.assertIn("default settings and kept your history", notice or "")
        settings = load_settings(self.target)
        self.assertEqual(settings.log_file, history.resolve())
        self.assertEqual(len(self.broken_copies()), 1)

    def test_without_backup_or_history_uses_plain_defaults(self) -> None:
        self.data.mkdir(parents=True)
        self.target.write_text("not json at all", encoding="utf-8")
        with self.assertLogs("smart_sorter.desktop", level="WARNING"):
            notice = repair_user_config(self.target)
        self.assertIn("default settings", notice or "")
        self.assertEqual(load_settings(self.target).log_file, self.data / "history.jsonl")

    def test_prepare_still_raises_so_main_can_repair(self) -> None:
        self.data.mkdir(parents=True)
        self.target.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            prepare_user_config(data_dir=self.data)


class HistoryLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        config = Path(self.temp.name) / "config.json"
        write_config(config)
        self.organizer = Organizer(load_settings(config))
        self.log = self.organizer.settings.log_file
        self.log.parent.mkdir(parents=True)

    def test_record_after_a_torn_line_is_kept(self) -> None:
        self.log.write_bytes(b'{"event": "move", "operation_id": "a"}\r\n{"event": "mo')  # power cut mid-write
        self.organizer.append_record({"event": "recycle", "operation_id": "b"})
        ids = [record.get("operation_id") for record in self.organizer.records()]
        self.assertEqual(ids, ["a", "b"])

    def test_damaged_lines_are_skipped_not_fatal(self) -> None:
        self.log.write_bytes(b'{"event": "move", "operation_id": "a"}\n'
                             b'\xff\xfe garbage \x80\n'
                             b'[1, 2, 3]\n"just a string"\n\n'
                             b'{"event": "move", "operation_id": "b"}\n')
        ids = [record.get("operation_id") for record in self.organizer.records()]
        self.assertEqual(ids, ["a", "b"])
        self.assertEqual(len(self.organizer.history()), 1)

    def test_clean_file_gets_no_blank_lines(self) -> None:
        self.organizer.append_record({"event": "recycle", "operation_id": "a"})
        self.organizer.append_record({"event": "recycle", "operation_id": "b"})
        lines = self.log.read_bytes().splitlines()
        self.assertEqual(len(lines), 2)


class WindowResilienceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        config = Path(self.temp.name) / "config.json"
        write_config(config)
        (config.parent / "inbox").mkdir()
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.app = SmartSorterApp(self.root, config)

    def test_tick_keeps_running_after_an_error(self) -> None:
        def broken(result: TidyRound) -> None:
            raise RuntimeError("bad round")

        self.app._handle_auto_round = broken  # type: ignore[method-assign]
        self.app.auto_queue.put(TidyRound(batch_id=None, error="x"))
        before = self.app.tick_id
        with self.assertRaises(RuntimeError):
            self.app._tick()
        self.assertIsNotNone(self.app.tick_id)
        self.assertNotEqual(self.app.tick_id, before)

    def test_callback_errors_are_logged_and_shown_once(self) -> None:
        error = RuntimeError("button broke")
        with self.assertLogs("smart_sorter.ui", level="ERROR") as logs:
            self.app._report_callback_exception(RuntimeError, error, None)
            self.app.status_var.set("Ready")
            self.app._report_callback_exception(RuntimeError, error, None)
        self.assertEqual(len(logs.records), 2)
        self.assertEqual(self.app.status_var.get(), "Ready")  # the second one within 30 s stays quiet
        self.app.last_error_notice = 0.0
        with self.assertLogs("smart_sorter.ui", level="ERROR"):
            self.app._report_callback_exception(RuntimeError, error, None)
        self.assertIn("app log", self.app.status_var.get())

    def test_about_points_at_the_log_folder(self) -> None:
        targets = self.app._about_targets()
        self.assertEqual(targets["App log"], self.app.config_path.parent / "logs")


if __name__ == "__main__":
    unittest.main()
