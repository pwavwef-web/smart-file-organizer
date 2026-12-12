"""Find any file the organizer has touched, and where it is now.

The history log records every move, undo and Recycle Bin clean-up. Replaying
it follows each file from where it arrived to where it lives today, through
later moves (a newer version pushing it into Older versions, a folder merge,
a re-sort) and undos, so *Find* can answer "where did my file go?" by any of
the names it has had.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

STATE_SORTED = "sorted"
STATE_PUT_BACK = "put back"
STATE_RECYCLED = "recycled"
STATE_MISSING = "missing"
STATE_CLOUD = "in Google Drive"

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass
class Trail:
    """One file's journey through the history log."""
    path: Path                       # where it should be now
    names: list[str] = field(default_factory=list)   # every name it has had, oldest first
    first_seen: Path | None = None   # where it was when first sorted
    category: str = ""
    reason: str = ""
    timestamp: str = ""              # last time it moved
    state: str = STATE_SORTED
    operation_id: str = ""           # the move that put it at ``path`` (for Put back)
    batch_id: str = ""
    moves: int = 0
    link: str = ""                   # where it is in Google Drive, when it was moved there
    cloud_id: str = ""               # the move to Google Drive (for bringing it back)
    _haystack: str = ""

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def can_put_back(self) -> bool:
        return self.state == STATE_SORTED and bool(self.operation_id)

    def haystack(self) -> str:
        if not self._haystack:
            parts = [*self.names, self.category, str(self.path.parent)]
            if self.first_seen is not None:
                parts.append(str(self.first_seen.parent))
            self._haystack = " ".join(parts).casefold()
        return self._haystack


def _key(path: str | Path) -> str:
    return os.path.normcase(str(path))


def build_index(records: Iterable[dict[str, object]]) -> list[Trail]:
    """Replay the history log into one trail per file, newest activity first."""
    at: dict[str, Trail] = {}          # current location -> trail
    by_operation: dict[str, Trail] = {}
    trails: list[Trail] = []
    for record in records:
        event = record.get("event", "move")
        if event == "move":
            source, destination = str(record.get("source", "")), str(record.get("destination", ""))
            if not destination:
                continue
            trail = at.pop(_key(source), None) if source else None
            if trail is None:
                trail = Trail(path=Path(destination), first_seen=Path(source) if source else None)
                if source:
                    trail.names.append(Path(source).name)
                trails.append(trail)
            trail.path = Path(destination)
            if trail.path.name not in trail.names:
                trail.names.append(trail.path.name)
            if record.get("role") != "older-version" and record.get("classifier") != "versions":
                trail.category = str(record.get("category", "") or trail.category)
                trail.reason = str(record.get("reason", "") or trail.reason)
            elif not trail.category:
                trail.category = str(record.get("category", ""))
            trail.timestamp = str(record.get("timestamp", ""))
            trail.state = STATE_SORTED
            trail.operation_id = str(record.get("operation_id", ""))
            trail.batch_id = str(record.get("batch_id", ""))
            trail.moves += 1
            trail._haystack = ""
            at[_key(destination)] = trail
            by_operation[trail.operation_id] = trail
        elif event == "undo":
            trail = by_operation.get(str(record.get("operation_id", "")))
            if trail is None or record.get("status") == "followed":
                continue
            restored = record.get("restored_to")
            if at.get(_key(trail.path)) is trail:  # another file may have taken the spot since
                at.pop(_key(trail.path))
            if restored:
                trail.path = Path(str(restored))
                trail.state = STATE_PUT_BACK
                if trail.path.name not in trail.names:
                    trail.names.append(trail.path.name)
                at[_key(trail.path)] = trail
            else:
                trail.state = STATE_MISSING
            trail.timestamp = str(record.get("timestamp", trail.timestamp))
            trail.operation_id = ""
            trail._haystack = ""
        elif event in ("recycle", "offload"):
            source = str(record.get("source", ""))
            if not source:
                continue
            trail = at.pop(_key(source), None)
            if trail is None:
                trail = Trail(path=Path(source), names=[Path(source).name], first_seen=Path(source),
                              category=str(record.get("category", "")))
                trails.append(trail)
            if event == "offload":
                trail.state = STATE_CLOUD
                trail.link = str(record.get("link", "") or record.get("remote_path", ""))
                trail.cloud_id = str(record.get("operation_id", ""))
                by_operation[trail.cloud_id] = trail
            else:
                trail.state = STATE_RECYCLED
            trail.timestamp = str(record.get("timestamp", trail.timestamp))
            trail.operation_id = ""
            trail._haystack = ""
        elif event == "cloud-restore":
            trail = by_operation.get(str(record.get("offload_id", "")))
            restored = record.get("restored_to")
            if trail is None or not restored:
                continue
            trail.path = Path(str(restored))
            if trail.path.name not in trail.names:
                trail.names.append(trail.path.name)
            trail.state = STATE_PUT_BACK
            trail.link = trail.cloud_id = ""
            trail.timestamp = str(record.get("timestamp", trail.timestamp))
            trail._haystack = ""
            at[_key(trail.path)] = trail
    trails.sort(key=lambda trail: trail.timestamp, reverse=True)
    return trails


def search(trails: Iterable[Trail], query: str, *, limit: int = 200) -> list[Trail]:
    """Trails matching every word of ``query`` (any name, category or folder).

    Name matches rank above folder or category matches; ties go to the most
    recent. An empty query lists the most recent files.
    """
    words = [word.casefold() for word in _TOKEN.findall(query)]
    if not words:
        return list(trails)[:limit]
    phrase = query.strip().casefold()
    scored: list[tuple[int, int, Trail]] = []
    for order, trail in enumerate(trails):
        haystack = trail.haystack()
        if not all(word in haystack for word in words):
            continue
        names = " ".join(trail.names).casefold()
        current = trail.path.name.casefold()
        if current == phrase or Path(current).stem == phrase:
            score = 0
        elif current.startswith(phrase):
            score = 1
        elif phrase in names:
            score = 2
        elif all(word in names for word in words):
            score = 3
        else:
            score = 4
        scored.append((score, order, trail))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [trail for _, _, trail in scored[:limit]]


def refresh_state(trail: Trail) -> str:
    """Re-check a sorted or put-back file on disk; it may have been moved by hand."""
    if trail.state == STATE_CLOUD:
        return STATE_CLOUD
    if trail.state in (STATE_SORTED, STATE_PUT_BACK) and not trail.path.exists():
        return STATE_MISSING
    return trail.state
