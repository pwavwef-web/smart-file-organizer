"""Watching free space: a daily trend, low-space alerts and what to do about it.

The app samples each drive's free space now and then (cheap: one call per
drive). A day's last sample is kept for 180 days, which gives a trend and a
rough "fills up in about N days" forecast. When a drive gets low the app says
so once a day (more often when it's critical), and the Storage page lists
suggestions — each with how much it would free and one button that does it.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

from .formatting import format_size

GiB = 1024 ** 3
KEEP_DAYS = 180
TREND_DAYS = 30
STATE_NAME = "storage-state.json"
OK, LOW, CRITICAL = "ok", "low", "critical"
REPEAT_HOURS = {LOW: 24, CRITICAL: 6}


def space_level(free: int, total: int, *, low_percent: int = 10) -> str:
    """"ok", "low" or "critical" for a drive with ``free`` of ``total`` bytes.

    Low means under ``low_percent`` free, at least 5 GB and at most 25 GB (a
    2 TB disk with 150 GB left isn't low). Critical is half of that: under
    2–10 GB.
    """
    if total <= 0:
        return OK
    low = max(5 * GiB, min(total * low_percent / 100, 25 * GiB))
    critical = max(2 * GiB, min(total * low_percent / 200, 10 * GiB))
    low = min(low, total * 0.5)
    critical = min(critical, low)
    if free < critical:
        return CRITICAL
    if free < low:
        return LOW
    return OK


@dataclass(frozen=True)
class Forecast:
    per_day: float          # bytes a day (negative: free space shrinking)
    days_left: float | None  # until the drive is full at that rate, when it's shrinking
    days: int               # how many days the trend covers

    def describe(self) -> str:
        if self.days < 3:
            return ""
        if abs(self.per_day) < 50 * 1024 ** 2:
            return "Free space has held steady"
        direction = "less" if self.per_day < 0 else "more"
        text = f"{format_size(abs(int(self.per_day)))} {direction} free each day lately"
        if self.days_left is not None:
            if self.days_left < 1:
                text += " — it could fill up within a day"
            elif self.days_left <= 365:
                text += f" — full in about {int(round(self.days_left))} day{'s' if round(self.days_left) != 1 else ''}"
        return text


@dataclass
class SpaceState:
    """What the app remembers about free space (``storage-state.json`` beside the settings)."""
    samples: dict[str, list[list]] = field(default_factory=dict)   # drive -> [[YYYY-MM-DD, free, total], …]
    alerts: dict[str, dict] = field(default_factory=dict)          # drive -> {"level", "at"}
    last_junk_check: float = 0.0
    last_auto_clean: float = 0.0
    last_junk_bytes: int = 0
    last_scan: float = 0.0

    # --------------------------------------------------------------- trend
    def record(self, key: str, free: int, total: int, *, today: date | None = None) -> None:
        day = (today or date.today()).isoformat()
        by_day = {str(row[0]): row for row in self.samples.get(key, []) if row}
        by_day[day] = [day, int(free), int(total)]  # the day's latest sample wins
        cutoff = ((today or date.today()) - timedelta(days=KEEP_DAYS)).isoformat()
        self.samples[key] = [by_day[name] for name in sorted(by_day) if name >= cutoff]

    def series(self, key: str, *, days: int = TREND_DAYS, today: date | None = None) -> list[tuple[date, int]]:
        cutoff = (today or date.today()) - timedelta(days=days)
        found: list[tuple[date, int]] = []
        for row in self.samples.get(key, []):
            try:
                day = date.fromisoformat(str(row[0]))
                free = int(row[1])
            except (ValueError, TypeError, IndexError):
                continue
            if day >= cutoff:
                found.append((day, free))
        return found

    def forecast(self, key: str, *, today: date | None = None) -> Forecast | None:
        """A straight-line fit through the last month's daily free space."""
        points = self.series(key, today=today)
        if len(points) < 3:
            return None
        first = points[0][0]
        xs = [(day - first).days for day, _ in points]
        ys = [free for _, free in points]
        span = xs[-1] - xs[0]
        if span < 2:
            return None
        mean_x = sum(xs) / len(xs)
        mean_y = sum(ys) / len(ys)
        spread = sum((x - mean_x) ** 2 for x in xs)
        if not spread:
            return None
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / spread
        days_left = ys[-1] / -slope if slope < 0 else None
        return Forecast(slope, days_left, span)

    # -------------------------------------------------------------- alerts
    def should_alert(self, key: str, level: str, *, now: float | None = None) -> bool:
        """True when ``level`` is worth a notification now (not repeated too often)."""
        if level == OK:
            self.alerts.pop(key, None)
            return False
        moment = time.time() if now is None else now
        last = self.alerts.get(key) or {}
        same = last.get("level") == level
        worse = last.get("level") == LOW and level == CRITICAL
        if same and moment - float(last.get("at", 0)) < REPEAT_HOURS[level] * 3600 and not worse:
            return False
        self.alerts[key] = {"level": level, "at": moment}
        return True


def state_path(config_path: Path) -> Path:
    return Path(config_path).with_name(STATE_NAME)


def load_state(path: Path) -> SpaceState:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return SpaceState()
    if not isinstance(raw, dict):
        return SpaceState()
    state = SpaceState()
    samples = raw.get("samples")
    if isinstance(samples, dict):
        state.samples = {str(key): [list(row) for row in rows if isinstance(row, list) and len(row) >= 3]
                         for key, rows in samples.items() if isinstance(rows, list)}
    alerts = raw.get("alerts")
    if isinstance(alerts, dict):
        state.alerts = {str(key): value for key, value in alerts.items() if isinstance(value, dict)}
    for name in ("last_junk_check", "last_auto_clean", "last_scan"):
        value = raw.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            setattr(state, name, float(value))
    value = raw.get("last_junk_bytes")
    if isinstance(value, int) and not isinstance(value, bool):
        state.last_junk_bytes = value
    return state


def save_state(path: Path, state: SpaceState) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"samples": state.samples, "alerts": state.alerts,
                                    "last_junk_check": state.last_junk_check,
                                    "last_auto_clean": state.last_auto_clean,
                                    "last_junk_bytes": state.last_junk_bytes,
                                    "last_scan": state.last_scan}, indent=1), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass  # a convenience: never fail the app over it


