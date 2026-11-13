"""Small, UI-independent text helpers shared by the desktop app and CLI."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Iterable

from .models import PlannedMove


AGE_UNITS: dict[str, int] = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
LARGE_FILE_BYTES = 100 * 1024 * 1024


def format_size(size: int | None) -> str:
    if size is None:
        return ""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"  # pragma: no cover - the loop always returns


def age_to_seconds(value: int, unit: str) -> int:
    return value * AGE_UNITS.get(unit, 1)


def parse_timestamp(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone()


def format_local_time(value: object) -> str:
    when = parse_timestamp(value)
    return when.strftime("%a %d %b %Y, %H:%M") if when else str(value)


def relative_time(value: object, *, now: datetime | None = None) -> str:
    when = parse_timestamp(value)
    if when is None:
        return ""
    seconds = int(((now or datetime.now().astimezone()) - when).total_seconds())
    if seconds < 45:
        return "just now"
    for limit, size, unit in ((3600, 60, "min"), (86400, 3600, "h"), (86400 * 30, 86400, "d")):
        if seconds < limit:
            return f"{max(1, seconds // size)} {unit} ago"
    months = seconds // (86400 * 30)
    return f"{months} mo ago" if months < 12 else f"{months // 12} y ago"


def format_mtime(timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    try:
        return datetime.fromtimestamp(timestamp).strftime("%d %b %Y %H:%M")
    except (OSError, OverflowError, ValueError):  # dates before 1970 on Windows
        return ""


def batch_status(count: int, undone: int) -> str:
    if undone <= 0:
        return "Kept"
    if undone >= count:
        return "Undone"
    return f"Partly undone ({undone}/{count})"


def plan_breakdown(moves: Iterable[PlannedMove], sizes: dict | None = None) -> tuple[Counter, int, int]:
    """Return (files per category, total bytes, distinct destination folders)."""
    movable = [move for move in moves if move.note != "duplicate skipped"]
    counts = Counter(move.classification.category for move in movable)
    total = sum((sizes or {}).get(move.source, 0) or 0 for move in movable)
    folders = len({move.destination.parent for move in movable})
    return counts, total, folders


def confirm_text(moves: list[PlannedMove], sizes: dict | None = None) -> str:
    counts, total, folders = plan_breakdown(moves, sizes)
    count = sum(counts.values())
    lines = [f"Organize {count} file{'s' if count != 1 else ''} ({format_size(total)})?", ""]
    for category, number in counts.most_common(8):
        lines.append(f"   {category} · {number}")
    if len(counts) > 8:
        lines.append(f"   …and {len(counts) - 8} more categories")
    lines += ["", f"They'll go into {folders} folder{'s' if folders != 1 else ''}. "
              "You can undo this batch anytime from Activity."]
    return "\n".join(lines)
