from __future__ import annotations

import hashlib
import fnmatch
import json
import re
import shutil
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from .classifier import GENERIC_DESTINATIONS, FileClassifier
from .config import Settings
from .dates import capture_datetime
from .destinations import RenderContext, resolve_destination
from .extractors import extract_text
from .models import PlannedMove


_COMPONENT_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

ProgressCallback = Callable[[int, int, Path], None]


class ScanCancelled(Exception):
    """Raised from plan() when the caller asks to stop part-way through."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_below(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _safe_component(value: str) -> str:
    cleaned = _COMPONENT_RE.sub("", value).strip().strip(".")
    return cleaned or "Other"


def _available_path(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({counter}){path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _digest(path: Path) -> str | None:
    try:
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return None


def _same_content(a: Path, b: Path) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
    except OSError:
        return False
    digest_a = _digest(a)
    return digest_a is not None and digest_a == _digest(b)


class Organizer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.classifier = FileClassifier(settings)
        self.last_skipped_in_place = 0
        self.last_duplicates = 0
        self.last_failures: list[tuple[PlannedMove, str]] = []

    def discover(self, folder: Path, *, recursive: bool, minimum_age: int = 0) -> list[Path]:
        if not folder.exists():
            return []
        iterator: Iterable[Path] = folder.rglob("*") if recursive else folder.iterdir()
        now = time.time()
        files: list[Path] = []
        for path in iterator:
            try:
                if not path.is_file() or path.is_symlink() or path.name.startswith("~$"):
                    continue
                if not self.settings.include_hidden and path.name.startswith("."):
                    continue
                if path.suffix.casefold() in self.settings.ignored_extensions:
                    continue
                if any(
                    fnmatch.fnmatch(path.name.casefold(), pattern)
                    or fnmatch.fnmatch(str(path).casefold(), pattern)
                    for pattern in self.settings.ignore_patterns
                ):
                    continue
                if _is_below(path, self.settings.library_root):
                    continue
                if now - path.stat().st_mtime < minimum_age:
                    continue
                files.append(path.resolve())
            except OSError:
                continue
        return sorted(files, key=lambda item: str(item).casefold())

    def _resolve_target(self, source: Path, classification) -> Path:
        ctx = RenderContext(
            when=capture_datetime(source),
            ext=source.suffix,
            category=classification.category,
            source=classification.source,
        )
        try:
            return resolve_destination(
                classification.destination,
                source.name,
                root_map=self.settings.locations,
                default_root=self.settings.default_location,
                ctx=ctx,
            )
        except (KeyError, ValueError):
            # A malformed template must never crash sorting; land it safely.
            return self.settings.locations["Library"] / "Other" / source.name

    def _review_floor(self, classification):
        if classification.confidence >= self.settings.minimum_confidence:
            return classification
        return replace(
            classification,
            destination=self.settings.review_location,
            reason=(
                f"{classification.reason}; below "
                f"{self.settings.minimum_confidence:.0%} confidence floor"
            )[:160],
        )

    def _finalize(self, source: Path, classification, target: Path, reserved: set[Path]) -> PlannedMove:
        """Apply duplicate policy and clash handling to one resolved target."""
        note = ""
        final = target
        if target.exists():
            if _same_content(source, target):
                self.last_duplicates += 1
                policy = self.settings.on_duplicate
                if policy == "skip":
                    return PlannedMove(source, target, classification, note="duplicate skipped")
                if policy == "separate":
                    dup_dir = (
                        self.settings.locations["Library"]
                        / "Duplicates"
                        / _safe_component(classification.category)
                    )
                    final = _available_path(dup_dir / source.name)
                    note = "duplicate -> Duplicates"
                else:  # version
                    final = _available_path(target)
                    note = "duplicate (kept copy)"
            else:
                final = _available_path(target)  # name clash, different content
        while final in reserved:
            final = _available_path(final.with_name(f"{final.stem} (planned){final.suffix}"))
        reserved.add(final)
        return PlannedMove(source, final, classification, note=note)

    def plan(
        self,
        paths: Iterable[Path],
        *,
        on_progress: ProgressCallback | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[PlannedMove]:
        planned: list[PlannedMove] = []
        reserved: set[Path] = set()
        self.last_skipped_in_place = 0
        self.last_duplicates = 0
        sources = list(paths)
        for index, source in enumerate(sources):
            if should_cancel is not None and should_cancel():
                raise ScanCancelled()
            if on_progress is not None:
                on_progress(index, len(sources), source)
            source = source.resolve()
            classification = self._review_floor(self.classifier.classify(source, extract_text(source)))
            target = self._resolve_target(source, classification)

            # Already sorted: destination folder is where the file already lives.
            if target.parent == source.parent:
                self.last_skipped_in_place += 1
                continue
            move = self._finalize(source, classification, target, reserved)
            planned.append(move)
        if on_progress is not None and sources:
            on_progress(len(sources), len(sources), sources[-1])
        return planned

    def categories(self) -> list[str]:
        """Every category a file can be filed under: custom rules first."""
        names = [rule.name for rule in self.settings.rules]
        return names + [name for name in GENERIC_DESTINATIONS if name not in names]

    def retarget(self, move: PlannedMove, category: str, *, reserved: set[Path] | None = None) -> PlannedMove:
        """Re-plan one file under a category the person picked by hand."""
        destination = self.classifier._destination_for_category(category)
        if destination is None:
            raise ValueError(f"Unknown category: {category}")
        classification = replace(
            move.classification,
            category=category,
            destination=destination,
            confidence=1.0,
            reason="Category chosen by you",
            source="manual",
        )
        target = self._resolve_target(move.source, classification)
        if target.parent == move.source.parent:
            raise ValueError(f"{move.source.name} already lives in the {category} folder")
        return self._finalize(move.source, classification, target, set(reserved or ()))

    def explain(self, path: Path) -> PlannedMove:
        """Classify one file without moving it, including files already in place."""
        source = path.resolve()
        classification = self._review_floor(self.classifier.classify(source, extract_text(source)))
        target = self._resolve_target(source, classification)
        if target.parent == source.parent:
            return PlannedMove(source, target, classification, note="already in place")
        return self._finalize(source, classification, target, set())

    def apply(
        self,
        moves: Iterable[PlannedMove],
        *,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[str, list[PlannedMove]]:
        """Move the planned files and return what actually happened.

        The result mirrors the input so callers can report the truth:
        skip-policy duplicates are passed through unmoved (note
        "duplicate skipped"), and every moved item carries its *actual*
        destination, which may differ from the planned one when a name
        clash appears between planning and applying. A file that cannot be
        moved (locked, permission denied) is recorded in ``last_failures``
        and the rest of the batch carries on.
        """
        batch_id = str(uuid.uuid4())
        results: list[PlannedMove] = []
        self.last_failures = []
        items = list(moves)
        for index, item in enumerate(items):
            if on_progress is not None:
                on_progress(index, len(items), item.source)
            if item.note == "duplicate skipped":
                results.append(item)
                continue
            if not item.source.exists():
                continue
            destination = _available_path(item.destination)
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item.source), str(destination))
            except OSError as exc:
                # A cross-volume move copies first; never leave a stray copy
                # behind when deleting the original failed.
                if item.source.exists() and destination.exists():
                    try:
                        destination.unlink()
                    except OSError:
                        pass
                self.last_failures.append((item, exc.strerror or str(exc)))
                continue
            record = {
                "event": "move",
                "operation_id": str(uuid.uuid4()),
                "batch_id": batch_id,
                "timestamp": _utc_now(),
                "source": str(item.source),
                "destination": str(destination),
                "category": item.classification.category,
                "reason": item.classification.reason,
                "classifier": item.classification.source,
                "note": item.note,
            }
            try:
                self._append_log(record)
            except OSError:
                # Never leave a moved file without an undo record: put it back
                # before surfacing the failure so state stays consistent.
                shutil.move(str(destination), str(item.source))
                raise
            applied = item if destination == item.destination else replace(item, destination=destination)
            results.append(applied)
        return batch_id, results

    def undo_last_batch(self) -> tuple[str | None, int, list[str]]:
        return self.undo_batch(None)

    def undo_batch(self, batch_id: str | None) -> tuple[str | None, int, list[str]]:
        """Restore one batch (the latest live one when ``batch_id`` is None)."""
        records = self._read_log()
        undone = {record.get("operation_id") for record in records if record.get("event") == "undo"}
        candidates = [
            record
            for record in records
            if record.get("event") == "move" and record.get("operation_id") not in undone
        ]
        if batch_id is not None:
            candidates = [record for record in candidates if record.get("batch_id") == batch_id]
        if not candidates:
            return None, 0, []
        batch_id = str(candidates[-1]["batch_id"])
        batch = [record for record in candidates if record.get("batch_id") == batch_id]
        restored = 0
        warnings: list[str] = []
        for record in reversed(batch):
            source = Path(str(record["source"]))
            destination = Path(str(record["destination"]))
            if not destination.exists():
                warnings.append(f"Missing sorted file: {destination}")
                # Record it as handled so a file we can no longer restore does
                # not keep this batch "live" and block undo of older batches.
                self._append_log(
                    {
                        "event": "undo",
                        "operation_id": record["operation_id"],
                        "batch_id": batch_id,
                        "timestamp": _utc_now(),
                        "status": "missing",
                        "from": str(destination),
                    }
                )
                continue
            restore_to = _available_path(source)
            restore_to.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(destination), str(restore_to))
            self._append_log(
                {
                    "event": "undo",
                    "operation_id": record["operation_id"],
                    "batch_id": batch_id,
                    "timestamp": _utc_now(),
                    "from": str(destination),
                    "restored_to": str(restore_to),
                }
            )
            restored += 1
        return batch_id, restored, warnings

    def history(self, limit: int = 10) -> list[dict[str, object]]:
        all_records = self._read_log()
        undone = {record.get("operation_id") for record in all_records if record.get("event") == "undo"}
        records = [record for record in all_records if record.get("event") == "move"]
        batches: dict[str, dict[str, object]] = {}
        for record in records:
            batch_id = str(record.get("batch_id", "unknown"))
            batch = batches.setdefault(
                batch_id,
                {
                    "batch_id": batch_id,
                    "timestamp": record.get("timestamp", ""),
                    "count": 0,
                    "undone": 0,
                    "categories": {},
                },
            )
            batch["timestamp"] = record.get("timestamp", batch["timestamp"])
            batch["count"] = int(batch["count"]) + 1
            if record.get("operation_id") in undone:
                batch["undone"] = int(batch["undone"]) + 1
            categories = batch["categories"]
            if isinstance(categories, dict):
                category = str(record.get("category", "Other"))
                categories[category] = int(categories.get(category, 0)) + 1
        ordered = sorted(batches.values(), key=lambda item: str(item.get("timestamp", "")), reverse=True)
        return ordered[: max(1, limit)]

    def batch_records(self, batch_id: str) -> list[dict[str, object]]:
        """Every file moved in one batch, each marked with whether it was undone."""
        records = self._read_log()
        undone = {record.get("operation_id") for record in records if record.get("event") == "undo"}
        return [
            {**record, "undone": record.get("operation_id") in undone}
            for record in records
            if record.get("event") == "move" and record.get("batch_id") == batch_id
        ]

    def records(self) -> list[dict[str, object]]:
        return self._read_log()

    def remove_empty_folders(self, folder: Path) -> int:
        """Delete empty subfolders left behind under a scanned folder.

        The scanned folder itself, anything inside the library, and folders
        holding hidden files are always kept.
        """
        if not folder.is_dir():
            return 0
        removed = 0
        for directory in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            try:
                if directory.is_symlink() or _is_below(directory, self.settings.library_root):
                    continue
                if any(directory.iterdir()):
                    continue
                directory.rmdir()
                removed += 1
            except OSError:
                continue
        return removed

    def _append_log(self, record: dict[str, object]) -> None:
        self.settings.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.settings.log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _read_log(self) -> list[dict[str, object]]:
        if not self.settings.log_file.exists():
            return []
        records: list[dict[str, object]] = []
        with self.settings.log_file.open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return records
