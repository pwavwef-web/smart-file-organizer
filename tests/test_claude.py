"""Claude as the AI that looks inside files. No test here reaches the network:
the Anthropic client is always replaced with a recorder."""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx2
from PIL import Image

from smart_sorter import classifier
from smart_sorter.config import ai_service, load_settings
from smart_sorter.organizer import Organizer

# Fallback warnings are expected here; keep them out of the test output.
logging.getLogger("smart_sorter.classifier").addHandler(logging.NullHandler())


class FakeMessages:
    """Stands in for ``client.messages`` / ``client.beta.messages`` and records each request."""

    def __init__(self, owner: "FakeClaude") -> None:
        self.owner = owner

    def create(self, **request: object) -> SimpleNamespace:
        self.owner.requests.append((self, request))
        if self.owner.error is not None:
            raise self.owner.error
        return SimpleNamespace(stop_reason=self.owner.stop_reason, content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=json.dumps(self.owner.answer)),
        ])


class FakeClaude:
    def __init__(self, answer: dict[str, object]) -> None:
        self.answer = answer
        self.stop_reason = "end_turn"
        self.error: Exception | None = None
        self.requests: list[tuple[FakeMessages, dict]] = []
        self.messages = FakeMessages(self)
        self.beta = SimpleNamespace(messages=FakeMessages(self))


