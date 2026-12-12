from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from smart_sorter import cli, config_store
from smart_sorter.config import load_settings
from smart_sorter.formatting import (
    age_to_seconds,
    batch_status,
    confirm_text,
    format_size,
    plan_breakdown,
    relative_time,
)
from smart_sorter.insights import summarize
from smart_sorter.models import Classification, PlannedMove
from smart_sorter.organizer import Organizer, ScanCancelled
from smart_sorter.watcher import AutoTidy, fresh_files
from smart_sorter.winshell import nearest_existing, take_handoff, write_handoff


_REAL_MOVE = shutil.move


def _move_failing_for(name: str, message: str = "Access is denied"):
    """A shutil.move stand-in that refuses one file name and moves the rest."""

    def fake(src, dst, *args, **kwargs):
        if Path(src).name == name:
            raise PermissionError(13, message, str(src))
        return _REAL_MOVE(src, dst, *args, **kwargs)

    return fake


class _TempTree(unittest.TestCase):
    """Same layout as test_organizer: every root redirected into a temp dir."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.inbox = self.root / "inbox"
        self.library = self.root / "library"
        self.roots = self.root / "roots"
        self.inbox.mkdir()
        self.locations = {
            "Documents": str(self.library / "Documents"),
            "Pictures": str(self.roots / "Pictures"),
            "Videos": str(self.roots / "Videos"),
            "Music": str(self.roots / "Music"),
        }
        self.config = {
            "inbox_folders": [str(self.inbox)],
            "library_root": str(self.library),
            "locations": self.locations,
            "log_file": str(self.root / "history.jsonl"),
            "gemini": {"enabled": False},
            "notifications": {"enabled": False},
            "rules": [
                {
                    "name": "CVs",
                    "destination": "Documents\\Career\\CVs",
                    "keywords": ["curriculum vitae", "work experience"],
                    "extensions": [".txt"],
                    "priority": 100,
                },
                {
                    "name": "Indigen World",
                    "destination": "{Pictures}\\Projects\\Indigen World",
                    "keywords": ["indigen world"],
                    "extensions": [],
                    "priority": 90,
                },
            ],
        }
        self.config_path = self.root / "config.json"
        self.organizer = Organizer(self._settings(self.config))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _settings(self, config: dict, name: str = "config.json"):
        path = self.root / name
        path.write_text(json.dumps(config), encoding="utf-8")
        return load_settings(path)

    def _make(self, name: str, text: str = "ordinary notes") -> Path:
        path = self.inbox / name
        path.write_text(text, encoding="utf-8")
        return path

    @property
    def general(self) -> Path:
        return (self.library / "Documents" / "General").resolve()


class OrganizerEngineTests(_TempTree):
    def test_plan_reports_progress_per_file_and_a_final_call(self) -> None:
        files = [self._make(f"note{index}.txt") for index in range(3)]
        calls: list[tuple[int, int, Path]] = []
        moves = self.organizer.plan(files, on_progress=lambda i, t, p: calls.append((i, t, p)))
        self.assertEqual(len(moves), 3)
        self.assertEqual(
            calls,
            [(0, 3, files[0]), (1, 3, files[1]), (2, 3, files[2]), (3, 3, files[2])],
        )
        calls.clear()
        self.assertEqual(self.organizer.plan([], on_progress=lambda i, t, p: calls.append((i, t, p))), [])
        self.assertEqual(calls, [])

    def test_plan_raises_scan_cancelled_when_asked_to_stop(self) -> None:
        files = [self._make(f"note{index}.txt") for index in range(4)]
        seen: list[int] = []
        with self.assertRaises(ScanCancelled):
            self.organizer.plan(
                files,
                on_progress=lambda i, t, p: seen.append(i),
                should_cancel=lambda: len(seen) >= 2,
            )
        self.assertEqual(seen, [0, 1])  # stopped before the third file, no final call
        seen.clear()
        with self.assertRaises(ScanCancelled):
            self.organizer.plan(files, on_progress=lambda i, t, p: seen.append(i), should_cancel=lambda: True)
        self.assertEqual(seen, [])
        self.assertTrue(all(path.exists() for path in files))

    def test_categories_lists_rules_first_without_duplicates(self) -> None:
        categories = self.organizer.categories()
        self.assertEqual(categories[:2], ["CVs", "Indigen World"])
        for name in ("Screenshots", "Documents", "Video", "Other"):
            self.assertIn(name, categories)
        self.assertEqual(len(categories), len(set(categories)))

        shadow = {**self.config, "rules": [{"name": "Video", "destination": "{Videos}\\Clips", "keywords": ["clip"]}]}
        shadowed = Organizer(self._settings(shadow, "shadow.json")).categories()
        self.assertEqual(shadowed[0], "Video")
        self.assertEqual(shadowed.count("Video"), 1)

    def test_retarget_uses_manual_category_without_moving(self) -> None:
        note = self._make("memo.txt")
        move = self.organizer.plan([note])[0]
        self.assertEqual(move.classification.category, "Documents")

        changed = self.organizer.retarget(move, "PDFs")
        self.assertEqual(changed.source, move.source)
        self.assertEqual(changed.classification.category, "PDFs")
        self.assertEqual(changed.classification.confidence, 1.0)
        self.assertEqual(changed.classification.source, "manual")
        self.assertEqual(changed.destination, (self.library / "Documents" / "PDFs" / "memo.txt").resolve())
        self.assertTrue(note.exists())

        again = self.organizer.retarget(move, "PDFs", reserved={changed.destination})
        self.assertEqual(again.destination.name, "memo (planned).txt")

    def test_retarget_to_custom_rule_category(self) -> None:
        clip = self.inbox / "clip.mp4"
        clip.write_bytes(b"video")
        move = self.organizer.plan([clip])[0]
        self.assertEqual(move.classification.category, "Video")
        changed = self.organizer.retarget(move, "CVs")
        self.assertEqual(changed.classification.category, "CVs")
        self.assertEqual(
            changed.destination.parent, (self.library / "Documents" / "Career" / "CVs").resolve()
        )

    def test_retarget_rejects_unknown_and_same_folder_categories(self) -> None:
        move = self.organizer.plan([self._make("memo.txt")])[0]
        with self.assertRaises(ValueError):
            self.organizer.retarget(move, "Not A Category")

        self.general.mkdir(parents=True)
        resident = self.general / "kept.txt"
        resident.write_text("already sorted", encoding="utf-8")
        in_place = self.organizer.explain(resident)
        with self.assertRaises(ValueError):
            self.organizer.retarget(in_place, "Documents")

    def test_explain_marks_files_already_in_place(self) -> None:
        self.general.mkdir(parents=True)
        resident = self.general / "memo.txt"
        resident.write_text("just a memo", encoding="utf-8")
        info = self.organizer.explain(resident)
        self.assertEqual(info.note, "already in place")
        self.assertEqual(info.classification.category, "Documents")
        self.assertEqual(info.destination.parent, resident.resolve().parent)

        fresh = self._make("todo.txt")
        info = self.organizer.explain(fresh)
        self.assertEqual(info.note, "")
        self.assertEqual(info.destination, self.general / "todo.txt")
        self.assertTrue(fresh.exists())  # explaining never moves anything

    def test_apply_keeps_going_when_one_file_cannot_move(self) -> None:
        files = [self._make(name, f"content of {name}") for name in ("a.txt", "b.txt", "c.txt")]
        moves = self.organizer.plan(files)
        progress: list[tuple[int, int]] = []
        with patch("smart_sorter.organizer.shutil.move", side_effect=_move_failing_for("b.txt")):
            batch_id, results = self.organizer.apply(moves, on_progress=lambda i, t, p: progress.append((i, t)))

        self.assertEqual(progress, [(0, 3), (1, 3), (2, 3)])
        self.assertEqual(sorted(item.source.name for item in results), ["a.txt", "c.txt"])
        self.assertEqual(len(self.organizer.last_failures), 1)
        failed, reason = self.organizer.last_failures[0]
        self.assertEqual(failed.source.name, "b.txt")
        self.assertEqual(reason, "Access is denied")

        self.assertEqual(files[1].read_text(encoding="utf-8"), "content of b.txt")  # untouched
        self.assertFalse((self.general / "b.txt").exists())
        self.assertFalse(files[0].exists())
        self.assertFalse(files[2].exists())
        self.assertTrue((self.general / "a.txt").exists())
        self.assertTrue((self.general / "c.txt").exists())
        self.assertEqual(len(self.organizer.batch_records(batch_id)), 2)

    def test_undo_batch_restores_an_older_batch_only(self) -> None:
        alpha = self._make("alpha.txt", "alpha")
        batch_a, _ = self.organizer.apply(self.organizer.plan([alpha]))
        beta = self._make("beta.txt", "beta")
        batch_b, results_b = self.organizer.apply(self.organizer.plan([beta]))

        returned, restored, warnings = self.organizer.undo_batch(batch_a)
        self.assertEqual((returned, restored, warnings), (batch_a, 1, []))
        self.assertTrue(alpha.exists())
        self.assertFalse(beta.exists())
        self.assertTrue(results_b[0].destination.exists())  # newer batch stays sorted

        self.assertTrue(all(record["undone"] for record in self.organizer.batch_records(batch_a)))
        self.assertFalse(any(record["undone"] for record in self.organizer.batch_records(batch_b)))
        self.assertEqual(self.organizer.batch_records("no-such-batch"), [])

        self.assertEqual(self.organizer.undo_batch(batch_a), (None, 0, []))  # already undone
        self.assertEqual(self.organizer.undo_batch("no-such-batch"), (None, 0, []))
        self.assertEqual(self.organizer.undo_batch(None)[0], batch_b)  # latest live batch

    def test_history_and_batch_records_track_partial_undo(self) -> None:
        files = [self._make("one.txt", "one"), self._make("two.txt", "two")]
        batch_id, _ = self.organizer.apply(self.organizer.plan(files))
        records = self.organizer.batch_records(batch_id)
        self.assertEqual(len(records), 2)
        self.assertFalse(any(record["undone"] for record in records))

        first_op = records[0]["operation_id"]
        with self.organizer.settings.log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event": "undo", "operation_id": first_op, "batch_id": batch_id}) + "\n")

        entry = {item["batch_id"]: item for item in self.organizer.history()}[batch_id]
        self.assertEqual((entry["count"], entry["undone"]), (2, 1))
        self.assertEqual(batch_status(entry["count"], entry["undone"]), "Partly undone (1/2)")
        flags = {record["operation_id"]: record["undone"] for record in self.organizer.batch_records(batch_id)}
        self.assertEqual(sum(flags.values()), 1)
        self.assertTrue(flags[first_op])

        _, restored, _ = self.organizer.undo_batch(batch_id)  # only the live record remains
        self.assertEqual(restored, 1)
        entry = {item["batch_id"]: item for item in self.organizer.history()}[batch_id]
        self.assertEqual(entry["undone"], 2)
        self.assertEqual(batch_status(entry["count"], entry["undone"]), "Undone")

    def test_remove_empty_folders_prunes_nested_empty_dirs(self) -> None:
        (self.inbox / "a" / "b" / "c").mkdir(parents=True)
        (self.inbox / "empty").mkdir()
        (self.inbox / "keep").mkdir()
        (self.inbox / "keep" / "file.txt").write_text("x", encoding="utf-8")
        (self.inbox / "hidden").mkdir()
        (self.inbox / "hidden" / ".marker").write_text("x", encoding="utf-8")

        self.assertEqual(self.organizer.remove_empty_folders(self.inbox), 4)  # c, b, a, empty
        self.assertTrue(self.inbox.is_dir())
        self.assertFalse((self.inbox / "a").exists())
        self.assertFalse((self.inbox / "empty").exists())
        self.assertTrue((self.inbox / "keep" / "file.txt").exists())
        self.assertTrue((self.inbox / "hidden" / ".marker").exists())

        lonely = self.root / "lonely"
        lonely.mkdir()
        self.assertEqual(self.organizer.remove_empty_folders(lonely), 0)
        self.assertTrue(lonely.is_dir())  # the scanned folder itself is kept
        self.assertEqual(self.organizer.remove_empty_folders(self.root / "missing"), 0)

    def test_remove_empty_folders_never_touches_the_library(self) -> None:
        cfg = {**self.config, "library_root": str(self.inbox / "Sorted")}
        org = Organizer(self._settings(cfg, "nested-library.json"))
        (self.inbox / "Sorted" / "Empty").mkdir(parents=True)
        (self.inbox / "stray").mkdir()
        self.assertEqual(org.remove_empty_folders(self.inbox), 1)
        self.assertFalse((self.inbox / "stray").exists())
        self.assertTrue((self.inbox / "Sorted" / "Empty").is_dir())

    def test_cleanup_empty_folders_setting(self) -> None:
        self.assertFalse(self.organizer.settings.cleanup_empty_folders)
        enabled = self._settings({**self.config, "cleanup_empty_folders": True}, "cleanup.json")
        self.assertTrue(enabled.cleanup_empty_folders)


class ConfigStoreTests(_TempTree):
    def test_read_raw_returns_object_and_rejects_non_objects(self) -> None:
        self.assertEqual(config_store.read_raw(self.config_path), self.config)
        listing = self.root / "list.json"
        listing.write_text("[1, 2]", encoding="utf-8")
        with self.assertRaises(ValueError):
            config_store.read_raw(listing)

    def test_save_raw_writes_and_keeps_a_backup(self) -> None:
        before = self.config_path.read_text(encoding="utf-8")
        raw = config_store.read_raw(self.config_path)
        raw["recursive"] = True
        settings = config_store.save_raw(self.config_path, raw)
        self.assertTrue(settings.recursive)
        self.assertTrue(json.loads(self.config_path.read_text(encoding="utf-8"))["recursive"])
        backup = self.config_path.with_name("config.json.bak")
        self.assertEqual(backup.read_text(encoding="utf-8"), before)
        self.assertEqual(list(self.root.glob(".config-*")), [])

    def test_save_raw_rejects_invalid_config_and_leaves_file_alone(self) -> None:
        before = self.config_path.read_bytes()
        raw = config_store.read_raw(self.config_path)
        raw["on_duplicate"] = "bogus"
        with self.assertRaises(ValueError):
            config_store.save_raw(self.config_path, raw)
        self.assertEqual(self.config_path.read_bytes(), before)
        self.assertFalse(self.config_path.with_name("config.json.bak").exists())
        self.assertEqual(list(self.root.glob(".config-*")), [])

    def test_update_merges_nested_dicts_one_level(self) -> None:
        settings = config_store.update(self.config_path, {"gemini": {"model": "test-model"}, "recursive": True})
        raw = config_store.read_raw(self.config_path)
        self.assertEqual(raw["gemini"], {"enabled": False, "model": "test-model"})
        self.assertFalse(settings.gemini.enabled)
        self.assertEqual(settings.gemini.model, "test-model")
        self.assertTrue(settings.recursive)
        self.assertEqual(raw["locations"], self.locations)  # untouched keys survive

    def test_add_ignore_normalises_and_deduplicates(self) -> None:
        config_store.add_ignore(self.config_path, extension="LOG")
        config_store.add_ignore(self.config_path, extension=".log")
        config_store.add_ignore(self.config_path, pattern="*.bak")
        settings = config_store.add_ignore(self.config_path, extension="log", pattern="*.BAK")

        raw = config_store.read_raw(self.config_path)
        self.assertEqual(raw["ignored_extensions"].count(".log"), 1)
        self.assertEqual(raw["ignore_patterns"], ["*.bak"])
        self.assertIn(".log", settings.ignored_extensions)

        for name in ("server.log", "notes.bak", "keep.txt"):
            self._make(name)
        discovered = Organizer(settings).discover(self.inbox, recursive=False)
        self.assertEqual([path.name for path in discovered], ["keep.txt"])

    def test_rule_to_raw_cleans_fields(self) -> None:
        rule = config_store.rule_to_raw(
            "  Invoices ", " {Documents}\\Invoices ", ["invoice", "  ", " receipt "], ["PDF", " .Txt ", ""], 70
        )
        self.assertEqual(
            rule,
            {
                "name": "Invoices",
                "destination": "{Documents}\\Invoices",
                "keywords": ["invoice", "receipt"],
                "extensions": [".pdf", ".txt"],
                "priority": 70,
            },
        )

    def test_save_rules_rejects_bad_rules_without_writing(self) -> None:
        before = self.config_path.read_bytes()
        good = config_store.rule_to_raw("Tax", "{Documents}\\Tax", ["tax"], [], 50)
        cases = [
            [config_store.rule_to_raw("   ", "{Documents}\\x", ["x"], [], 50)],
            [good, config_store.rule_to_raw("tax ", "{Documents}\\Other Tax", ["vat"], [], 40)],
            [config_store.rule_to_raw("Nope", "{Nope}\\x", ["x"], [], 50)],
        ]
        for rules in cases:
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                config_store.save_rules(self.config_path, rules)
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_save_rules_replaces_rules(self) -> None:
        rules = [config_store.rule_to_raw("Invoices", "{Documents}\\Invoices", ["invoice"], ["pdf"], 80)]
        settings = config_store.save_rules(self.config_path, rules)
        self.assertEqual([rule.name for rule in settings.rules], ["Invoices"])
        self.assertEqual(config_store.read_raw(self.config_path)["rules"], rules)
        self.assertEqual(Organizer(settings).categories()[0], "Invoices")


def _move_record(op: str, batch: str, category: str, destination: Path, when: str) -> dict:
    return {
        "event": "move",
        "operation_id": op,
        "batch_id": batch,
        "timestamp": when,
        "source": str(Path("C:/inbox") / destination.name),
        "destination": str(destination),
        "category": category,
        "classifier": "local rule",
    }


class InsightsTests(unittest.TestCase):
    def test_summarize_excludes_undone_moves(self) -> None:
        docs = Path("C:/sorted/Docs")
        records = [
            _move_record("op1", "b1", "Documents", docs / "a.txt", "2026-09-15T12:00:00+00:00"),
            _move_record("op2", "b1", "PDFs", Path("C:/sorted/PDFs") / "b.pdf", "2026-09-15T12:00:00+00:00"),
            _move_record("op3", "b2", "Video", Path("C:/sorted/Videos") / "c.mp4", "2026-10-15T12:00:00+00:00"),
            _move_record("op4", "b3", "Documents", docs / "d.txt", "2026-03-15T12:00:00+00:00"),
            {"event": "undo", "operation_id": "op3", "batch_id": "b2"},
        ]
        now = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
        insights = summarize(records, months=6, now=now)

        self.assertEqual((insights.files_moved, insights.files_undone, insights.files_kept), (4, 1, 3))
        self.assertEqual(insights.batches, 2)  # b2 was fully undone
        self.assertEqual(dict(insights.by_category), {"Documents": 2, "PDFs": 1})
        self.assertEqual(insights.top_category, "Documents")
        self.assertEqual(
            insights.by_month,
            [("2026-05", 0), ("2026-06", 0), ("2026-07", 0), ("2026-08", 0), ("2026-09", 2), ("2026-10", 0)],
        )
        self.assertEqual(insights.top_folders[0], (str(docs), 2))
        self.assertNotIn(str(Path("C:/sorted/Videos")), dict(insights.top_folders))
        self.assertIn("2026", insights.first_seen)

    def test_summarize_month_window_wraps_year_and_handles_no_records(self) -> None:
        insights = summarize([], months=3, now=datetime(2026, 1, 10, tzinfo=timezone.utc))
        self.assertEqual([key for key, _ in insights.by_month], ["2025-11", "2025-12", "2026-01"])
        self.assertEqual(insights.files_kept, 0)
        self.assertEqual(insights.top_category, "—")
        self.assertEqual(insights.top_folders, [])
        self.assertEqual(insights.first_seen, "")


def _planned(source: str, folder: str, category: str, note: str = "") -> PlannedMove:
    src = Path("C:/inbox") / source
    return PlannedMove(src, Path(folder) / source, Classification(category, "{Library}", 0.9, "test", "test"), note=note)


class FormattingTests(unittest.TestCase):
    def test_format_size_and_age_to_seconds(self) -> None:
        cases = {
            None: "", 0: "0 B", 1023: "1023 B", 1024: "1.0 KB", 1536: "1.5 KB",
            5 * 1024**2: "5.0 MB", 3 * 1024**3: "3.0 GB", 2 * 1024**4: "2.0 TB",
            5000 * 1024**4: "5000.0 TB",
        }
        for size, expected in cases.items():
            self.assertEqual(format_size(size), expected, size)
        self.assertEqual(age_to_seconds(5, "seconds"), 5)
        self.assertEqual(age_to_seconds(2, "minutes"), 120)
        self.assertEqual(age_to_seconds(3, "hours"), 10800)
        self.assertEqual(age_to_seconds(1, "days"), 86400)
        self.assertEqual(age_to_seconds(7, "fortnights"), 7)  # unknown unit -> seconds

    def test_relative_time(self) -> None:
        now = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
        cases = [
            (timedelta(seconds=10), "just now"),
            (timedelta(seconds=90), "1 min ago"),
            (timedelta(hours=2, minutes=5), "2 h ago"),
            (timedelta(days=3), "3 d ago"),
            (timedelta(days=65), "2 mo ago"),
            (timedelta(days=400), "1 y ago"),
        ]
        for delta, expected in cases:
            self.assertEqual(relative_time((now - delta).isoformat(), now=now), expected, delta)
        naive_utc = (now - timedelta(hours=2)).replace(tzinfo=None).isoformat()
        self.assertEqual(relative_time(naive_utc, now=now), "2 h ago")
        self.assertEqual(relative_time("not a timestamp", now=now), "")

    def test_batch_status(self) -> None:
        self.assertEqual(batch_status(3, 0), "Kept")
        self.assertEqual(batch_status(3, 3), "Undone")
        self.assertEqual(batch_status(3, 1), "Partly undone (1/3)")

    def test_plan_breakdown_and_confirm_text(self) -> None:
        moves = [
            _planned("a.txt", "C:/s/Docs", "Documents"),
            _planned("b.txt", "C:/s/Docs", "Documents"),
            _planned("c.pdf", "C:/s/PDFs", "PDFs"),
            _planned("d.pdf", "C:/s/PDFs", "PDFs", note="duplicate skipped"),
        ]
        sizes = {moves[0].source: 1024, moves[1].source: 512, moves[2].source: None, moves[3].source: 10**9}
        counts, total, folders = plan_breakdown(moves, sizes)
        self.assertEqual(dict(counts), {"Documents": 2, "PDFs": 1})
        self.assertEqual((total, folders), (1536, 2))

        text = confirm_text(moves, sizes)
        self.assertTrue(text.startswith("Organize 3 files (1.5 KB)?"))
        self.assertIn("Documents · 2", text)
        self.assertIn("into 2 folders.", text)

        single = confirm_text([moves[0]])
        self.assertTrue(single.startswith("Organize 1 file (0 B)?"))
        self.assertIn("into 1 folder.", single)

        many = [_planned(f"f{index}.txt", f"C:/s/{index}", f"Cat{index}") for index in range(10)]
        self.assertIn("…and 2 more categories", confirm_text(many))


class WatcherTests(_TempTree):
    def _tidy_settings(self, minimum_age: int = 0):
        return self._settings({**self.config, "minimum_age_seconds": minimum_age}, "tidy.json")

    def test_fresh_files_detects_new_and_changed_files(self) -> None:
        first, second = self._make("a.txt", "a"), self._make("b.txt", "b")
        seen: dict[str, tuple[int, int]] = {}
        self.assertEqual(fresh_files([first, second], seen), [first, second])
        self.assertEqual(fresh_files([first, second], seen), [])
        second.write_text("b, but longer now", encoding="utf-8")
        self.assertEqual(fresh_files([first, second], seen), [second])
        missing = self.inbox / "gone.txt"
        self.assertEqual(fresh_files([missing], seen), [])
        self.assertNotIn(str(missing), seen)

    def test_run_once_moves_settled_files_then_idles(self) -> None:
        rounds: list = []
        tidy = AutoTidy(self._tidy_settings(), rounds.append)
        note = self._make("note.txt")
        clip = self.inbox / "clip.mp4"
        clip.write_bytes(b"video")

        first = tidy.run_once()
        self.assertIsNotNone(first.batch_id)
        self.assertEqual(sorted(move.source.name for move in first.moves), ["clip.mp4", "note.txt"])
        self.assertEqual((first.failures, first.error), ([], None))
        self.assertFalse(note.exists())
        self.assertFalse(clip.exists())
        self.assertTrue((self.general / "note.txt").exists())
        self.assertTrue((self.roots / "Videos" / "clip.mp4").exists())

        second = tidy.run_once()
        self.assertIsNone(second.batch_id)
        self.assertEqual(second.moves, [])
        self.assertEqual(rounds, [])  # run_once never calls on_round itself
        self.assertFalse(tidy.running)

    def test_run_once_waits_for_minimum_age(self) -> None:
        tidy = AutoTidy(self._tidy_settings(minimum_age=3600), lambda result: None)
        note = self._make("brand-new.txt")
        self.assertIsNone(tidy.run_once().batch_id)
        self.assertTrue(note.exists())

    def test_no_minimum_age_takes_files_dated_a_moment_ahead(self) -> None:
        # Same clock tick and float rounding can put a brand-new file a hair "after now"; a PC with a
        # fast clock can date one seconds ahead. With no minimum age, neither may be skipped.
        ahead = self._make("from the future.txt")
        later = time.time() + 5
        os.utime(ahead, (later, later))
        organizer = Organizer(self._tidy_settings())
        self.assertEqual(organizer.discover(self.inbox, recursive=False, minimum_age=0), [ahead.resolve()])
        self.assertEqual(organizer.discover(self.inbox, recursive=False, minimum_age=60), [])

    def test_run_once_retries_a_locked_file_next_round(self) -> None:
        tidy = AutoTidy(self._tidy_settings(), lambda result: None)
        locked = self._make("locked.txt", "locked")
        self._make("free.txt", "free")
        with patch("smart_sorter.organizer.shutil.move", side_effect=_move_failing_for("locked.txt", "In use")):
            first = tidy.run_once()
        self.assertEqual([move.source.name for move in first.moves], ["free.txt"])
        self.assertEqual([(item.source.name, reason) for item, reason in first.failures], [("locked.txt", "In use")])
        self.assertTrue(locked.exists())

        second = tidy.run_once()
        self.assertIsNotNone(second.batch_id)
        self.assertEqual([move.source.name for move in second.moves], ["locked.txt"])
        self.assertFalse(locked.exists())


class WinshellTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_handoff_round_trip_consumes_the_file(self) -> None:
        state = self.root / "state"
        payload = {"action": "preview", "folder": str(self.root / "inbox"), "count": 2}
        target = write_handoff(state, payload)
        self.assertTrue(target.exists())
        self.assertEqual(take_handoff(state), payload)
        self.assertFalse(target.exists())
        self.assertIsNone(take_handoff(state))
        self.assertEqual(list(state.iterdir()), [])  # no temp file left behind

    def test_take_handoff_discards_unreadable_payloads(self) -> None:
        state = self.root / "state"
        state.mkdir()
        for content in ("[1, 2]", "not json"):
            (state / "handoff.json").write_text(content, encoding="utf-8")
            self.assertIsNone(take_handoff(state))
            self.assertFalse((state / "handoff.json").exists())

    def test_nearest_existing(self) -> None:
        self.assertEqual(nearest_existing(self.root / "missing" / "deeper" / "file.txt"), self.root)
        existing = self.root / "here"
        existing.mkdir()
        self.assertEqual(nearest_existing(existing), existing)


class CliEngineTests(_TempTree):
    def _cli(self, *args: str) -> tuple[int, str]:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["--config", str(self.config_path), *args])
        return code, buffer.getvalue()

    def test_stats_json_counts_kept_and_undone_moves(self) -> None:
        self.organizer.apply(self.organizer.plan([self._make("alpha.txt", "alpha")]))
        clip = self.inbox / "clip.mp4"
        clip.write_bytes(b"video")
        batch_b, _ = self.organizer.apply(self.organizer.plan([clip]))
        self.organizer.undo_batch(batch_b)

        code, output = self._cli("stats", "--json")
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(
            (payload["files_moved"], payload["files_undone"], payload["files_kept"], payload["batches"]),
            (2, 1, 1, 1),
        )
        self.assertEqual(payload["by_category"], {"Documents": 1})
        self.assertEqual(len(payload["by_month"]), 6)
        self.assertEqual(sum(payload["by_month"].values()), 1)
        self.assertEqual(payload["top_folders"], {str(self.general): 1})

    def test_undo_batch_option_targets_one_batch(self) -> None:
        alpha = self._make("alpha.txt", "alpha")
        batch_a, _ = self.organizer.apply(self.organizer.plan([alpha]))
        beta = self._make("beta.txt", "beta")
        self.organizer.apply(self.organizer.plan([beta]))

        code, output = self._cli("undo", "--batch", batch_a)
        self.assertEqual(code, 0)
        self.assertIn(f"Restored 1 file(s) from batch {batch_a}.", output)
        self.assertTrue(alpha.exists())
        self.assertFalse(beta.exists())
        self.assertTrue((self.general / "beta.txt").exists())

        for batch in (batch_a, "no-such-batch"):
            code, output = self._cli("undo", "--batch", batch)
            self.assertEqual(code, 0)
            self.assertIn("Nothing is available to undo.", output)


if __name__ == "__main__":
    unittest.main()
