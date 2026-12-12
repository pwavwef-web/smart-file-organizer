from __future__ import annotations

import hashlib
import fnmatch
import json
import logging
import os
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
from .destinations import RenderContext, resolve_destination, split_root
from .extractors import extract_text
from . import fileops, versions
from .folder_match import FolderGroup, look_alike_groups
from .models import Classification, PlannedMove
from .versions import CopyStack


log = logging.getLogger(__name__)

_COMPONENT_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

ProgressCallback = Callable[[int, int, Path], None]
IN_USE = "Open in another program"
# History log -> (size, mtime) just after this process appended a whole line.
# Only touched while fileops.history_lock is held.
_CLEAN_TAILS: dict[str, tuple[int, int]] = {}


def _ends_with_newline(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            handle.seek(-1, os.SEEK_END)
            return handle.read(1) == b"\n"
    except OSError:
        return False  # an extra blank line is harmless; a glued record is not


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


def file_digest(path: Path | str, *, should_cancel: Callable[[], bool] | None = None,
                on_bytes: Callable[[int], None] | None = None) -> str | None:
    """SHA-256 of a file read in 1 MiB chunks; None when it can't be read.

    ``should_cancel`` is checked between chunks (raises ScanCancelled) and
    ``on_bytes`` hears how many bytes each chunk held.
    """
    try:
        hasher = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                if should_cancel is not None and should_cancel():
                    raise ScanCancelled()
                hasher.update(chunk)
                if on_bytes is not None:
                    on_bytes(len(chunk))
        return hasher.hexdigest()
    except OSError:
        return None


_digest = file_digest


def partial_digest(path: Path | str, edge: int = 64 * 1024) -> str | None:
    """A quick fingerprint: SHA-256 of the size plus the first and last ``edge`` bytes."""
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            hasher = hashlib.sha256(str(size).encode())
            hasher.update(handle.read(edge))
            if size > 2 * edge:
                handle.seek(size - edge)
                hasher.update(handle.read(edge))
            elif size > edge:
                hasher.update(handle.read())
        return hasher.hexdigest()
    except OSError:
        return None


def _folders_below(base: Path, depth: int) -> Iterable[Path]:
    """``base`` and its subfolders down to ``depth`` levels (hidden ones skipped)."""
    level = [base]
    for _ in range(depth + 1):
        following: list[Path] = []
        for directory in level:
            yield directory
            try:
                following.extend(Path(entry.path) for entry in os.scandir(directory)
                                 if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."))
            except OSError:
                continue
        level = following


def _remove_empty_tree(folder: Path) -> int:
    """Delete ``folder`` and the folders inside it that hold nothing at all."""
    removed = 0
    # walk_dirs never enters (or offers) a junction or symlink, so a link to
    # a folder elsewhere is neither emptied nor removed.
    for directory in sorted(fileops.walk_dirs(folder), key=lambda p: len(p.parts), reverse=True):
        try:
            if not any(directory.iterdir()):
                directory.rmdir()
                removed += 1
        except OSError:
            continue
    try:
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            removed += 1
    except OSError:
        pass
    return removed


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
        # Files plan() couldn't look at (a damaged photo, an odd date): (path, why).
        self.last_plan_errors: list[tuple[Path, str]] = []

    def discover(self, folder: Path, *, recursive: bool, minimum_age: int = 0) -> list[Path]:
        if not folder.exists():
            return []
        iterator: Iterable[Path] = fileops.walk_files(folder) if recursive else folder.iterdir()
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
                # No minimum age means every file counts: a file written this instant can read a hair
                # newer than "now" (same clock tick, float rounding), and one from a PC with a fast
                # clock can be dated ahead. Neither may be skipped when no age was asked for.
                if minimum_age > 0 and now - path.stat().st_mtime < minimum_age:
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
        name = versions.described_name(source.name, classification.title) if classification.title else source.name
        try:
            return resolve_destination(
                classification.destination,
                name,
                root_map=self.settings.locations,
                default_root=self.settings.default_location,
                ctx=ctx,
            )
        except (KeyError, ValueError):
            # A malformed template must never crash sorting; land it safely.
            return self.settings.locations["Library"] / "Other" / name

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
            elif target not in reserved and self._is_version(target):
                # Same name, different content: a newer (or older) version.
                if versions.modified(source) >= versions.modified(target):
                    reserved.add(target)
                    return PlannedMove(source, target, classification,
                                       note="newer version (older one kept in Older versions)", displace=target)
                final = _available_path(versions.older_versions_dir(target)
                                        / versions.stamped_name(target, versions.modified(source)))
                note = "older version -> Older versions"
            else:
                final = _available_path(target)  # name clash, different content
        while final in reserved:
            final = _available_path(final.with_name(f"{final.stem} (planned){final.suffix}"))
        reserved.add(final)
        return PlannedMove(source, final, classification, note=note)

    def _is_version(self, target: Path) -> bool:
        """Treat a same-named arrival as a new version of ``target``?

        Not for photos, music, videos or generic names (two different
        "download.jpg"s), and not for files already in an Older versions folder.
        """
        return (self.settings.on_name_clash == "versions"
                and versions.is_versionable(target)
                and not versions.in_older_versions(target)
                and target.is_file())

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
        self.last_plan_errors = []
        sources = list(paths)
        for index, source in enumerate(sources):
            if should_cancel is not None and should_cancel():
                raise ScanCancelled()
            if on_progress is not None:
                on_progress(index, len(sources), source)
            try:
                source = source.resolve()
                classification = self._review_floor(self.classifier.classify(source, extract_text(source)))
                target = self._resolve_target(source, classification)

                # Already sorted: destination folder is where the file already lives.
                if target.parent == source.parent:
                    self.last_skipped_in_place += 1
                    continue
                move = self._finalize(source, classification, target, reserved)
            except ScanCancelled:
                raise
            except Exception as exc:
                # One odd file (a damaged photo, a strange date) is left where
                # it is; it must never stop every other file from being sorted.
                log.warning("Left %s alone: %s", source, exc, exc_info=True)
                self.last_plan_errors.append((source, str(exc) or type(exc).__name__))
                continue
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
            if fileops.in_use(item.source):
                # Open in another program: say so now, before an older version
                # steps aside or a copy is made for nothing.
                self.last_failures.append((item, IN_USE))
                continue
            aside = self._step_aside(item, batch_id)
            destination = _available_path(item.destination)
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                fileops.move_file(item.source, destination)
            except OSError as exc:
                # A cross-volume move copies first; never leave a stray copy
                # behind when deleting the original failed.
                reason = exc.strerror or str(exc)
                if item.source.exists() and destination.exists() and not fileops.discard_copy(destination):
                    reason += f" (a copy was left at {destination})"
                    log.error("Couldn't remove the partial copy %s", destination)
                if aside is not None:
                    self._step_back(aside)
                self.last_failures.append((item, reason))
                continue
            if item.displace is not None and aside is None:
                item = replace(item, note="name taken; kept both")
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
            except Exception:
                # Never leave a moved file without an undo record: put it back
                # (and the older version it displaced) before surfacing the failure.
                fileops.move_file(destination, item.source)
                if aside is not None:
                    self._step_back(aside)
                raise
            applied = item if destination == item.destination else replace(item, destination=destination)
            results.append(applied)
        return batch_id, results

    def _step_aside(self, item: PlannedMove, batch_id: str) -> dict[str, object] | None:
        """Move the older version at ``item.displace`` into Older versions and log it.

        Returns the log record, or None when there was nothing to move or it
        could not be moved (the arrival then gets a numbered name instead).
        """
        old = item.displace
        if old is None or not old.is_file() or os.path.normcase(str(old)) != os.path.normcase(str(item.destination)):
            return None
        try:
            aside = _available_path(versions.older_versions_dir(old) / versions.stamped_name(old))
            aside.parent.mkdir(parents=True, exist_ok=True)
            fileops.move_file(old, aside)
        except OSError:
            return None
        record = {
            "event": "move",
            "operation_id": str(uuid.uuid4()),
            "batch_id": batch_id,
            "timestamp": _utc_now(),
            "source": str(old),
            "destination": str(aside),
            "category": item.classification.category,
            "reason": f"Older version, replaced by a newer {item.source.name}"[:160],
            "classifier": "versions",
            "note": "older version",
            "role": "older-version",
        }
        try:
            self._append_log(record)
        except Exception:
            fileops.move_file(aside, old)
            raise
        return record

    def _step_back(self, record: dict[str, object]) -> None:
        """Undo a step-aside whose newer version then failed to move in."""
        try:
            fileops.move_file(Path(str(record["destination"])), Path(str(record["source"])))
        except OSError:
            log.error("Couldn't return the older version %s to %s", record["destination"], record["source"])
            return
        try:
            self._append_log({"event": "undo", "operation_id": record["operation_id"],
                              "batch_id": record["batch_id"], "timestamp": _utc_now(),
                              "from": str(record["destination"]), "restored_to": str(record["source"])})
        except Exception:
            # It is back under its own name; an undo of this batch later just
            # reports it as no longer in Older versions.
            log.error("Couldn't record returning %s", record["source"], exc_info=True)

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
        restored, warnings = self._undo_records(batch, records, undone)
        return batch_id, restored, warnings

    def undo_operations(self, operation_ids: Iterable[str]) -> tuple[int, list[str]]:
        """Put single files back (Find's *Put back*): undo just these moves."""
        wanted = {str(item) for item in operation_ids}
        records = self._read_log()
        undone = {record.get("operation_id") for record in records if record.get("event") == "undo"}
        chosen = [record for record in records if record.get("event") == "move"
                  and record.get("operation_id") in wanted and record.get("operation_id") not in undone]
        return self._undo_records(chosen, records, undone)

    @staticmethod
    def _later_moves(index: int, records: list[dict[str, object]], undone: set[object]) -> list[dict[str, object]]:
        """Live moves that carried the file of ``records[index]`` on after it
        landed (a newer version pushing it into Older versions, a folder merge…)."""
        record = records[index]
        chain: list[dict[str, object]] = []
        where = os.path.normcase(str(record.get("destination", "")))
        for later in records[index + 1:]:
            if (later.get("event") == "move" and later.get("operation_id") not in undone
                    and os.path.normcase(str(later.get("source", ""))) == where):
                chain.append(later)
                where = os.path.normcase(str(later.get("destination", "")))
        return chain

    @staticmethod
    def _refilled(index: int, place: Path, records: list[dict[str, object]], undone: set[object],
                  chain: list[dict[str, object]]) -> bool:
        """Did a later, still-live move put a *different* file at ``place``?

        A move never lands on an existing file, so a later arrival there means
        this file had left (deleted, recycled, moved by hand) before it came.
        """
        key = os.path.normcase(str(place))
        ours = {item.get("operation_id") for item in chain}
        return any(later.get("event") == "move" and later.get("operation_id") not in undone
                   and later.get("operation_id") not in ours
                   and os.path.normcase(str(later.get("destination", ""))) == key
                   for later in records[index + 1:])

    def _undo_records(self, batch: list[dict[str, object]], records: list[dict[str, object]],
                      undone: set[object]) -> tuple[int, list[str]]:
        positions = {id(record): index for index, record in enumerate(records)}
        restored = 0
        warnings: list[str] = []
        for record in reversed(batch):
            batch_id = record.get("batch_id")
            if record.get("operation_id") in undone:
                continue  # already handled as part of another file's chain
            source = Path(str(record["source"]))
            destination = Path(str(record["destination"]))
            index = positions.get(id(record))
            chain = self._later_moves(index, records, undone) if index is not None else []
            if chain:
                # The file moved on since (whatever sits at its old spot now is
                # another file): bring it back from where it is now.
                destination = Path(str(chain[-1]["destination"]))
            replaced = index is not None and self._refilled(index, destination, records, undone, chain)
            if replaced or not destination.exists():
                warnings.append(f"Replaced since by another file, left alone: {destination}" if replaced
                                else f"Missing sorted file: {destination}")
                # Record it as handled so a file we can no longer restore does
                # not keep this batch "live" and block undo of older batches.
                self._append_log(
                    {
                        "event": "undo",
                        "operation_id": record["operation_id"],
                        "batch_id": batch_id,
                        "timestamp": _utc_now(),
                        "status": "replaced" if replaced else "missing",
                        "from": str(destination),
                    }
                )
                undone.add(record.get("operation_id"))
                continue
            if fileops.in_use(destination):
                warnings.append(f"Couldn't put back {destination.name}: it's open in another program. "
                                "Close it and undo again.")
                continue
            restore_to = _available_path(source)
            try:
                restore_to.parent.mkdir(parents=True, exist_ok=True)
                fileops.move_file(destination, restore_to)
            except OSError as exc:
                # Open in another program, most likely. Leave this one sorted
                # and live, so undoing the batch again later puts it back.
                if destination.exists() and restore_to.exists():
                    fileops.discard_copy(restore_to)
                warnings.append(f"Couldn't put back {destination.name}: {exc.strerror or exc}. "
                                "Close it and undo again.")
                continue
            # Only now that the file is back: close the later moves it went
            # through, so they aren't undone twice.
            for later in chain:
                undone.add(later.get("operation_id"))
                self._append_log({"event": "undo", "operation_id": later["operation_id"],
                                  "batch_id": later.get("batch_id"), "timestamp": _utc_now(),
                                  "status": "followed", "from": str(later.get("destination", ""))})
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
            undone.add(record.get("operation_id"))
            restored += 1
        return restored, warnings

    def history(self, limit: int = 10, *, kinds: tuple[str, ...] = ("move",)) -> list[dict[str, object]]:
        """Batches, newest first. ``kinds`` picks the events: "move" (sorts and
        merges, the default), "recycle" (Storage clean-ups), "clean" (deep
        clean) and/or "offload" (moved to Google Drive)."""
        all_records = self._read_log()
        undone = {record.get("operation_id") for record in all_records if record.get("event") == "undo"}
        records = [record for record in all_records if record.get("event") in kinds]
        batches: dict[str, dict[str, object]] = {}
        for record in records:
            batch_id = str(record.get("batch_id", "unknown"))
            kind = str(record.get("event"))
            batch = batches.setdefault(
                batch_id,
                {
                    "batch_id": batch_id,
                    "timestamp": record.get("timestamp", ""),
                    "count": 0,
                    "undone": 0,
                    "categories": {},
                    "kind": kind,
                    "bytes": 0,
                },
            )
            batch["timestamp"] = record.get("timestamp", batch["timestamp"])
            try:
                files = max(1, int(record.get("files", 1) or 1)) if kind == "clean" else 1
            except (TypeError, ValueError):
                files = 1
            batch["count"] = int(batch["count"]) + files
            if kind in ("recycle", "clean", "offload"):
                try:
                    batch["bytes"] = int(batch["bytes"]) + int(record.get("size", 0) or 0)
                except (TypeError, ValueError):
                    pass
            if record.get("operation_id") in undone:
                batch["undone"] = int(batch["undone"]) + 1
            categories = batch["categories"]
            if isinstance(categories, dict):
                category = str(record.get("category", "Other"))
                categories[category] = int(categories.get(category, 0)) + 1
        ordered = sorted(batches.values(), key=lambda item: str(item.get("timestamp", "")), reverse=True)
        return ordered[: max(1, limit)]

    def batch_records(self, batch_id: str, *, kinds: tuple[str, ...] = ("move",)) -> list[dict[str, object]]:
        """Every file in one batch, each marked with whether it was undone."""
        records = self._read_log()
        undone = {record.get("operation_id") for record in records if record.get("event") == "undo"}
        return [
            {**record, "undone": record.get("operation_id") in undone}
            for record in records
            if record.get("event") in kinds and record.get("batch_id") == batch_id
        ]

    def newest_batch(self) -> dict[str, object] | None:
        """The batch an "undo the last thing" request means: the newest of the
        live sort batches and the Storage clean-ups, deep cleans and moves to
        Google Drive (which can't be undone here)."""
        records = self._read_log()
        undone = {record.get("operation_id") for record in records if record.get("event") == "undo"}
        newest: dict[str, object] | None = None
        for record in records:
            event = record.get("event")
            if event in ("recycle", "clean", "offload") or (event == "move" and record.get("operation_id") not in undone):
                newest = record
        if newest is None:
            return None
        return {"batch_id": str(newest.get("batch_id")), "kind": str(newest.get("event")),
                "timestamp": newest.get("timestamp", "")}

    def records(self) -> list[dict[str, object]]:
        return self._read_log()

    def append_record(self, record: dict[str, object]) -> None:
        """Add one line to the history log (Storage clean-ups use this)."""
        self._append_log(record)

    def log_writable(self) -> bool:
        try:
            self.settings.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.settings.log_file.open("a", encoding="utf-8"):
                pass
            return True
        except OSError:
            return False

    def remove_empty_folders(self, folder: Path) -> int:
        """Delete empty subfolders left behind under a scanned folder.

        The scanned folder itself, anything inside the library, and folders
        holding hidden files are always kept.
        """
        if not folder.is_dir():
            return 0
        removed = 0
        for directory in sorted(fileops.walk_dirs(folder), key=lambda p: len(p.parts), reverse=True):
            try:
                if _is_below(directory, self.settings.library_root):
                    continue
                if any(directory.iterdir()):
                    continue
                directory.rmdir()
                removed += 1
            except OSError:
                continue
        return removed

    def _sorting_bases(self) -> list[Path]:
        """The fixed part of every category's destination, e.g. Documents\\General."""
        bases: dict[str, Path] = {}
        templates = [rule.destination for rule in self.settings.rules] + list(GENERIC_DESTINATIONS.values())
        for template in templates:
            root, subpath = split_root(template)
            try:
                base = self.settings.locations[root if root is not None else self.settings.default_location]
            except KeyError:
                continue
            for part in subpath.replace("/", "\\").split("\\"):
                if not part or "{" in part:
                    break
                base = base / part
            bases.setdefault(os.path.normcase(str(base)), base)
        return list(bases.values())

    def look_alike_folders(self, *, depth: int = 2) -> list[FolderGroup]:
        """Near-twin folders ("Action Plan" / "Action Plans") where files get sorted.

        Looks inside each category's folder and a few levels below it, so
        dated layouts such as Screenshots\\2026\\<topic> are covered too.
        """
        seen: set[str] = set()
        groups: list[FolderGroup] = []
        for base in self._sorting_bases():
            for directory in _folders_below(base, depth):
                key = os.path.normcase(str(directory))
                if key in seen:
                    continue
                seen.add(key)
                groups.extend(look_alike_groups(directory))
        return groups

    def copy_stacks(self, *, depth: int = 3) -> list[CopyStack]:
        """Old numbered pile-ups ("Report (1).docx", "Report (2).docx"…) where files get sorted."""
        stacks: list[CopyStack] = []
        for directory in versions.walk_folders(self._sorting_bases(), depth=depth):
            stacks.extend(versions.copy_stacks(directory))
        return stacks

    def plan_stack(self, stack: CopyStack) -> list[PlannedMove]:
        """Moves that give the newest copy the plain name and file the rest in Older versions."""
        moves: list[PlannedMove] = []
        for source, destination, role in stack.moves():
            classification = Classification(
                category="Versions",
                destination=str(destination.parent),
                confidence=1.0,
                reason=(f"Newest copy of {stack.plain_name} takes the plain name" if role == "newest version"
                        else f"Older copy of {stack.plain_name}"),
                source="versions",
            )
            moves.append(PlannedMove(source, destination, classification, note=role))
        return moves

    def plan_merge(self, keep: Path, others: Iterable[Path], *, reserved: set[Path] | None = None) -> list[PlannedMove]:
        """Moves that empty each of ``others`` into ``keep``, keeping inner folders."""
        reserved = set() if reserved is None else reserved
        moves: list[PlannedMove] = []
        for other in others:
            classification = Classification(
                category="Folder merge",
                destination=str(keep),
                confidence=1.0,
                reason=f"Merged look-alike folder '{other.name}' into '{keep.name}'",
                source="folder merge",
            )
            # walk_files skips junctions and symlinks: a link to a shared folder
            # is not part of this folder, so its files are never pulled in.
            files = sorted((path for path in fileops.walk_files(other) if not path.is_symlink()),
                           key=lambda path: str(path).casefold())
            for source in files:
                moves.append(self._finalize(source, classification, keep / source.relative_to(other), reserved))
        return moves

    def merge_folders(self, merges: Iterable[tuple[Path, Iterable[Path]]],
                      stacks: Iterable[CopyStack] = ()) -> tuple[str, list[PlannedMove], int]:
        """Fold each (keep, look-alikes) pair together, and stack numbered
        copies, as one undoable batch.

        Returns (batch id, moves made, empty folders removed). Files that could
        not be moved are in ``last_failures`` and their folder is left behind.
        """
        cleaned = [(keep, [other for other in others if other.is_dir() and other.resolve() != keep.resolve()])
                   for keep, others in merges]
        reserved: set[Path] = set()
        self.last_duplicates = 0
        moves = [move for keep, others in cleaned for move in self.plan_merge(keep, others, reserved=reserved)]
        for stack in stacks:
            if all(member.is_file() for member in stack.members):
                moves.extend(self.plan_stack(stack))
        batch_id, results = self.apply(moves)
        removed = sum(_remove_empty_tree(other) for _, others in cleaned for other in others)
        return batch_id, results, removed

    def _append_log(self, record: dict[str, object]) -> None:
        self.settings.log_file.parent.mkdir(parents=True, exist_ok=True)
        newline = os.linesep.encode("ascii")  # same line endings as the text-mode writes before 2.0.1
        try:
            line = json.dumps(record, ensure_ascii=False).encode("utf-8") + newline
        except UnicodeEncodeError:
            # A name with a lone surrogate (legal on NTFS, not in UTF-8):
            # \u escapes keep the record valid and read back to the same path.
            line = json.dumps(record, ensure_ascii=True).encode("ascii") + newline
        path = self.settings.log_file
        key = os.path.normcase(str(path))
        with fileops.history_lock(path):
            try:
                info = path.stat()
                signature = (info.st_size, info.st_mtime_ns)
            except FileNotFoundError:
                signature = (0, 0)
            # A crash or power cut mid-write can leave a half line at the end.
            # Start on a fresh line so this record isn't glued onto it and lost.
            # Only peek when someone else wrote last: reading a just-written
            # file is slow (antivirus scans it), so our own clean tail is remembered.
            if signature[0] and _CLEAN_TAILS.get(key) != signature and not _ends_with_newline(path):
                line = newline + line
            with path.open("ab") as handle:
                handle.write(line)
            try:
                info = path.stat()
                _CLEAN_TAILS[key] = (info.st_size, info.st_mtime_ns)
            except OSError:
                _CLEAN_TAILS.pop(key, None)

    def _read_log(self) -> list[dict[str, object]]:
        if not self.settings.log_file.exists():
            return []
        records: list[dict[str, object]] = []
        # errors="replace": one damaged line must not hide the whole history.
        with self.settings.log_file.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
        return records
