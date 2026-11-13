"""Real-world failures found in a 2.0.1 audit: each test is one way a file could be lost,
misplaced, copied over and over, or stop auto-tidy for good."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from smart_sorter import fileops, versions
from smart_sorter.config import load_settings
from smart_sorter.dates import capture_datetime
from smart_sorter.organizer import IN_USE, Organizer, _utc_now
from smart_sorter.watcher import AutoTidy


def write(path: Path, text: str, age_seconds: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup)
        self.root = Path(self.temp.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.library = self.root / "library"
        config = {
            "inbox_folders": [str(self.inbox)],
            "library_root": str(self.library),
            "locations": {"Documents": str(self.library / "Documents"), "Pictures": str(self.root / "Pictures"),
                          "Videos": str(self.root / "Videos"), "Music": str(self.root / "Music")},
            "log_file": str(self.root / "history.jsonl"),
            "gemini": {"enabled": False}, "notifications": {"enabled": False},
            "rules": [], "minimum_age_seconds": 0,
        }
        path = self.root / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        self.settings = load_settings(path)
        self.organizer = Organizer(self.settings)
        self.general = self.library / "Documents" / "General"

    def _cleanup(self) -> None:
        for path in self.root.rglob("*"):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        self.temp.cleanup()

    def files(self) -> dict[str, str]:
        found = {}
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and path.suffix not in (".json", ".jsonl"):
                found[str(path.relative_to(self.root))] = path.read_text(encoding="utf-8")
        return found

    def records(self, event: str | None = None) -> list[dict]:
        return [record for record in self.organizer.records() if event is None or record.get("event") == event]

    def locked(self, path: Path):
        """Hold ``path`` open the way Word or Acrobat does (no delete sharing)."""
        handle = open(path, "rb")
        self.addCleanup(handle.close)
        return handle


class PoisonFileTests(Sandbox):
    def test_damaged_photo_header_has_no_date_instead_of_an_error(self) -> None:
        photo = self.inbox / "holiday.jpg"
        photo.write_bytes(b"\xff\xd8\xff\xe1\x00\x00" + b"junk" * 10)  # APP1 length 0
        self.assertIsNotNone(capture_datetime(photo))

    def test_one_unreadable_file_never_stops_the_others(self) -> None:
        bad = write(self.inbox / "odd.txt", "x")
        good = write(self.inbox / "memo.txt", "y")
        real = self.organizer._resolve_target

        def picky(source, classification):
            if source.name == "odd.txt":
                raise ValueError("something odd")
            return real(source, classification)

        with patch.object(self.organizer, "_resolve_target", side_effect=picky), \
                self.assertLogs("smart_sorter.organizer", "WARNING"):
            moves = self.organizer.plan([bad, good])
        self.assertEqual([move.source.name for move in moves], ["memo.txt"])
        self.assertEqual([(path.name, why) for path, why in self.organizer.last_plan_errors],
                         [("odd.txt", "something odd")])

    def test_auto_tidy_keeps_sorting_past_a_damaged_photo(self) -> None:
        (self.inbox / "holiday.jpg").write_bytes(b"\xff\xd8\xff\xe1\x00\x00" + b"junk" * 10)
        memo = write(self.inbox / "memo.txt", "notes")
        result = AutoTidy(self.settings, lambda r: None).run_once()
        self.assertIsNone(result.error)
        self.assertFalse(memo.exists())

    def test_file_dated_before_1970_can_step_aside(self) -> None:
        old = write(self.general / "Plan.docx", "v1")
        os.utime(old, (-86400 * 400, -86400 * 400))
        self.assertTrue(versions.stamped_name(old).startswith("Plan (1968-"))
        new = write(self.inbox / "Plan.docx", "v2")
        _, results = self.organizer.apply(self.organizer.plan([new]))
        self.assertEqual(len(results), 1)
        self.assertEqual((self.general / "Plan.docx").read_text(encoding="utf-8"), "v2")
        self.assertEqual(len(list((self.general / "Older versions").iterdir())), 1)

    def test_name_that_is_not_valid_utf8_keeps_its_undo_record(self) -> None:
        odd = write(self.inbox / "Budget \udc8a review.txt", "numbers")
        batch_id, results = self.organizer.apply(self.organizer.plan([odd]))
        self.assertEqual(len(self.records("move")), 1)
        self.assertEqual(self.organizer.undo_batch(batch_id)[1], 1)
        self.assertTrue(odd.exists())


class UndoTests(Sandbox):
    def test_a_file_open_elsewhere_doesnt_stop_or_copy_the_rest_of_the_undo(self) -> None:
        names = ["Alpha memo.txt", "Bravo memo.txt", "Charlie memo.txt"]
        batch_id, _ = self.organizer.apply(self.organizer.plan([write(self.inbox / n, n) for n in names]))
        handle = self.locked(self.general / "Bravo memo.txt")
        _, restored, warnings = self.organizer.undo_batch(batch_id)
        self.assertEqual(restored, 2)
        self.assertIn("open in another program", warnings[0])
        self.assertNotIn("inbox\\Bravo memo.txt", self.files())
        handle.close()
        self.assertEqual(self.organizer.undo_batch(batch_id)[1], 1)
        self.assertEqual(sorted(self.files()), [f"inbox\\{name}" for name in names])  # no "(1)" copies

    def test_failed_follow_up_move_doesnt_swap_versions(self) -> None:
        batch_one, _ = self.organizer.apply(self.organizer.plan([write(self.inbox / "Plan.docx", "v1", 3600)]))
        self.organizer.apply(self.organizer.plan([write(self.inbox / "Plan.docx", "v2")]))
        real = shutil.move
        calls = {"n": 0}

        def fails_once(src, dst, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError(13, "Access is denied", src)
            return real(src, dst, *args, **kwargs)

        with patch("smart_sorter.fileops.shutil.move", side_effect=fails_once):
            _, restored, warnings = self.organizer.undo_batch(batch_one)
        self.assertEqual(restored, 0)
        self.assertTrue(warnings)
        self.organizer.undo_batch(batch_one)  # tried again: v1 comes back, not v2
        self.assertEqual(self.files(), {"inbox\\Plan.docx": "v1", "library\\Documents\\General\\Plan.docx": "v2"})

    def test_undo_never_takes_a_newer_file_that_took_the_spot(self) -> None:
        batch_one, results = self.organizer.apply(self.organizer.plan([write(self.inbox / "report.pdf", "Jan", 7200)]))
        sorted_path = results[0].destination
        sorted_path.unlink()  # cleared on the Storage page
        self.organizer.append_record({"event": "recycle", "operation_id": str(uuid.uuid4()),
                                      "batch_id": str(uuid.uuid4()), "timestamp": _utc_now(),
                                      "source": str(sorted_path), "destination": "Recycle Bin"})
        batch_two, _ = self.organizer.apply(self.organizer.plan([write(self.inbox / "report.pdf", "Nov")]))
        _, restored, warnings = self.organizer.undo_batch(batch_one)
        self.assertEqual(restored, 0)
        self.assertIn("Replaced since by another file", warnings[0])
        self.assertEqual(sorted_path.read_text(encoding="utf-8"), "Nov")
        self.assertEqual(self.organizer.undo_batch(batch_two)[1], 1)  # its own undo still works

    def test_log_failure_after_step_aside_puts_both_versions_back(self) -> None:
        old = write(self.general / "Plan.docx", "v1", 3600)
        moves = self.organizer.plan([write(self.inbox / "Plan.docx", "v2")])
        real = self.organizer._append_log
        calls = {"n": 0}

        def flaky(record):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(28, "No space left on device")
            real(record)

        with patch.object(self.organizer, "_append_log", side_effect=flaky), self.assertRaises(OSError):
            self.organizer.apply(moves)
        self.assertEqual(old.read_text(encoding="utf-8"), "v1")
        self.assertEqual((self.inbox / "Plan.docx").read_text(encoding="utf-8"), "v2")


class AutoTidyTests(Sandbox):
    def test_new_version_open_elsewhere_writes_nothing_and_backs_off(self) -> None:
        write(self.general / "Budget.docx", "old", 3600)
        new = write(self.inbox / "Budget.docx", "new")
        self.locked(new)
        tidy = AutoTidy(self.settings, lambda r: None)
        reasons = [[why for _, why in tidy.run_once().failures] for _ in range(4)]
        self.assertEqual(reasons, [[IN_USE], [IN_USE], [], []])  # retried once, then waits longer
        self.assertEqual(self.records(), [])
        self.assertEqual(self.files()["library\\Documents\\General\\Budget.docx"], "old")

    def test_put_back_files_stay_put_after_a_restart(self) -> None:
        letter = write(self.inbox / "Tax letter.txt", "dear")
        first = AutoTidy(self.settings, lambda r: None).run_once()
        self.organizer.undo_batch(first.batch_id)
        self.assertTrue(letter.exists())
        self.assertEqual(AutoTidy(self.settings, lambda r: None).run_once().moves, [])  # app restarted
        self.assertTrue(letter.exists())
        write(letter, "dear, edited")  # changed after it was put back: fair game again
        self.assertEqual(len(AutoTidy(self.settings, lambda r: None).run_once().moves), 1)

    def test_read_only_file_moves_to_another_drive_once(self) -> None:
        doc = write(self.inbox / "Lease.txt", "signed", 60)
        os.chmod(doc, stat.S_IREAD)
        real_rename = os.rename

        def other_drive(src, dst, *args, **kwargs):
            if os.path.normcase(os.fspath(src)) == os.path.normcase(str(doc)):
                raise OSError(18, "The system cannot move the file to a different disk drive", str(src), None, 17)
            return real_rename(src, dst, *args, **kwargs)

        tidy = AutoTidy(self.settings, lambda r: None)
        with patch("os.rename", side_effect=other_drive):
            moved = [len(tidy.run_once().moves) for _ in range(3)]
        self.assertEqual(moved, [1, 0, 0])
        self.assertEqual(self.files(), {"library\\Documents\\General\\Lease.txt": "signed"})
        self.assertFalse(os.access(self.general / "Lease.txt", os.W_OK))  # still read-only


class FileOpsTests(Sandbox):
    def test_in_use_sees_open_files_only(self) -> None:
        doc = write(self.inbox / "doc.txt", "x")
        self.assertFalse(fileops.in_use(doc))
        handle = self.locked(doc)
        self.assertTrue(fileops.in_use(doc))
        handle.close()
        os.chmod(doc, stat.S_IREAD)
        self.assertFalse(fileops.in_use(doc))

    def test_merge_never_pulls_files_through_a_junction(self) -> None:
        shared = write(self.root / "TeamShare" / "budget.txt", "team")
        keep = self.general / "Action Plan"
        write(keep / "a.txt", "a")
        twin = self.general / "Action Plans"
        write(twin / "b.txt", "b")
        link = twin / "Shared"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(shared.parent)], check=True,
                       capture_output=True)
        self.addCleanup(lambda: os.path.isdir(link) and os.rmdir(link))
        _, results, _ = self.organizer.merge_folders([(keep, [twin])])
        self.assertEqual([move.source.name for move in results], ["b.txt"])
        self.assertEqual(shared.read_text(encoding="utf-8"), "team")
        self.assertTrue(link.exists())

    def test_history_writers_never_lose_a_record(self) -> None:
        def writer(tag: str) -> None:
            organizer = Organizer(self.settings)
            for index in range(250):
                organizer.append_record({"event": "recycle", "operation_id": f"{tag}-{index}"})

        threads = [threading.Thread(target=writer, args=(tag,)) for tag in "abcd"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({record["operation_id"] for record in self.records()}), 1000)


if __name__ == "__main__":
    unittest.main()