# --------------------------------------------------------------------------- suggestions
@dataclass(frozen=True)
class Suggestion:
    key: str
    title: str
    detail: str
    bytes: int = 0
    action: str = ""          # what the button does: "tab:duplicates", "clean:recycle-bin", "scan", "settings:…"
    button: str = ""
    level: str = "tip"        # "warn" sorts first
    icon: str = "spark"


def suggestions(*, drives: Sequence, state: SpaceState | None = None, report=None, junk=None,
                low_percent: int = 10, cloud_ready: bool = False, cloud_candidates: Sequence = (),
                storage_sense: bool | None = None, now: float | None = None,
                windows_old: int = 0) -> list[Suggestion]:
    """What would free the most space, biggest win first (warnings on top)."""
    found: list[Suggestion] = []
    moment = time.time() if now is None else now
    for drive in drives:
        if getattr(drive, "locked", False) or not getattr(drive, "total", 0):
            continue
        level = space_level(drive.free, drive.total, low_percent=low_percent)
        forecast = state.forecast(drive.key) if state is not None else None
        trend = forecast.describe() if forecast else ""
        if level != OK:
            found.append(Suggestion(
                f"low-{drive.key}", f"{drive.title} is {'almost full' if level == CRITICAL else 'running low'}",
                f"{format_size(drive.free)} free of {format_size(drive.total)}." + (f" {trend}." if trend else "")
                + " The suggestions below free up space.", 0, "", "", "warn", "warn"))
        elif forecast is not None and forecast.days_left is not None and forecast.days_left <= 60:
            found.append(Suggestion(f"trend-{drive.key}", f"{drive.title} is filling up",
                                    f"{trend}.", 0, "", "", "warn", "clock"))
    if junk is not None:
        bin_finding = junk.by_key("recycle-bin")
        if bin_finding is not None and bin_finding.bytes >= 50 * 1024 ** 2:
            found.append(Suggestion("bin", "Empty the Recycle Bin",
                                    f"{bin_finding.files:,} deleted item(s) still take up space. Emptying it can't "
                                    "be undone, so have a look first.", bin_finding.bytes, "clean:recycle-bin",
                                    "Review", icon="trash"))
        other = sum(finding.bytes for finding in junk.findings
                    if finding.cleanable and finding.kind.key != "recycle-bin")
        if other >= 20 * 1024 ** 2:
            found.append(Suggestion("junk", "Clear temporary files and caches",
                                    "Leftovers from installers, browsers and apps that they make again when "
                                    "needed.", other, "tab:cleanup", "Clean up", icon="spark"))
        blocked = [finding for finding in junk.findings if finding.blocked.startswith("Close ")
                   and finding.bytes >= 100 * 1024 ** 2]
        if blocked:
            names = ", ".join(finding.kind.app_name for finding in blocked[:3])
            found.append(Suggestion("junk-closed", f"Close {names} to clear {'its' if len(blocked) == 1 else 'their'}"
                                    " cache", "These caches can only be cleared while the app is closed.",
                                    sum(finding.bytes for finding in blocked), "tab:cleanup", "Show",
                                    icon="clock"))
    if report is not None:
        exact = sum(group.reclaimable for group in report.duplicates)
        if exact:
            count = sum(len(group.extras) for group in report.duplicates)
            found.append(Suggestion("duplicates", "Remove duplicate copies",
                                    f"{count:,} extra cop{'y' if count == 1 else 'ies'} of files you already have. "
                                    "One copy of each always stays.", exact, "tab:duplicates:exact", "Review",
                                    icon="copies"))
        folders = sum(group.reclaimable for group in getattr(report, "folders", []))
        if folders:
            count = sum(len(group.extras) for group in report.folders)
            found.append(Suggestion("folders", "Remove copied folders",
                                    f"{count:,} folder(s) are exact copies of other folders.", folders,
                                    "tab:duplicates:folders", "Review", icon="folders"))
        alike = sum(group.reclaimable for group in getattr(report, "similar", []))
        if alike:
            count = len(report.similar)
            found.append(Suggestion("similar", "Look through similar photos",
                                    f"{count:,} set(s) of photos that look the same — resized, re-saved or taken in "
                                    "a burst. You pick what goes.", alike, "tab:duplicates:similar", "Review",
                                    icon="image"))
        old_cutoff = moment - 182 * 86400
        old = [info for info in report.inbox_files if info.last_touched < old_cutoff and info.locked() is None]
        if sum(info.size for info in old) >= 20 * 1024 ** 2:
            found.append(Suggestion("old", "Clear out old downloads",
                                    f"{len(old):,} file(s) in your inbox folders untouched for 6 months or more.",
                                    sum(info.size for info in old), "tab:old", "Review", icon="clock"))
    if cloud_candidates:
        total = sum(info.size for info in cloud_candidates)
        if cloud_ready:
            found.append(Suggestion("cloud", "Move big files you rarely use to Google Drive",
                                    f"{len(cloud_candidates):,} big file(s) you haven't changed in months. They're "
                                    "uploaded and checked before the copy here goes.", total, "tab:cloud", "Choose",
                                    icon="cloud"))
        else:
            found.append(Suggestion("cloud-connect", "Keep big files in Google Drive instead",
                                    f"{len(cloud_candidates):,} big file(s) you haven't changed in months could live "
                                    "in Google Drive. Connect it once to move them.", total, "tab:cloud",
                                    "Connect", icon="cloud"))
    if windows_old:
        found.append(Suggestion("windows-old", "Remove the previous Windows installation",
                                "Windows.old is kept after an upgrade. Windows' own clean-up can remove it "
                                "(needs administrator rights).", windows_old, "windows", "Open settings",
                                icon="storage"))
    if storage_sense is False:
        found.append(Suggestion("storage-sense", "Let Windows clear temporary files by itself",
                                "Storage Sense deletes temporary files and empties old Recycle Bin items on a "
                                "schedule.", 0, "windows", "Turn on", icon="settings"))
    if report is None:
        found.append(Suggestion("scan", "Scan your drives",
                                "Find duplicate copies, copied folders, similar photos and the biggest files. "
                                "Nothing changes until you choose.", 0, "scan", "Scan now", icon="storage"))
    elif state is not None and state.last_scan and moment - state.last_scan > 14 * 86400:
        found.append(Suggestion("rescan", "Scan again", "The last full scan is more than two weeks old.", 0,
                                "scan", "Scan now", icon="storage"))
    found.sort(key=lambda item: (item.level != "warn", -item.bytes, item.key))
    return found


