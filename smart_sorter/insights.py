"""All-time numbers drawn from the move/undo history log."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


@dataclass
class Insights:
    files_moved: int = 0
    files_undone: int = 0
    batches: int = 0
    by_category: Counter = field(default_factory=Counter)
    by_classifier: Counter = field(default_factory=Counter)
    by_month: list[tuple[str, int]] = field(default_factory=list)
    top_folders: list[tuple[str, int]] = field(default_factory=list)
    first_seen: str = ""

    @property
    def files_kept(self) -> int:
        return self.files_moved - self.files_undone

    @property
    def top_category(self) -> str:
        return self.by_category.most_common(1)[0][0] if self.by_category else "—"


def _local(timestamp: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(timestamp))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone()


def _month_keys(now: datetime, count: int) -> list[str]:
    keys: list[str] = []
    year, month = now.year, now.month
    for _ in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(keys))


def summarize(records: Iterable[dict[str, object]], *, months: int = 6, now: datetime | None = None) -> Insights:
    records = list(records)
    undone = {record.get("operation_id") for record in records if record.get("event") == "undo"}
    # An older version stepping aside isn't a newly organized file.
    moves = [record for record in records if record.get("event") == "move" and record.get("role") != "older-version"]
    kept = [record for record in moves if record.get("operation_id") not in undone]
    result = Insights(
        files_moved=len(moves),
        files_undone=len(moves) - len(kept),
        batches=len({record.get("batch_id") for record in kept}),
        by_category=Counter(str(record.get("category", "Other")) for record in kept),
        by_classifier=Counter(str(record.get("classifier", "unknown")) for record in kept),
    )
    month_counts: Counter = Counter()
    folders: Counter = Counter()
    earliest: datetime | None = None
    for record in kept:
        when = _local(record.get("timestamp", ""))
        if when is not None:
            month_counts[f"{when.year:04d}-{when.month:02d}"] += 1
            earliest = when if earliest is None or when < earliest else earliest
        destination = str(record.get("destination", ""))
        if destination:
            folders[str(Path(destination).parent)] += 1
    reference = now or datetime.now().astimezone()
    result.by_month = [(key, month_counts.get(key, 0)) for key in _month_keys(reference, months)]
    result.top_folders = folders.most_common(5)
    result.first_seen = earliest.strftime("%d %b %Y") if earliest else ""
    return result
