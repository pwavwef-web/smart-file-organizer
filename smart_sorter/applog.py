"""App log and crash reports for the desktop app.

The windowed exe has no console: ``sys.stdout`` and ``sys.stderr`` are None,
so a traceback from a Tk callback or a worker thread would simply vanish.
``setup`` sends those, and the app's own notes, to a small rotating log in the
user data folder, and asks ``faulthandler`` to record hard crashes there too.
"""
from __future__ import annotations

import faulthandler
import io
import logging
import logging.handlers
import platform
import sys
import threading
from pathlib import Path
from types import TracebackType
from typing import IO

LOG_FOLDER = "logs"
LOG_NAME = "app.log"
CRASH_NAME = "crash.log"
MAX_BYTES = 1_000_000
BACKUPS = 3
FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"

log = logging.getLogger("smart_sorter")
_handler: logging.Handler | None = None
_crash_file: IO[str] | None = None


def log_dir(data_dir: Path) -> Path:
    return data_dir / LOG_FOLDER


def log_path(data_dir: Path, name: str = LOG_NAME) -> Path:
    return log_dir(data_dir) / name


class _LogStream(io.TextIOBase):
    """Stands in for a missing stdout/stderr and forwards whole lines to the log."""

    def __init__(self, level: int) -> None:
        super().__init__()
        self.level = level
        self.buffer_text = ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.buffer_text += text
        while "\n" in self.buffer_text:
            line, self.buffer_text = self.buffer_text.split("\n", 1)
            if line.strip():
                logging.getLogger("smart_sorter.stream").log(self.level, line.rstrip())
        return len(text)

    def flush(self) -> None:
        if self.buffer_text.strip():
            logging.getLogger("smart_sorter.stream").log(self.level, self.buffer_text.rstrip())
        self.buffer_text = ""


def _excepthook(kind: type[BaseException], value: BaseException, tb: TracebackType | None) -> None:
    if issubclass(kind, KeyboardInterrupt):
        sys.__excepthook__(kind, value, tb)
        return
    log.critical("Unhandled error", exc_info=(kind, value, tb))


def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "?"
    log.error("Unhandled error in thread %s", name,
              exc_info=(args.exc_type, args.exc_value, args.exc_traceback))  # type: ignore[arg-type]


def setup(data_dir: Path, *, version: str, level: int = logging.INFO, name: str = LOG_NAME) -> Path | None:
    """Start logging to ``<data_dir>/logs/app.log`` (or ``name``). Safe to call more than once.

    Short-lived helper processes (Explorer's menu) pass their own ``name`` so
    they never hold the app's log open while the app rotates it.
    Returns the log path, or None when the folder can't be written (the app
    then runs without a log rather than not at all).
    """
    global _handler, _crash_file
    path = log_path(data_dir, name)
    if _handler is None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True)
        except OSError:
            return None
        handler.setFormatter(logging.Formatter(FORMAT))
        handler.setLevel(level)
        root = logging.getLogger()
        root.addHandler(handler)
        if root.level == logging.NOTSET or root.level > logging.WARNING:
            root.setLevel(logging.WARNING)  # third-party libraries: warnings and errors only
        log.setLevel(level)
        logging.captureWarnings(True)
        _handler = handler
    if sys.stdout is None:
        sys.stdout = _LogStream(logging.INFO)  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _LogStream(logging.WARNING)  # type: ignore[assignment]
    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    if _crash_file is None:
        try:
            _crash_file = (path.parent / CRASH_NAME).open("a", encoding="utf-8")
            faulthandler.enable(file=_crash_file, all_threads=True)
        except (OSError, RuntimeError, ValueError):
            _crash_file = None
    log.info("Smart File Organizer %s starting (Python %s, %s)", version, platform.python_version(),
             platform.platform())
    return path


def shutdown() -> None:
    """Flush and close the log (the process is about to exit)."""
    global _handler, _crash_file
    if _crash_file is not None:
        try:
            faulthandler.disable()
            _crash_file.close()
        except (OSError, ValueError):
            pass
        _crash_file = None
    if _handler is not None:
        logging.getLogger().removeHandler(_handler)
        _handler.close()
        _handler = None
