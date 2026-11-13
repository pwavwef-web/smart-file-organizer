"""A small on-disk memory of file fingerprints, so the next Storage scan is fast.

Comparing duplicates means reading every look-alike file in full, and finding
similar photos means decoding every picture. Both answers only change when the
file does, so they are kept here keyed by the file's path, length and change
time. A file that changed (or moved) is simply read again.

The cache is a convenience: if it can't be opened, is damaged or is locked by
another process, the scan carries on without it.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

CACHE_NAME = "storage-cache.sqlite3"
SCHEMA = 2
PRUNE_AFTER_DAYS = 120
COMMIT_EVERY = 400


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


class StorageCache:
    """Remembered digests (exact copies) and picture fingerprints (similar photos)."""

    def __init__(self, path: Path | str | None) -> None:
        self.path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self._pending = 0
        self.hits = 0
        self.misses = 0
        if self.path is not None:
            self._open()

    # ------------------------------------------------------------------ setup
    def _open(self) -> None:
        assert self.path is not None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = self._connect()
        except sqlite3.DatabaseError as exc:  # damaged file: set it aside and start again
            log.warning("Storage cache %s is damaged (%s); starting a new one", self.path, exc)
            self._db = None
            try:
                os.replace(self.path, self.path.with_name(self.path.name + f".broken-{int(time.time())}"))
                self._db = self._connect()
            except (OSError, sqlite3.Error) as again:
                log.warning("Storage cache unavailable: %s", again)
                self._db = None
        except (OSError, sqlite3.Error) as exc:
            log.warning("Storage cache unavailable: %s", exc)
            self._db = None

    def _connect(self) -> sqlite3.Connection:
        assert self.path is not None
        db = sqlite3.connect(str(self.path), timeout=2.0, check_same_thread=False, isolation_level="DEFERRED")
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA):
                db.execute("DROP TABLE IF EXISTS files")
            db.execute(
                "CREATE TABLE IF NOT EXISTS files ("
                " key TEXT PRIMARY KEY, length INTEGER NOT NULL, mtime INTEGER NOT NULL,"
                " digest TEXT, picture TEXT, quick TEXT, seen INTEGER NOT NULL)")
            db.execute(f"PRAGMA user_version={SCHEMA}")
            db.execute("SELECT count(*) FROM files").fetchone()  # raises DatabaseError on a damaged file
            db.commit()
        except BaseException:
            db.close()  # or Windows keeps the damaged file locked and it can't be set aside
            raise
        return db

    @property
    def available(self) -> bool:
        return self._db is not None

    # ------------------------------------------------------------- lookups
    def _row(self, path: str, length: int, mtime_ns: int) -> tuple[str | None, str | None, str | None] | None:
        db = self._db
        if db is None:
            return None
        try:
            with self._lock:
                row = db.execute("SELECT length, mtime, digest, picture, quick FROM files WHERE key=?",
                                 (_key(path),)).fetchone()
        except sqlite3.Error:
            return None
        if row is None or row[0] != length or row[1] != mtime_ns:
            return None
        return row[2], row[3], row[4]

    def digest(self, path: str, length: int, mtime_ns: int) -> str | None:
        row = self._row(path, length, mtime_ns)
        value = row[0] if row else None
        if value:
            self.hits += 1
        else:
            self.misses += 1
        return value

    def picture(self, path: str, length: int, mtime_ns: int) -> str | None:
        """A stored picture fingerprint ("" means: not a picture we can read)."""
        row = self._row(path, length, mtime_ns)
        return row[1] if row else None

    def quick(self, path: str, length: int, mtime_ns: int) -> str | None:
        """A stored quick check (size + first and last 64 KB), used to compare whole folders."""
        row = self._row(path, length, mtime_ns)
        return row[2] if row else None

    # -------------------------------------------------------------- storing
    def _put(self, path: str, length: int, mtime_ns: int, column: str, value: str) -> None:
        db = self._db
        if db is None:
            return
        now = int(time.time())
        key = _key(path)
        try:
            with self._lock:
                row = db.execute("SELECT length, mtime FROM files WHERE key=?", (key,)).fetchone()
                if row is not None and (row[0] != length or row[1] != mtime_ns):
                    db.execute("DELETE FROM files WHERE key=?", (key,))  # the file changed: forget the old answers
                db.execute(f"INSERT INTO files (key, length, mtime, {column}, seen) VALUES (?, ?, ?, ?, ?) "
                           f"ON CONFLICT(key) DO UPDATE SET {column}=excluded.{column}, seen=excluded.seen",
                           (key, length, mtime_ns, value, now))
                self._pending += 1
                if self._pending >= COMMIT_EVERY:
                    db.commit()
                    self._pending = 0
        except sqlite3.Error as exc:
            log.debug("Storage cache write skipped: %s", exc)

    def put_digest(self, path: str, length: int, mtime_ns: int, digest: str) -> None:
        self._put(path, length, mtime_ns, "digest", digest)

    def put_picture(self, path: str, length: int, mtime_ns: int, picture: str) -> None:
        self._put(path, length, mtime_ns, "picture", picture)

    def put_quick(self, path: str, length: int, mtime_ns: int, quick: str) -> None:
        self._put(path, length, mtime_ns, "quick", quick)

    # ---------------------------------------------------------- housekeeping
    def prune(self, older_than_days: int = PRUNE_AFTER_DAYS) -> int:
        """Forget files not seen for a long time (deleted or moved away)."""
        db = self._db
        if db is None:
            return 0
        cutoff = int(time.time()) - older_than_days * 86400
        try:
            with self._lock:
                removed = db.execute("DELETE FROM files WHERE seen < ?", (cutoff,)).rowcount
                db.commit()
            return removed
        except sqlite3.Error:
            return 0

    def commit(self) -> None:
        db = self._db
        if db is None:
            return
        try:
            with self._lock:
                db.commit()
                self._pending = 0
        except sqlite3.Error:
            pass

    def close(self) -> None:
        db = self._db
        if db is None:
            return
        self.commit()
        try:
            with self._lock:
                db.close()
        except sqlite3.Error:
            pass
        self._db = None

    def __enter__(self) -> "StorageCache":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def cache_path(settings) -> Path:
    """Where the cache lives: beside the history log, in the app's own data folder."""
    return Path(settings.log_file).parent / CACHE_NAME
