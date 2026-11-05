from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from smart_sorter.config import load_settings
from smart_sorter.folder_match import best_match, find_existing, look_alike_groups, similarity
from smart_sorter.organizer import Organizer


class SimilarityTests(unittest.TestCase):
    def test_twins_match(self) -> None:
        for a, b in (("Action Plan", "Action Plans"), ("Academic", "Academics"), ("Policies", "Policy"),
                     ("Classes", "Class"), ("Movies", "Movie"), ("Course Work", "Coursework"),
                     ("action-plans", "Action Plans"), ("Academic Documents", "Academic"),
                     ("Organisation", "Organization"), ("Recieved Letters", "Received Letters"),
                     ("Project Reports", "project report"), ("Q&A", "Q and A")):
            with self.subTest(a=a, b=b):
                self.assertGreaterEqual(similarity(a, b), 0.9)

    def test_different_topics_stay_apart(self) -> None:
        for a, b in (("Contract", "Contact"), ("Contracts", "Contacts"), ("Recipes", "Receipts"),
                     ("Project Plan", "Project Proposal"), ("Environmental Plan", "Environmental Project"),
                     ("Academic", "Academic Papers"), ("Evaluation Forms", "Evaluations"), ("Status", "Statu"),
                     ("Lines", "Lin"), ("2026-01", "2026-02"), ("Analysis", "Analyses")):
            with self.subTest(a=a, b=b):
                self.assertLess(similarity(a, b), 0.9)

    def test_exact_name_beats_twin(self) -> None:
        self.assertEqual(best_match("Academic", ["Academics", "Academic"]), "Academic")
        self.assertIsNone(best_match("Travel", ["Academic", "Action Plans"]))


class FolderTreeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.parent = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _folder(self, name: str, files: int = 0) -> Path:
        folder = self.parent / name
        folder.mkdir()
        for index in range(files):
            (folder / f"file{index}.txt").write_text("x", encoding="utf-8")
        return folder

    def test_fullest_twin_wins(self) -> None:
        self._folder("Academic", files=5)
        self._folder("Academics", files=1)
        self.assertEqual(find_existing(self.parent, "Academics"), "Academic")
        self.assertEqual(find_existing(self.parent, "academic"), "Academic")
        self.assertIsNone(find_existing(self.parent, "Assignments"))

    def test_planned_names_count(self) -> None:
        self.assertEqual(find_existing(self.parent, "Action Plans", planned=["Action Plan"]), "Action Plan")

    def test_groups_pick_the_fullest_keeper(self) -> None:
        self._folder("Action Plan", files=1)
        self._folder("Action Plans")
        self._folder("Banner", files=1)
        self._folder("Banners", files=7)
        self._folder("Assignments", files=2)
        groups = {group.keep: group.others for group in look_alike_groups(self.parent)}
        self.assertEqual(groups, {"Action Plan": ("Action Plans",), "Banners": ("Banner",)})


