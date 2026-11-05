"""Background auto-tidy loop used by the desktop app."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import Settings
from .models import PlannedMove
from .organizer import Organizer


@dataclass
class TidyRound:
    batch_id: str | None
    moves: list[PlannedMove] = field(default_factory=list)
    failures: list[tuple[PlannedMove, str]] = field(default_factory=list)
    error: str | None = None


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

    def run_once(self) -> TidyRound:
        organizer = Organizer(self.settings)
        files: list[Path] = []
        for folder in self.settings.inbox_folders:
            files.extend(organizer.discover(
                folder, recursive=self.settings.recursive, minimum_age=self.settings.minimum_age_seconds))
        fresh = fresh_files(files, self.seen)
        if not fresh:
            return TidyRound(batch_id=None)
        try:
            moves = [move for move in organizer.plan(fresh) if move.note != "duplicate skipped"]
            if not moves:
                return TidyRound(batch_id=None)
            with self.lock:
                batch_id, results = organizer.apply(moves)
        except Exception:
            # A file put back after a failed round keeps its size and mtime;
            # forget it so the next round tries again.
            for path in fresh:
                self.seen.pop(str(path), None)
            raise
        for failed, _ in organizer.last_failures:
            self.seen.pop(str(failed.source), None)  # retry locked files next round
        return TidyRound(batch_id=batch_id, moves=results, failures=list(organizer.last_failures))

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                result = self.run_once()
            except Exception as exc:  # Keep watching; report the problem.
                result = TidyRound(batch_id=None, error=str(exc))
            if result.batch_id or result.error:
                self.on_round(result)
            self.next_run = time.monotonic() + self.settings.scan_interval_seconds
            self.wake_event.wait(self.settings.scan_interval_seconds)
            self.wake_event.clear()
