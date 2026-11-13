"""Background auto-tidy loop used by the desktop app."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .config import Settings
from .models import PlannedMove
from .organizer import Organizer

# A file that keeps failing (open in Word all afternoon) is retried next
# round, then after 2, 4, 8… intervals, but never less often than this.
RETRY_CAP_SECONDS = 30 * 60


@dataclass
class TidyRound:
    batch_id: str | None
    moves: list[PlannedMove] = field(default_factory=list)
    failures: list[tuple[PlannedMove, str]] = field(default_factory=list)
    error: str | None = None
    skipped: list[tuple[Path, str]] = field(default_factory=list)  # files that couldn't be read
    scheduled: bool = False  # a one-off scheduled tidy rather than a round of auto-tidy


def fresh_files(files: list[Path], seen: dict[str, tuple[int, int]]) -> list[Path]:
    """Files that are new or changed since the last round (updates ``seen``)."""
    fresh: list[Path] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        signature = (stat.st_size, stat.st_mtime_ns)
        key = str(path)
        if seen.get(key) != signature:
            seen[key] = signature
            fresh.append(path)
    return fresh


def put_back_files(records: list[dict[str, object]]) -> dict[str, float]:
    """Files someone put back with undo: normalised path -> when (seconds since 1970)."""
    restored: dict[str, float] = {}
    for record in records:
        if record.get("event") != "undo" or not record.get("restored_to"):
            continue
        try:
            when = datetime.fromisoformat(str(record.get("timestamp", ""))).timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        restored[os.path.normcase(str(record["restored_to"]))] = when
    return restored


class AutoTidy:
    """Poll the inbox folders and move settled files, one batch per round.

    ``on_round`` is called from the worker thread, so callers must hand the
    result to their UI thread themselves. ``lock`` serialises moves with any
    other code that changes files (manual organize, undo).
    """

    def __init__(
        self,
        settings: Settings,
        on_round: Callable[[TidyRound], None],
        *,
        lock: threading.Lock | None = None,
    ) -> None:
        self.settings = settings
        self.on_round = on_round
        self.lock = lock or threading.Lock()
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()  # "check now" without waiting for the interval
        self.thread: threading.Thread | None = None
        self.seen: dict[str, tuple[int, int]] = {}
        self.retry: dict[str, tuple[int, float]] = {}  # path -> (failures so far, monotonic time to try again)
        self.put_back_cache: tuple[tuple[int, int], dict[str, float]] | None = None
        self.next_run = 0.0

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self.stop_event.clear()
        self.wake_event.clear()
        self.thread = threading.Thread(target=self._loop, name="auto-tidy", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()

    def poke(self) -> None:
        """Check the inbox folders now instead of at the next interval."""
        self.wake_event.set()

    def seconds_until_next(self) -> int:
        return max(0, int(round(self.next_run - time.monotonic())))

    def _release_due_retries(self) -> None:
        now = time.monotonic()
        for key, (_, due) in list(self.retry.items()):
            if not Path(key).exists():
                del self.retry[key]
            elif now >= due:
                self.seen.pop(key, None)  # look at it again this round

    def _note_failures(self, failures: list[tuple[PlannedMove, str]]) -> None:
        now = time.monotonic()
        for failed, _ in failures:
            key = str(failed.source)
            count = self.retry.get(key, (0, 0.0))[0] + 1
            delay = 0.0 if count == 1 else min(self.settings.scan_interval_seconds * 2 ** (count - 1),
                                                RETRY_CAP_SECONDS)
            self.retry[key] = (count, now + delay)
            if delay == 0:
                self.seen.pop(key, None)

    def _put_back(self, organizer: Organizer) -> dict[str, float]:
        """Undo history, re-read only when the log has changed."""
        try:
            stat = self.settings.log_file.stat()
        except OSError:
            return {}
        key = (stat.st_mtime_ns, stat.st_size)
        if self.put_back_cache is None or self.put_back_cache[0] != key:
            self.put_back_cache = (key, put_back_files(organizer.records()))
        return self.put_back_cache[1]

    @staticmethod
    def _left_alone(path: Path, put_back: dict[str, float]) -> bool:
        """Put back with undo and not changed since: the person wants it where it is."""
        when = put_back.get(os.path.normcase(str(path)))
        if when is None:
            return False
        try:
            # Undo keeps the file's own (older) date, so anything newer was edited or re-downloaded.
            return path.stat().st_mtime <= when
        except OSError:
            return False

    def run_once(self) -> TidyRound:
        organizer = Organizer(self.settings)
        self._release_due_retries()
        files: list[Path] = []
        for folder in self.settings.inbox_folders:
            files.extend(organizer.discover(
                folder, recursive=self.settings.recursive, minimum_age=self.settings.minimum_age_seconds))
        fresh = fresh_files(files, self.seen)
        if fresh:
            put_back = self._put_back(organizer)
            fresh = [path for path in fresh if not self._left_alone(path, put_back)]
        if not fresh:
            return TidyRound(batch_id=None)
        try:
            moves = [move for move in organizer.plan(fresh) if move.note != "duplicate skipped"]
            skipped = list(organizer.last_plan_errors)  # stay in `seen`: tried again once they change
            if not moves:
                return TidyRound(batch_id=None, skipped=skipped)
            with self.lock:
                batch_id, results = organizer.apply(moves)
        except Exception:
            # A file put back after a failed round keeps its size and mtime;
            # forget it so the next round tries again.
            for path in fresh:
                self.seen.pop(str(path), None)
            raise
        for moved in results:
            self.retry.pop(str(moved.source), None)
        self._note_failures(organizer.last_failures)
        return TidyRound(batch_id=batch_id, moves=results, failures=list(organizer.last_failures),
                         skipped=skipped)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                result = self.run_once()
            except Exception as exc:  # Keep watching; report the problem.
                result = TidyRound(batch_id=None, error=str(exc))
            if result.batch_id or result.error or result.skipped:
                self.on_round(result)
            self.next_run = time.monotonic() + self.settings.scan_interval_seconds
            self.wake_event.wait(self.settings.scan_interval_seconds)
            self.wake_event.clear()


def tidy_once(settings: Settings, *, lock: threading.Lock | None = None) -> TidyRound:
    """Sort the inbox folders once, by auto-tidy's rules: settled files only, nothing put back with undo."""
    try:
        result = AutoTidy(settings, lambda round_: None, lock=lock).run_once()
    except Exception as exc:  # reported to the person, like a round of auto-tidy
        result = TidyRound(batch_id=None, error=str(exc))
    result.scheduled = True
    return result