class _GeminiTree(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.library = self.root / "library"
        self.documents = self.root / "Documents"
        self.config = {
            "inbox_folders": [str(self.inbox)],
            "library_root": str(self.library),
            "locations": {"Documents": str(self.documents), "Pictures": str(self.root / "Pictures"),
                          "Videos": str(self.root / "Videos"), "Music": str(self.root / "Music")},
            "log_file": str(self.root / "history.jsonl"),
            "gemini": {"enabled": True, "suggest_subfolder": True},
            "notifications": {"enabled": False},
            "rules": [],
        }

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _organizer(self, **gemini: object) -> Organizer:
        config = {**self.config, "gemini": {**self.config["gemini"], **gemini}}
        path = self.root / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        organizer = Organizer(load_settings(path))
        organizer.classifier.api_key = "test-key"
        return organizer

    def _answer(self, organizer: Organizer, subfolder: str, category: str = "Documents") -> None:
        organizer.classifier._gemini_answer = lambda path, text: {
            "category": category, "confidence": 0.9, "reason": "a plan", "subfolder": subfolder}

    def _incoming(self, name: str) -> Path:
        path = self.inbox / name
        path.write_text("hello", encoding="utf-8")
        return path


class GeminiFolderReuseTests(_GeminiTree):
    def test_reuses_existing_twin(self) -> None:
        (self.documents / "General" / "Action Plan").mkdir(parents=True)
        organizer = self._organizer()
        self._answer(organizer, "Action Plans")
        move = organizer.plan([self._incoming("plan.docx")])[0]
        self.assertEqual(move.destination.parent.name, "Action Plan")
        self.assertIn("existing folder: Action Plan", move.classification.reason)

    def test_new_topic_gets_new_folder(self) -> None:
        (self.documents / "General" / "Action Plan").mkdir(parents=True)
        organizer = self._organizer()
        self._answer(organizer, "Assignments")
        move = organizer.plan([self._incoming("essay.docx")])[0]
        self.assertEqual(move.destination.parent.name, "Assignments")
        self.assertIn("new folder: Assignments", move.classification.reason)

    def test_one_preview_never_plans_twins(self) -> None:
        organizer = self._organizer()
        answers = iter(["Action Plan", "Action Plans"])
        organizer.classifier._gemini_answer = lambda path, text: {
            "category": "Documents", "confidence": 0.9, "reason": "a plan", "subfolder": next(answers)}
        moves = organizer.plan([self._incoming("a.docx"), self._incoming("b.docx")])
        self.assertEqual({move.destination.parent.name for move in moves}, {"Action Plan"})

    def test_switch_off_keeps_suggested_name(self) -> None:
        (self.documents / "General" / "Action Plan").mkdir(parents=True)
        organizer = self._organizer(reuse_similar_folders=False)
        self._answer(organizer, "Action Plans")
        move = organizer.plan([self._incoming("plan.docx")])[0]
        self.assertEqual(move.destination.parent.name, "Action Plans")

    def test_prompt_lists_existing_folders(self) -> None:
        (self.documents / "General" / "Action Plan").mkdir(parents=True)
        organizer = self._organizer()
        prompt = organizer.classifier._build_prompt(self._incoming("plan.docx"), "")
        self.assertIn('"Documents": ["Action Plan"]', prompt)


class MergeTests(_GeminiTree):
    def test_merge_moves_files_and_undo_restores(self) -> None:
        general = self.documents / "General"
        keep = general / "Banners"
        other = general / "Banner"
        keep.mkdir(parents=True)
        for name in ("a.png", "c.png", "d.png", "e.png"):
            (keep / name).write_text(name, encoding="utf-8")
        (other / "inner").mkdir(parents=True)
        (other / "a.png").write_text("different", encoding="utf-8")
        (other / "inner" / "b.png").write_text("b", encoding="utf-8")
        organizer = self._organizer()

        groups = organizer.look_alike_folders()
        self.assertEqual([(group.keep, group.others) for group in groups], [("Banners", ("Banner",))])

        batch_id, moves, removed = organizer.merge_folders([groups[0].merge])
        self.assertEqual(len(moves), 2)
        self.assertFalse(other.exists())
        self.assertEqual(removed, 2)
        self.assertEqual((keep / "a (1).png").read_text(encoding="utf-8"), "different")
        self.assertTrue((keep / "inner" / "b.png").exists())
        self.assertEqual(organizer.look_alike_folders(), [])

        _, restored, _ = organizer.undo_batch(batch_id)
        self.assertEqual(restored, 2)
        self.assertEqual((other / "a.png").read_text(encoding="utf-8"), "different")
        self.assertTrue((other / "inner" / "b.png").exists())

    def test_empty_twins_are_just_removed(self) -> None:
        general = self.documents / "General"
        (general / "Project Report").mkdir(parents=True)
        (general / "Project Reports").mkdir(parents=True)
        organizer = self._organizer()
        group = organizer.look_alike_folders()[0]
        _, moves, removed = organizer.merge_folders([group.merge])
        self.assertEqual((moves, removed), ([], 1))
        self.assertEqual([path.name for path in general.iterdir()], [group.keep])

    def test_merge_all_is_one_batch(self) -> None:
        for name in ("Audit", "Audits", "Diagram", "Diagrams"):
            folder = self.documents / "PDFs" / name
            folder.mkdir(parents=True)
            (folder / f"{name}.pdf").write_text(name, encoding="utf-8")
        organizer = self._organizer()
        groups = organizer.look_alike_folders()
        self.assertEqual(len(groups), 2)
        self.assertEqual(sum(group.files_to_move for group in groups), 2)
        batch_id, moves, _ = organizer.merge_folders(group.merge for group in groups)
        self.assertEqual(len(moves), 2)
        self.assertEqual(len(organizer.history()), 1)
        _, restored, _ = organizer.undo_batch(batch_id)
        self.assertEqual(restored, 2)
        self.assertEqual(len(organizer.look_alike_folders()), 2)


if __name__ == "__main__":
    unittest.main()