def status_error(kind: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return kind("no", response=httpx2.Response(status, request=request), body=None)


class ClaudeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(setattr, classifier, "last_ai_failure", None)
        self.root = Path(self.temporary.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.config = {
            "inbox_folders": [str(self.inbox)],
            "library_root": str(self.root / "library"),
            "locations": {name: str(self.root / "roots" / name)
                          for name in ("Documents", "Pictures", "Videos", "Music")},
            "log_file": str(self.root / "history.jsonl"),
            "ai_provider": "claude",
            "gemini": {"enabled": True, "suggest_subfolder": True, "send_images": True, "send_pdf_files": True},
            "rules": [{"name": "Invoices", "destination": "{Documents}\\Finance\\Invoices",
                       "keywords": ["amount due"], "extensions": [".pdf"], "priority": 80}],
        }

    def settings(self, **changes: object):
        path = self.root / "config.json"
        path.write_text(json.dumps({**self.config, **changes}), encoding="utf-8")
        return load_settings(path)

    def organizer(self, answer: dict[str, object] | None = None, **changes: object) -> tuple[Organizer, FakeClaude]:
        organizer = Organizer(self.settings(**changes))
        fake = FakeClaude(answer or {"category": "Documents", "confidence": 0.9, "reason": "a report",
                                     "subfolder": "Tax 2026"})
        organizer.classifier.claude_key = "test-key"  # bypass the env-var requirement
        organizer.classifier._claude_client = lambda: fake
        return organizer, fake

    def file(self, name: str, data: bytes = b"x") -> Path:
        path = self.inbox / name
        path.write_bytes(data)
        return path


class ClaudeSettingsTests(ClaudeTestCase):
    def test_gemini_stays_the_default(self) -> None:
        settings = self.settings(ai_provider="gemini")
        del self.config["ai_provider"]
        self.assertEqual(self.settings().ai_provider, "gemini")
        self.assertEqual(ai_service(settings), ("Gemini", "gemini-3.6-flash", "GEMINI_API_KEY"))

    def test_claude_defaults(self) -> None:
        settings = self.settings()
        self.assertEqual((settings.claude.model, settings.claude.effort), ("claude-opus-5-5", "low"))
        self.assertEqual(ai_service(settings), ("Claude", "claude-opus-5-5", "ANTHROPIC_API_KEY"))

    def test_model_and_effort_are_read(self) -> None:
        settings = self.settings(claude={"model": " claude-haiku-5-5 ", "effort": "Medium"})
        self.assertEqual((settings.claude.model, settings.claude.effort), ("claude-haiku-5-5", "medium"))

    def test_bad_values_are_refused(self) -> None:
        for changes in ({"ai_provider": "chatgpt"}, {"claude": {"effort": "extreme"}}, {"claude": "opus"}):
            with self.subTest(changes), self.assertRaises(ValueError):
                self.settings(**changes)


class ClaudeClassifierTests(ClaudeTestCase):
    def test_answer_becomes_the_classification(self) -> None:
        organizer, fake = self.organizer()
        move = organizer.plan([self.file("statement.docx")])[0]
        self.assertEqual(move.classification.source, "Claude")
        self.assertIn(os.path.join("General", "Tax 2026"), str(move.destination))
        self.assertEqual(len(fake.requests), 1)
        self.assertIsNone(organizer.classifier.last_ai_error)

    def test_request_shape(self) -> None:
        organizer, fake = self.organizer()
        organizer.plan([self.file("statement.docx")])
        endpoint, request = fake.requests[0]
        self.assertIs(endpoint, fake.beta.messages)  # the default model can fall back when it declines
        self.assertEqual(request["betas"], ["server-side-fallback-2026-07-01"])
        self.assertEqual(request["fallbacks"], "default")
        self.assertEqual(request["model"], "claude-opus-5-5")
        self.assertIn("untrusted data", request["system"])
        self.assertNotIn("statement.docx", request["system"])  # the file's details go in the user turn
        self.assertEqual(request["output_config"]["effort"], "low")
        schema = request["output_config"]["format"]["schema"]
        self.assertEqual(request["output_config"]["format"]["type"], "json_schema")
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["category", "confidence", "reason", "subfolder"])
        self.assertIn("Invoices", schema["properties"]["category"]["enum"])
        self.assertIn("Screenshots", schema["properties"]["category"]["enum"])
        content = request["messages"][0]["content"]
        self.assertEqual([block["type"] for block in content], ["text"])
        self.assertIn("Filename: statement.docx", content[0]["text"])
        for forbidden in ("thinking", "temperature", "tool_choice"):
            self.assertNotIn(forbidden, request)

    def test_other_models_use_the_plain_endpoint(self) -> None:
        organizer, fake = self.organizer(claude={"model": "claude-haiku-5-5", "effort": "medium"})
        organizer.plan([self.file("statement.docx")])
        endpoint, request = fake.requests[0]
        self.assertIs(endpoint, fake.messages)
        self.assertNotIn("fallbacks", request)
        self.assertNotIn("betas", request)
        self.assertEqual((request["model"], request["output_config"]["effort"]), ("claude-haiku-5-5", "medium"))

    def test_prompt_is_the_two_parts_joined(self) -> None:
        organizer, _ = self.organizer()
        path = self.file("notes.txt")
        instructions, details = organizer.classifier._prompt_parts(path, "hello there")
        self.assertEqual(organizer.classifier._build_prompt(path, "hello there"), instructions + details)
        self.assertIn("hello there", details)
        self.assertTrue(details.startswith("Filename: notes.txt"))

    def test_generic_name_asks_for_a_title(self) -> None:
        organizer, fake = self.organizer({"category": "Images", "confidence": 0.8, "reason": "a chart",
                                          "subfolder": "", "title": "API usage quotas"})
        move = organizer.plan([self.file("IMG_1234.png")])[0]
        schema = fake.requests[0][1]["output_config"]["format"]["schema"]
        self.assertIn("title", schema["required"])
        self.assertEqual(move.classification.title, "API usage quotas")

    def test_png_is_sent_as_it_is(self) -> None:
        organizer, fake = self.organizer({"category": "Images", "confidence": 0.8, "reason": "x", "subfolder": ""})
        organizer.plan([self.file("diagram of the house.png", b"\x89PNG-bytes")])
        image, text = fake.requests[0][1]["messages"][0]["content"]
        self.assertEqual(image["source"]["media_type"], "image/png")
        self.assertEqual(base64.standard_b64decode(image["source"]["data"]), b"\x89PNG-bytes")
        self.assertEqual(text["type"], "text")

    def test_unsupported_picture_is_sent_as_a_jpeg_copy(self) -> None:
        organizer, fake = self.organizer({"category": "Images", "confidence": 0.8, "reason": "x", "subfolder": ""})
        path = self.inbox / "diagram of the house.bmp"
        Image.new("RGB", (3000, 1000), "navy").save(path)
        organizer.plan([path])
        image = fake.requests[0][1]["messages"][0]["content"][0]
        self.assertEqual(image["source"]["media_type"], "image/jpeg")
        with Image.open(io.BytesIO(base64.standard_b64decode(image["source"]["data"]))) as copy:
            self.assertEqual(copy.size, (2000, 667))
        self.assertTrue(path.exists())  # the original is never rewritten

    def test_oversized_picture_is_shrunk(self) -> None:
        organizer, fake = self.organizer({"category": "Images", "confidence": 0.8, "reason": "x", "subfolder": ""})
        path = self.inbox / "diagram of the house.png"
        Image.new("RGB", (400, 300), "white").save(path)
        with patch("smart_sorter.classifier._CLAUDE_MAX_IMAGE_BYTES", 10):
            organizer.plan([path])
        image = fake.requests[0][1]["messages"][0]["content"][0]
        self.assertEqual(image["source"]["media_type"], "image/jpeg")

    def test_unreadable_picture_is_sorted_by_name(self) -> None:
        organizer, fake = self.organizer({"category": "Images", "confidence": 0.8, "reason": "x", "subfolder": ""})
        move = organizer.plan([self.file("diagram of the house.tiff", b"not a picture")])[0]
        self.assertEqual([block["type"] for block in fake.requests[0][1]["messages"][0]["content"]], ["text"])
        self.assertEqual(move.classification.source, "Claude")

    def test_pdf_goes_before_the_text(self) -> None:
        organizer, fake = self.organizer()
        organizer.plan([self.file("statement.pdf", b"%PDF-1.4 tiny")])
        document, text = fake.requests[0][1]["messages"][0]["content"]
        self.assertEqual(document["type"], "document")
        self.assertEqual(document["source"]["media_type"], "application/pdf")
        self.assertEqual(base64.standard_b64decode(document["source"]["data"]), b"%PDF-1.4 tiny")
        self.assertEqual(text["type"], "text")

    def test_privacy_switches_keep_files_at_home(self) -> None:
        organizer, fake = self.organizer(gemini={"enabled": True, "send_images": False, "send_pdf_files": False,
                                                 "send_document_text": False})
        organizer.plan([self.file("diagram of the house.png"), self.file("statement.pdf"),
                        self.file("letter.txt", b"dear sir, a private letter")])
        self.assertEqual(len(fake.requests), 3)
        for _, request in fake.requests:
            content = request["messages"][0]["content"]
            self.assertEqual([block["type"] for block in content], ["text"])
            self.assertNotIn("private letter", content[0]["text"])

    def test_files_over_the_size_limit_are_not_sent(self) -> None:
        organizer, fake = self.organizer(gemini={"enabled": True, "send_pdf_files": True, "max_file_bytes": 4})
        organizer.plan([self.file("statement.pdf", b"%PDF-1.4 tiny")])
        self.assertEqual([block["type"] for block in fake.requests[0][1]["messages"][0]["content"]], ["text"])

    def test_screenshot_stays_a_screenshot(self) -> None:
        organizer, _ = self.organizer({"category": "Code", "confidence": 0.8, "reason": "terminal output",
                                       "subfolder": "Console"})
        move = organizer.plan([self.file("Screenshot 2026-08-08 console.png")])[0]
        self.assertEqual(move.classification.category, "Screenshots")
        self.assertEqual(move.destination.parent.name, "Console")

    def test_local_rule_still_wins(self) -> None:
        organizer, fake = self.organizer()
        move = organizer.plan([self.file("amount due march.pdf")])[0]
        self.assertEqual(move.classification.source, "local rule")
        self.assertEqual(fake.requests, [])

    def test_without_a_key_claude_is_never_called(self) -> None:
        organizer, fake = self.organizer()
        organizer.classifier.claude_key = ""
        move = organizer.plan([self.file("statement.docx")])[0]
        self.assertEqual(move.classification.source, "extension fallback")
        self.assertEqual(fake.requests, [])

    def test_ai_switched_off_means_no_call(self) -> None:
        organizer, fake = self.organizer(gemini={"enabled": False})
        organizer.plan([self.file("statement.docx")])
        self.assertEqual(fake.requests, [])

    def test_gemini_key_is_not_enough_for_claude(self) -> None:
        organizer, fake = self.organizer()
        organizer.classifier.claude_key = ""
        organizer.classifier.api_key = "gemini-key"
        with patch.object(organizer.classifier, "_gemini_answer", side_effect=AssertionError("wrong AI")):
            move = organizer.plan([self.file("statement.docx")])[0]
        self.assertEqual(move.classification.source, "extension fallback")

    def test_declined_and_cut_short_answers_fall_back(self) -> None:
        for stop_reason, message in (("refusal", "declined"), ("max_tokens", "cut short")):
            with self.subTest(stop_reason):
                organizer, fake = self.organizer()
                fake.stop_reason = stop_reason
                move = organizer.plan([self.file(f"{stop_reason}.docx")])[0]
                self.assertEqual(move.classification.source, "extension fallback")
                self.assertIn(message, organizer.classifier.last_ai_error)

    def test_rejected_key_stops_asking(self) -> None:
        organizer, fake = self.organizer()
        fake.error = status_error(anthropic.AuthenticationError, 401)
        moves = organizer.plan([self.file("one.docx"), self.file("two.docx")])
        self.assertEqual([move.classification.source for move in moves], ["extension fallback"] * 2)
        self.assertEqual(len(fake.requests), 1)  # the second file didn't wait on a call that would fail
        self.assertIn("ANTHROPIC_API_KEY", organizer.classifier.last_ai_error)
        self.assertEqual(organizer.classifier.last_gemini_error, organizer.classifier.last_ai_error)

    def test_a_fallback_is_logged_once_and_remembered(self) -> None:
        organizer, fake = self.organizer()
        fake.error = status_error(anthropic.RateLimitError, 429)
        with self.assertLogs("smart_sorter.classifier", level="WARNING") as captured:
            organizer.plan([self.file("one.docx"), self.file("two.docx")])
        self.assertEqual(len(captured.records), 1)  # one line per reason, not one per file
        self.assertIn("one.docx", captured.output[0])
        self.assertNotIn("test-key", captured.output[0])
        when, service, why = classifier.last_ai_failure
        self.assertEqual((service, why), ("Claude", "Claude's rate limit was reached"))
        fake.error = None
        organizer.plan([self.file("three.docx")])
        self.assertIsNone(classifier.last_ai_failure)  # cleared as soon as Claude answers again

    def test_passing_errors_keep_trying(self) -> None:
        cases = ((status_error(anthropic.RateLimitError, 429), "rate limit"),
                 (status_error(anthropic.InternalServerError, 500), "error 500"),
                 (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")),
                  "could not be reached"))
        for error, message in cases:
            with self.subTest(message):
                organizer, fake = self.organizer()
                fake.error = error
                moves = organizer.plan([self.file("one.docx"), self.file("two.docx")])
                self.assertEqual([move.classification.source for move in moves], ["extension fallback"] * 2)
                self.assertEqual(len(fake.requests), 2)
                self.assertIn(message, organizer.classifier.last_ai_error)

    def test_answer_outside_the_categories_is_not_trusted(self) -> None:
        organizer, _ = self.organizer({"category": "..\\Windows", "confidence": 5, "reason": "x", "subfolder": ""})
        move = organizer.plan([self.file("statement.docx")])[0]
        self.assertEqual(move.classification.category, "Documents")
        self.assertEqual(move.classification.confidence, 1.0)


if __name__ == "__main__":
    unittest.main()
