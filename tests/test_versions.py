"""Versions instead of numbered copies, copy stacks, smart names, Find and learned rules."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from smart_sorter import config_store, learn, locate, versions
from smart_sorter.config import load_settings
from smart_sorter.insights import summarize
from smart_sorter.models import Classification
from smart_sorter.organizer import Organizer


def _write(path: Path, text: str, age_seconds: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.library = self.root / "library"
        self.config = {
            "inbox_folders": [str(self.inbox)],
            "library_root": str(self.library),
            "locations": {"Documents": str(self.library / "Documents"), "Pictures": str(self.root / "Pictures"),
                          "Videos": str(self.root / "Videos"), "Music": str(self.root / "Music")},
            "log_file": str(self.root / "history.jsonl"),
            "gemini": {"enabled": False},
            "rules": [],
        }
        self.config_path = self.root / "config.json"
        self.organizer = self._organizer()

    def _organizer(self, **changes: object) -> Organizer:
        self.config_path.write_text(json.dumps({**self.config, **changes}), encoding="utf-8")
        return Organizer(load_settings(self.config_path))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @property
    def general(self) -> Path:
        return self.library / "Documents" / "General"


class NamingTests(unittest.TestCase):
    def test_generic_names(self) -> None:
        for stem in ("IMG_2041", "download (3)", "Screenshot 2026-11-04 191104", "5714290386", "Document1",
                     "WhatsApp Image 2026-10-01 at 12.30.45", "PXL_20260101_123456", "a3f9c2e1b7d4",
                     "514246703_701973412668784_2598533168482029325_n", "Untitled"):
            self.assertTrue(versions.is_generic_name(stem), stem)
        for stem in ("LUBAN WORKSHOP RESTAURANT", "google-services", "Invoice-LRG6FORD-0009", "facade", "Budget 2026"):
            self.assertFalse(versions.is_generic_name(stem), stem)

    def test_versionable_skips_media_and_generic_names(self) -> None:
        self.assertTrue(versions.is_versionable(Path("Report.docx")))
        self.assertFalse(versions.is_versionable(Path("logo.png")))
        self.assertFalse(versions.is_versionable(Path("song.mp3")))
        self.assertFalse(versions.is_versionable(Path("Document1.docx")))

    def test_described_name(self) -> None:
        self.assertEqual(versions.described_name("Screenshot 2026-11-04 191104.png", "API usage quotas"),
                         "Screenshot 2026-11-04 191104 - API usage quotas.png")
        self.assertEqual(versions.described_name("download (3).jpg", "Red sports car"), "Red sports car.jpg")
        self.assertEqual(versions.described_name("Quarterly report.pdf", "Anything"), "Quarterly report.pdf")
        self.assertEqual(versions.described_name("IMG_1.jpg", "bad/name: <x>?"), "IMG_1 - bad name x.jpg")
        self.assertEqual(versions.described_name("IMG_1.jpg", "image"), "IMG_1.jpg")  # a generic title is no help

    def test_clean_title_shortens_on_a_word(self) -> None:
        title = versions.clean_title("word " * 30)
        self.assertLessEqual(len(title), 60)
        self.assertFalse(title.endswith(" "))

    def test_suggested_keyword(self) -> None:
        self.assertEqual(learn.suggested_keyword("google-services (3).json"), "google services")
        self.assertEqual(learn.suggested_keyword("LUBAN WORKSHOP RESTAURANT v2 final.docx"), "luban workshop restaurant")
        self.assertEqual(learn.suggested_keyword("Ghana_Budget_2026.xlsx"), "ghana budget")
        self.assertEqual(learn.suggested_keyword("IMG_2041.jpg"), "")


class VersionTests(Sandbox):
    def test_newer_download_takes_the_plain_name(self) -> None:
        old = _write(self.general / "Proposal.docx", "first draft", age_seconds=3600)
        new = _write(self.inbox / "Proposal.docx", "second draft")
        move = self.organizer.plan([new])[0]
        self.assertEqual(move.destination, old)
        self.assertEqual(move.displace, old)
        self.assertIn("newer version", move.note)

        batch_id, results = self.organizer.apply([move])
        self.assertEqual(results[0].destination, old)
        self.assertEqual(old.read_text(encoding="utf-8"), "second draft")
        aside = list((self.general / versions.OLDER_VERSIONS).iterdir())
        self.assertEqual(len(aside), 1)
        self.assertEqual(aside[0].read_text(encoding="utf-8"), "first draft")
        self.assertRegex(aside[0].name, r"^Proposal \(\d{4}-\d\d-\d\d \d\d\.\d\d\)\.docx$")

        # One undo puts both back: the new one in the inbox, the old one under its name.
        _, restored, warnings = self.organizer.undo_batch(batch_id)
        self.assertEqual((restored, warnings), (2, []))
        self.assertEqual(new.read_text(encoding="utf-8"), "second draft")
        self.assertEqual(old.read_text(encoding="utf-8"), "first draft")
        self.assertEqual(list((self.general / versions.OLDER_VERSIONS).iterdir()), [])

    def test_older_arrival_goes_straight_to_older_versions(self) -> None:
        current = _write(self.general / "Proposal.docx", "latest")
        stale = _write(self.inbox / "Proposal.docx", "stale", age_seconds=7200)
        move = self.organizer.plan([stale])[0]
        self.assertIsNone(move.displace)
        self.assertEqual(move.destination.parent.name, versions.OLDER_VERSIONS)
        self.organizer.apply([move])
        self.assertEqual(current.read_text(encoding="utf-8"), "latest")

    def test_number_policy_and_media_keep_numbering(self) -> None:
        _write(self.general / "Proposal.docx", "old", age_seconds=3600)
        incoming = _write(self.inbox / "Proposal.docx", "new")
        numbered = self._organizer(on_name_clash="number").plan([incoming])[0]
        self.assertEqual(numbered.destination.name, "Proposal (1).docx")
        self.assertIsNone(numbered.displace)

        pictures = self.root / "Pictures" / "Images"
        _write(pictures / "logo.png", "old logo", age_seconds=3600)
        picture = _write(self.inbox / "logo.png", "new logo")
        self.assertEqual(self.organizer.plan([picture])[0].destination.name, "logo (1).png")

    def test_undoing_the_first_sort_follows_the_file_into_older_versions(self) -> None:
        first = _write(self.inbox / "Plan.docx", "v1", age_seconds=3600)
        batch_one, _ = self.organizer.apply(self.organizer.plan([first]))
        second = _write(self.inbox / "Plan.docx", "v2")
        self.organizer.apply(self.organizer.plan([second]))
        self.assertEqual((self.general / "Plan.docx").read_text(encoding="utf-8"), "v2")

        # Undoing the first batch must bring back v1 (now in Older versions), not v2.
        _, restored, warnings = self.organizer.undo_batch(batch_one)
        self.assertEqual((restored, warnings), (1, []))
        self.assertEqual(first.read_text(encoding="utf-8"), "v1")
        self.assertEqual((self.general / "Plan.docx").read_text(encoding="utf-8"), "v2")
        # The step-aside was closed with it, so undoing the second batch only moves v2.
        _, restored, warnings = self.organizer.undo_last_batch()
        self.assertEqual((restored, warnings), (1, []))

    def test_failed_move_puts_the_older_version_back(self) -> None:
        old = _write(self.general / "Plan.docx", "v1", age_seconds=3600)
        new = _write(self.inbox / "Plan.docx", "v2")
        move = self.organizer.plan([new])[0]
        real_move = __import__("shutil").move

        def flaky(source: str, destination: str) -> str:
            if Path(source) == new:
                raise PermissionError(13, "in use")
            return real_move(source, destination)

        with patch("smart_sorter.organizer.shutil.move", side_effect=flaky):
            _, results = self.organizer.apply([move])
        self.assertEqual(results, [])
        self.assertEqual(old.read_text(encoding="utf-8"), "v1")
        self.assertEqual(len(self.organizer.last_failures), 1)
        self.assertIsNone(self.organizer.newest_batch())  # nothing left to undo

    def test_insights_do_not_count_older_versions(self) -> None:
        _write(self.general / "Plan.docx", "v1", age_seconds=3600)
        self.organizer.apply(self.organizer.plan([_write(self.inbox / "Plan.docx", "v2")]))
        self.assertEqual(summarize(self.organizer.records()).files_moved, 1)


class CopyStackTests(Sandbox):
    def test_stack_keeps_newest_under_the_plain_name(self) -> None:
        _write(self.general / "Menu.docx", "a", age_seconds=500)
        _write(self.general / "Menu (1).docx", "b", age_seconds=300)
        _write(self.general / "Menu (2).docx", "c", age_seconds=100)
        _write(self.general / "download (1).jpg", "x")
        _write(self.general / "download (2).jpg", "y")
        stacks = self.organizer.copy_stacks()
        self.assertEqual([stack.plain_name for stack in stacks], ["Menu.docx"])
        self.assertEqual(stacks[0].newest.name, "Menu (2).docx")

        batch_id, moved, _ = self.organizer.merge_folders((), stacks)
        self.assertEqual(len(moved), 3)
        self.assertEqual((self.general / "Menu.docx").read_text(encoding="utf-8"), "c")
        older = sorted(path.read_text(encoding="utf-8") for path in (self.general / versions.OLDER_VERSIONS).iterdir())
        self.assertEqual(older, ["a", "b"])
        self.assertEqual(self.organizer.copy_stacks(), [])  # Older versions isn't scanned again

        _, restored, warnings = self.organizer.undo_batch(batch_id)
        self.assertEqual((restored, warnings), (3, []))
        self.assertEqual((self.general / "Menu.docx").read_text(encoding="utf-8"), "a")
        self.assertEqual((self.general / "Menu (2).docx").read_text(encoding="utf-8"), "c")


class SmartNameTests(Sandbox):
    def test_title_renames_generic_files_and_undo_restores_the_name(self) -> None:
        shot = _write(self.inbox / "Screenshot 2026-11-04 191104.png", "pixels")
        classification = Classification("Screenshots", "{Pictures}\\Screenshots", 0.9, "console", "Gemini",
                                        title="API usage quotas")
        with patch.object(self.organizer.classifier, "classify", return_value=classification):
            move = self.organizer.plan([shot])[0]
        self.assertEqual(move.destination.name, "Screenshot 2026-11-04 191104 - API usage quotas.png")
        self.organizer.apply([move])
        self.assertTrue(move.destination.exists())
        self.organizer.undo_last_batch()
        self.assertTrue(shot.exists())

    def test_prompt_asks_for_a_title_only_for_generic_names(self) -> None:
        organizer = self._organizer(gemini={"enabled": True, "describe_generic_names": True})
        classifier = organizer.classifier
        self.assertIn("title", classifier._build_prompt(self.inbox / "IMG_2041.jpg", ""))
        self.assertNotIn(", title", classifier._build_prompt(self.inbox / "Quarterly report.pdf", ""))
        off = self._organizer(gemini={"enabled": True, "describe_generic_names": False})
        self.assertNotIn(", title", off.classifier._build_prompt(self.inbox / "IMG_2041.jpg", ""))

    def test_gemini_title_is_cleaned(self) -> None:
        organizer = self._organizer(gemini={"enabled": True, "describe_generic_names": True})
        organizer.classifier.api_key = "test"
        answer = {"category": "Images", "confidence": 0.9, "reason": "a car", "title": "Red: sports/car"}
        picture = _write(self.inbox / "download.jpg", "jpeg")
        with patch.object(organizer.classifier, "_gemini_answer", return_value=answer):
            move = organizer.plan([picture])[0]
        self.assertEqual(move.destination.name, "Red sports car.jpg")


class FindTests(Sandbox):
    def test_trail_follows_a_file_through_versions_and_undo(self) -> None:
        _write(self.inbox / "Plan.docx", "v1", age_seconds=3600)
        self.organizer.apply(self.organizer.plan([self.inbox / "Plan.docx"]))
        _write(self.inbox / "Plan.docx", "v2")
        self.organizer.apply(self.organizer.plan([self.inbox / "Plan.docx"]))
        trails = locate.build_index(self.organizer.records())
        self.assertEqual(len(trails), 2)
        older = next(trail for trail in trails if trail.path.parent.name == versions.OLDER_VERSIONS)
        self.assertIn("Plan.docx", older.names)
        self.assertEqual(older.category, "Documents")

        found = locate.search(trails, "plan")
        self.assertEqual(found[0].path, self.general / "Plan.docx")  # exact name first
        count, warnings = self.organizer.undo_operations([found[0].operation_id])
        self.assertEqual((count, warnings), (1, []))
        trails = locate.build_index(self.organizer.records())
        put_back = next(trail for trail in trails if trail.state == locate.STATE_PUT_BACK)
        self.assertEqual(put_back.path, self.inbox / "Plan.docx")
        self.assertFalse(put_back.can_put_back)

    def test_search_matches_every_word_any_name_and_folder(self) -> None:
        records = [
            {"event": "move", "operation_id": "1", "batch_id": "a", "timestamp": "2026-01-01T00:00:00+00:00",
             "source": r"C:\in\Screenshot 1.png", "destination": r"C:\Pics\Console\Screenshot 1 - API quotas.png",
             "category": "Screenshots"},
            {"event": "move", "operation_id": "2", "batch_id": "b", "timestamp": "2026-01-02T00:00:00+00:00",
             "source": r"C:\in\budget.xlsx", "destination": r"C:\Docs\Finance\budget.xlsx", "category": "Spreadsheets"},
            {"event": "recycle", "batch_id": "c", "timestamp": "2026-01-03T00:00:00+00:00",
             "source": r"C:\in\big.iso", "category": "Big file"},
        ]
        trails = locate.build_index(records)
        self.assertEqual([trail.name for trail in trails], ["big.iso", "budget.xlsx", "Screenshot 1 - API quotas.png"])
        self.assertEqual([trail.name for trail in locate.search(trails, "api console")],
                         ["Screenshot 1 - API quotas.png"])
        self.assertEqual([trail.name for trail in locate.search(trails, "finance")], ["budget.xlsx"])
        self.assertEqual(locate.search(trails, "big")[0].state, locate.STATE_RECYCLED)
        self.assertEqual(locate.search(trails, "nothing like this"), [])
        self.assertEqual(locate.refresh_state(trails[1]), locate.STATE_MISSING)


class LearnTests(Sandbox):
    def test_teach_creates_then_extends_a_rule(self) -> None:
        learn.teach(self.config_path, category="Code", destination="{Documents}\\Code",
                    keyword="google-services", extension="json")
        settings = load_settings(self.config_path)
        self.assertEqual([(rule.name, rule.keywords, rule.extensions) for rule in settings.rules],
                         [("Code", ("google services",), (".json",))])
        self.assertTrue(self.config_path.with_name("config.json.bak").exists())

        learn.teach(self.config_path, category="Code", destination="{Documents}\\Code",
                    keyword="firebase config", extension=".yaml")
        rule = load_settings(self.config_path).rules[0]
        self.assertEqual(rule.keywords, ("google services", "firebase config"))
        self.assertEqual(rule.extensions, (".json", ".yaml"))

        organizer = Organizer(load_settings(self.config_path))
        move = organizer.plan([_write(self.inbox / "google-services (2).json", "{}")])[0]
        self.assertEqual(move.classification.category, "Code")
        self.assertEqual(move.classification.source, "local rule")

    def test_teach_rejects_an_empty_keyword(self) -> None:
        with self.assertRaises(ValueError):
            learn.teach(self.config_path, category="Code", destination="{Documents}\\Code", keyword=" ")
        self.assertEqual(config_store.read_raw(self.config_path)["rules"], [])


if __name__ == "__main__":
    unittest.main()
