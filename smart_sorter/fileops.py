"""Careful file operations for moving people's real files on Windows.

Everything here exists because a plain ``shutil.move`` or ``Path.rglob`` does
the wrong thing in some real situation: a read-only file moved to another
drive, a file open in Word, a folder junction inside a sorted folder, or the
command line and the app writing the history log at the same moment.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # folder junctions (OneDrive's cloud tags are left alone)
_DELETE = 0x00010000
_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
_OPEN_EXISTING = 3
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33
_WAIT_OBJECT_0 = 0x00000000
_WAIT_ABANDONED = 0x00000080
HISTORY_LOCK_TIMEOUT_MS = 10_000

_kernel32 = None


def _k32():
    """kernel32 with argument types set (a private copy, so other modules' ctypes use is untouched)."""
    global _kernel32
    if _kernel32 is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
        k32.ReleaseMutex.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _kernel32 = k32
    return _kernel32


def in_use(path: Path) -> bool:
    """True when another program holds ``path`` open in a way that stops it being moved.

    Word, Excel and Acrobat open documents without letting others rename or
    delete them. Asking for delete access the same way a move does tells us
    before anything is touched, instead of half-way through a move.
    """
    if os.name != "nt":
        return False
    import ctypes

    k32 = _k32()
    handle = k32.CreateFileW(str(path), _DELETE, _SHARE_ALL, None, _OPEN_EXISTING, 0, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        return ctypes.get_last_error() in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION)
    k32.CloseHandle(handle)
    return False


def _clear_read_only(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def discard_copy(path: Path) -> bool:
    """Delete a copy this app just made (read-only or not). True when it is gone."""
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        _clear_read_only(path)
        try:
            path.unlink()
            return True
        except OSError:
            return False
    except OSError:
        return False


def move_file(source: Path, destination: Path) -> None:
    """``shutil.move`` that also finishes moving a read-only file to another drive.

    Across drives a move is copy-then-delete. The copy keeps the read-only
    flag, and Windows refuses to delete a read-only original, so the move
    failed half-way and left a copy behind. Once the copy is complete, clear
    the flag on the original and finish the move.
    """
    try:
        shutil.move(str(source), str(destination))
    except PermissionError:
        try:
            complete = (destination.is_file() and source.is_file()
                        and destination.stat().st_size == source.stat().st_size
                        and not os.access(source, os.W_OK))
        except OSError:
            complete = False
        if not complete:
            raise
        _clear_read_only(source)
        try:
            source.unlink()
        except OSError:
            try:
                os.chmod(source, stat.S_IREAD)  # leave the original as it was
            except OSError:
                pass
            raise


def _is_link_dir(entry: os.DirEntry) -> bool:
    """A symlink or junction to a folder: somewhere else on disk, not part of this tree."""
    try:
        if entry.is_symlink():
            return True
        attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        if not attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return False
        return os.lstat(entry.path).st_reparse_tag == _IO_REPARSE_TAG_MOUNT_POINT
    except (OSError, AttributeError):
        return False


def walk(folder: Path) -> Iterator[tuple[Path, bool]]:
    """Every file and folder below ``folder`` as (path, is_dir), never following links.

    Unlike ``Path.rglob``, this does not walk into folder junctions or
    symlinks, so a link to a shared folder is never emptied into the library.
    OneDrive folders and files (also reparse points) are walked as usual.
    """
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                listing = list(entries)
        except OSError:
            continue
        for entry in listing:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if _is_link_dir(entry):
                        continue
                    path = Path(entry.path)
                    pending.append(path)
                    yield path, True
                elif entry.is_file(follow_symlinks=False):
                    yield Path(entry.path), False
            except OSError:
                continue


def walk_files(folder: Path) -> Iterator[Path]:
    return (path for path, is_dir in walk(folder) if not is_dir)


def walk_dirs(folder: Path) -> Iterator[Path]:
    return (path for path, is_dir in walk(folder) if is_dir)


@contextmanager
def history_lock(log_file: Path) -> Iterator[None]:
    """Let one process at a time append to ``log_file`` (the app and the CLI share it).

    Appending isn't atomic on Windows: two writers can land on the same
    offset and one record — someone's undo — is lost. A named mutex per log
    file serialises them. If the lock can't be had, write anyway: a slow
    other writer must never stop a move from being recorded at all.
    """
    if os.name != "nt":
        yield
        return
    key = hashlib.sha1(os.path.normcase(os.path.abspath(log_file)).encode("utf-8", "surrogatepass")).hexdigest()
    k32 = _k32()
    handle = k32.CreateMutexW(None, False, f"Local\\SmartFileOrganizer.History.{key[:20]}")
    if not handle:
        yield
        return
    try:
        acquired = k32.WaitForSingleObject(handle, HISTORY_LOCK_TIMEOUT_MS) in (_WAIT_OBJECT_0, _WAIT_ABANDONED)
        try:
            yield
        finally:
            if acquired:
                k32.ReleaseMutex(handle)
    finally:
        k32.CloseHandle(handle)