def cloud_candidates(files: Iterable, *, min_bytes: int, untouched_days: int, now: float | None = None,
                     limit: int = 200) -> list:
    """Big files nobody has changed for a while (and that may leave this PC)."""
    moment = time.time() if now is None else now
    cutoff = moment - untouched_days * 86400
    seen: set[str] = set()
    found = []
    for info in files:
        norm = os.path.normcase(info.path)
        if norm in seen or info.size < min_bytes or info.last_touched >= cutoff:
            continue
        if info.locked(duplicate=True) is not None:  # synced, program, protected files stay put
            continue
        seen.add(norm)
        found.append(info)
    found.sort(key=lambda info: -info.size)
    return found[:limit]


def windows_old_size(root: str = "C:\\", *, budget_seconds: float = 2.0) -> int:
    """Roughly how big C:\\Windows.old is (0 if it isn't there). Reads for a moment at most."""
    folder = os.path.join(root, "Windows.old")
    if not os.path.isdir(folder):
        return 0
    started = time.monotonic()
    total = 0
    pending = [folder]
    while pending and time.monotonic() - started < budget_seconds:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return max(total, 1)


def humanize_age(timestamp: float, *, now: float | None = None) -> str:
    if not timestamp:
        return "never"
    seconds = (time.time() if now is None else now) - timestamp
    if seconds < 3600:
        return "just now"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return datetime.fromtimestamp(timestamp).strftime("%d %b")
