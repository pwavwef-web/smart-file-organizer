"""Storage manager (beta): where the disk space goes, and what could be cleared.

The scan is read-only. It walks whole drives once, totals every folder, keeps
the biggest files, finds duplicate copies and lists old inbox files. Clean-up
sends chosen files to the Windows Recycle Bin, and only after the checks in
``plan_recycle`` (rules), ``verify_recycle`` (fresh hashes, outside the file
lock) and ``recycle_items`` (exact stat match, under the lock) all pass.

No Tk here; the desktop app drives it through ``BackgroundScan``.
"""
from __future__ import annotations

import heapq
import os
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import re
import shutil
import sys
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Sequence

from . import winshell
from .config import DEFAULT_IGNORED_EXTENSIONS, Settings
from .organizer import Organizer, ScanCancelled, _utc_now, file_digest, partial_digest

# st_file_attributes bits
A_HIDDEN = 0x2
A_SYSTEM = 0x4
A_DIRECTORY = 0x10
A_SPARSE = 0x200
A_REPARSE = 0x400
A_COMPRESSED = 0x800
A_OFFLINE = 0x1000
A_RECALL_ON_OPEN = 0x40000
A_RECALL_ON_DATA_ACCESS = 0x400000
TAG_NAME_SURROGATE = 0x20000000  # junctions, symlinks, mount points, WSL links
TAG_CLOUD = 0x9000001A            # OneDrive and other cloud-sync placeholders
TAG_CLOUD_MASK = 0xFFFF0FFF
SIGNATURE_ATTRS = A_HIDDEN | A_SYSTEM | A_REPARSE | A_OFFLINE | A_RECALL_ON_DATA_ACCESS

# Flags the scan attaches to folders (inherited by everything inside) and files.
F_HIDDEN = 1        # hidden or system item
F_PROTECTED = 2     # Windows, programs, app data, this app's own files
F_INTERNAL = 4      # inside a project or tool folder (.git, node_modules, …)
F_SYNCED = 8        # in a cloud-synced folder (removing it removes it everywhere)
F_PLACEHOLDER = 16  # online-only: takes no space here, reading it downloads it
F_LINK = 32         # a link to somewhere else
F_RECALL = 64       # a folder the sync provider would fetch to list
F_LONG = 128        # path too long for the Recycle Bin

BLOCKED = F_HIDDEN | F_PROTECTED | F_INTERNAL | F_PLACEHOLDER | F_LINK | F_LONG
DUPLICATE_BLOCKED = BLOCKED | F_SYNCED

INTERNAL_NAMES = frozenset({
    ".git", ".svn", ".hg", "node_modules", ".venv", "venv", "site-packages", "__pycache__", ".tox",
    ".gradle", ".m2", ".nuget", ".cargo", ".rustup", ".idea", ".vs", "steamapps",
})
PROGRAM_EXTENSIONS = frozenset({".exe", ".dll", ".sys", ".pyd", ".node", ".pak", ".so", ".msi", ".cab", ".jar"})
SHORTCUT_EXTENSIONS = frozenset({".lnk", ".url"})
REPO_MARKERS = frozenset({".git", ".hg", ".svn"})  # a folder holding one of these is a project work tree
ROOT_SKIP = frozenset({"system volume information", "recovery", "config.msi", "msocache"})
ROOT_PROTECTED = frozenset({"windows", "windows.old", "program files", "program files (x86)", "programdata"})
COPY_NAME = re.compile(r"( \(\d+\)$| - copy( \(\d+\))?$|^copy of )", re.IGNORECASE)
MAX_RECYCLE_PATH = winshell.MAX_RECYCLE_PATH
DRIVE_FIXED = 3
PROGRESS_EVERY = 0.15  # seconds between progress messages
WALK_WORKERS = 8       # folders listed at once (listing waits on the disk, not the CPU)
WALK_SHARE = 0.7       # the walk fills 0–70 % of the bar, hashing the rest
GiB = 1024 ** 3
MiB = 1024 ** 2


# --------------------------------------------------------------------------- small helpers
def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _within(norm: str, base: str) -> bool:
    return norm == base or norm.startswith(base.rstrip("\\/") + os.sep)


def _is_drive_root(path: str) -> bool:
    drive, rest = os.path.splitdrive(os.path.normpath(path))
    return bool(drive) and rest in ("\\", "/")


def _long(path: str) -> str:
    """A path Windows can open even past 260 characters."""
    if os.name == "nt" and len(path) >= 240 and not path.startswith("\\\\"):
        return "\\\\?\\" + path
    return path


def _is_work_tree(entries: Iterable[os.DirEntry]) -> bool:
    return any(entry.name in REPO_MARKERS for entry in entries)


def entry_flags(attrs: int, tag: int = 0) -> int:
    """Scan flags that follow from one item's attributes and reparse tag."""
    flags = 0
    if attrs & A_REPARSE:
        if tag & TAG_NAME_SURROGATE:
            flags |= F_LINK
        elif (tag & TAG_CLOUD_MASK) == TAG_CLOUD:
            flags |= F_SYNCED
    if attrs & (A_RECALL_ON_DATA_ACCESS | A_OFFLINE):
        flags |= F_PLACEHOLDER
    if attrs & A_RECALL_ON_OPEN:
        flags |= F_RECALL
    if attrs & (A_HIDDEN | A_SYSTEM):
        flags |= F_HIDDEN
    return flags


def lock_reason(flags: int, *, duplicate: bool = False) -> str | None:
    """Why a file can't be cleared from here, or None when it can."""
    if flags & F_LINK:
        return "a link"
    if flags & F_PLACEHOLDER:
        return "online-only"
    if flags & F_PROTECTED:
        return "Windows, program or app file"
    if flags & F_HIDDEN:
        return "hidden or system file"
    if flags & F_INTERNAL:
        return "part of a project or app"
    if flags & F_LONG:
        return "path too long for the Recycle Bin"
    if duplicate and flags & F_SYNCED:
        return "synced to the cloud"
    return None


def _allocated_size(path: str, fallback: int) -> int:
    """Bytes a sparse or compressed file really takes on disk."""
    if os.name != "nt":
        return fallback
    import ctypes

    high = ctypes.c_ulong(0)
    try:
        low = ctypes.windll.kernel32.GetCompressedFileSizeW(path, ctypes.byref(high))  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return fallback
    if low == 0xFFFFFFFF and ctypes.GetLastError():
        return fallback
    return (high.value << 32) | low


# --------------------------------------------------------------------------- drives
@dataclass(frozen=True)
class Drive:
    root: str
    label: str = ""
    filesystem: str = ""
    total: int = 0
    used: int = 0
    free: int = 0
    volume_id: str = ""
    locked: bool = False

    @property
    def letter(self) -> str:
        return os.path.splitdrive(self.root)[0] or self.root

    @property
    def title(self) -> str:
        if _is_drive_root(self.root):
            return f"{self.label or 'Local Disk'} ({self.letter})"
        return self.label or self.root

    @property
    def key(self) -> str:
        """What the app remembers a drive by (its letter)."""
        return self.letter.upper() if _is_drive_root(self.root) else self.root


def list_drives() -> list[Drive]:
    """Fixed drives, once each: subst letters and second letters for one volume are left out."""
    if os.name != "nt":
        return [drive_for_folder("/", label="System")]
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    mask = kernel32.GetLogicalDrives()
    seen: set[str] = set()
    drives: list[Drive] = []
    for index in range(26):
        if not mask & (1 << index):
            continue
        letter = f"{chr(65 + index)}:"
        root = letter + "\\"
        if kernel32.GetDriveTypeW(root) != DRIVE_FIXED:
            continue
        target = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryDosDeviceW(letter, target, 1024) and target.value.startswith("\\??\\"):
            continue  # a subst drive: the same folders already show up on their real drive
        volume = winshell.volume_guid(root) or root
        if volume in seen:
            continue
        seen.add(volume)
        label = ctypes.create_unicode_buffer(261)
        filesystem = ctypes.create_unicode_buffer(261)
        if not kernel32.GetVolumeInformationW(root, label, 261, None, None, None, filesystem, 261):
            drives.append(Drive(root, volume_id=volume, locked=True))  # e.g. BitLocker, still locked
            continue
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            drives.append(Drive(root, label.value, filesystem.value, volume_id=volume, locked=True))
            continue
        drives.append(Drive(root, label.value, filesystem.value, usage.total, usage.used, usage.free, volume))
    return drives


def drive_for_folder(path: Path | str, *, label: str | None = None) -> Drive:
    """Treat any folder like a drive (tests, and scanning one folder)."""
    text = os.path.abspath(str(path))
    usage = shutil.disk_usage(text)
    return Drive(text, label if label is not None else Path(text).name, "", usage.total, usage.used, usage.free)


# --------------------------------------------------------------------------- what to leave alone
@dataclass(frozen=True)
class Guard:
    """Which folders the scan skips, sizes but never offers, or prefers to keep."""

    skip_walk: frozenset[str] = frozenset()
    protected: frozenset[str] = frozenset()
    protected_files: frozenset[str] = frozenset()
    synced: frozenset[str] = frozenset()
    inboxes: tuple[str, ...] = ()
    preferred: tuple[str, ...] = ()
    parked: tuple[str, ...] = ()
    library: str = ""
    internal_names: frozenset[str] = INTERNAL_NAMES
    protect_appdata: bool = True  # every Users\<name>\AppData (tests turn it off: %TEMP% lives there)

    def child_flags(self, norm: str, name_cf: str, parent_norm: str, at_root: bool) -> int | None:
        """Flags for a subfolder found while walking; None means don't go in."""
        if norm in self.skip_walk:
            return None
        flags = 0
        if at_root:
            if name_cf.startswith("$") or name_cf in ROOT_SKIP:
                return None
            if name_cf in ROOT_PROTECTED:
                flags |= F_PROTECTED
        if norm in self.protected:
            flags |= F_PROTECTED
        if norm in self.synced:
            flags |= F_SYNCED
        if name_cf in self.internal_names:
            flags |= F_INTERNAL
        if self.protect_appdata and (name_cf == "appdata" or name_cf.startswith(".")) and \
                os.path.basename(os.path.dirname(parent_norm)) == "users":
            flags |= F_PROTECTED
        return flags

    def path_flags(self, path: str) -> int | None:
        """Flags for any folder or file by its full path; None if it's never scanned."""
        norm = _norm(path)
        if any(_within(norm, skip) for skip in self.skip_walk):
            return None
        parts = norm.split(os.sep)
        flags = 0
        if len(parts) >= 2 and _is_drive_root(parts[0] + os.sep):
            top = parts[1]
            if top and (top.startswith("$") or top in ROOT_SKIP):
                return None
            if top in ROOT_PROTECTED:
                flags |= F_PROTECTED
        if any(_within(norm, base) for base in self.protected) or norm in self.protected_files:
            flags |= F_PROTECTED
        if any(_within(norm, base) for base in self.synced):
            flags |= F_SYNCED
        if any(part in self.internal_names for part in parts):
            flags |= F_INTERNAL
        for index, part in enumerate(parts):
            if self.protect_appdata and (part == "appdata" or part.startswith(".")) and index >= 2 \
                    and parts[index - 2] == "users":
                flags |= F_PROTECTED
        return flags

    def file_flags(self, path: str) -> int:
        norm = _norm(path)
        return F_PROTECTED if norm in self.protected_files or any(
            _within(norm, base) for base in self.protected) else 0

    def in_inbox(self, norm: str) -> bool:
        return any(_within(norm, base) for base in self.inboxes)


def default_guard(settings: Settings, *, config_path: Path | str | None = None,
                  environ: dict[str, str] | None = None, app_dirs: Iterable[Path | str] = ()) -> Guard:
    env = os.environ if environ is None else environ

    def from_env(*names: str) -> list[str]:
        return [env[name] for name in names if env.get(name)]

    skip = {_norm(path) for path in from_env("SystemRoot", "windir")}
    protected = {_norm(path) for path in from_env("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432",
                                                  "ProgramData", "ALLUSERSPROFILE")}
    own: list[str] = [str(path) for path in app_dirs]
    if getattr(sys, "frozen", False):
        own.append(str(Path(sys.executable).parent))
    else:
        own.append(str(Path(__file__).resolve().parent.parent))  # running from the source folder
    local = env.get("LOCALAPPDATA")
    if local:
        own += [os.path.join(local, "Smart File Organizer"), os.path.join(local, "Programs", "Smart File Organizer")]
    protected |= {_norm(path) for path in own}
    files = {_norm(str(settings.log_file))}
    if config_path is not None:
        config = Path(config_path)
        files |= {_norm(str(config)), _norm(str(config.with_suffix(config.suffix + ".bak"))),
                  _norm(str(config.parent / "ui-state.json"))}
    synced = {_norm(path) for path in from_env("OneDrive", "OneDriveConsumer", "OneDriveCommercial")}
    try:
        bases = Organizer(settings)._sorting_bases()
    except Exception:  # a broken rule must not stop a storage scan
        bases = []
    library = _norm(str(settings.library_root))
    preferred = tuple(dict.fromkeys([library, *(_norm(str(base)) for base in bases)]))
    parked = (_norm(str(settings.locations.get("Library", settings.library_root) / "Duplicates")),)
    return Guard(skip_walk=frozenset(skip), protected=frozenset(protected), protected_files=frozenset(files),
                 synced=frozenset(synced), inboxes=tuple(_norm(str(path)) for path in settings.inbox_folders),
                 preferred=preferred, parked=parked, library=library)


# --------------------------------------------------------------------------- results
@dataclass(frozen=True)
class FileInfo:
    path: str
    size: int        # bytes on disk
    length: int      # file length (what duplicates and change checks compare)
    mtime_ns: int
    birth: float
    attrs: int
    flags: int

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def folder(self) -> str:
        return os.path.dirname(self.path)

    @property
    def modified(self) -> float:
        return self.mtime_ns / 1e9

    @property
    def last_touched(self) -> float:
        return max(self.modified, self.birth or 0.0)

    @property
    def signature(self) -> tuple[int, int, int]:
        return self.length, self.mtime_ns, self.attrs & SIGNATURE_ATTRS

    def locked(self, *, duplicate: bool = False) -> str | None:
        reason = lock_reason(self.flags, duplicate=duplicate)
        if reason is None and duplicate and os.path.splitext(self.path)[1].casefold() in PROGRAM_EXTENSIONS:
            reason = "program file"
        return reason


@dataclass
class FolderNode:
    path: str
    name: str
    size: int = 0
    files: int = 0
    flags: int = 0
    unreadable: bool = False
    children: list["FolderNode"] = field(default_factory=list)

    @property
    def shown_size(self) -> int:
        return sum(child.size for child in self.children)


@dataclass(frozen=True)
class DriveReport:
    drive: Drive
    tree: FolderNode
    unreadable: int = 0
    unreadable_examples: tuple[str, ...] = ()
    links_skipped: int = 0
    bin_bytes: int | None = None
    skipped: bool = False

    @property
    def scanned(self) -> int:
        return self.tree.size

    @property
    def other(self) -> int:
        """Space the scan didn't see: Windows, the Recycle Bin, system files, metadata."""
        return max(0, self.drive.used - self.tree.size) if _is_drive_root(self.drive.root) else 0


@dataclass(frozen=True)
class DuplicateGroup:
    size: int
    digest: str
    copies: tuple[FileInfo, ...]  # the keeper first
    chosen: bool = False          # the user picked the keeper

    @property
    def keeper(self) -> FileInfo:
        return self.copies[0]

    @property
    def extras(self) -> tuple[FileInfo, ...]:
        return tuple(copy for copy in self.copies[1:] if copy.locked(duplicate=True) is None)

    @property
    def reclaimable(self) -> int:
        return sum(copy.size for copy in self.extras)

    def keep(self, path: str) -> "DuplicateGroup":
        target = _norm(path)
        for copy in self.copies:
            if _norm(copy.path) == target:
                rest = tuple(other for other in self.copies if other is not copy)
                return replace(self, copies=(copy, *rest), chosen=True)
        return self

    def without(self, gone: set[str], guard: Guard) -> "DuplicateGroup | None":
        left = [copy for copy in self.copies if _norm(copy.path) not in gone]
        if len(left) < 2:
            return None
        if self.chosen and left[0] is self.copies[0]:
            return replace(self, copies=tuple(left))
        return replace(self, copies=tuple(choose_keeper(left, guard)), chosen=False)


@dataclass
class StorageReport:
    drives: list[DriveReport]
    biggest: list[FileInfo]
    duplicates: list[DuplicateGroup]
    inbox_files: list[FileInfo]
    hash_cancelled: bool = False
    finished_at: float = 0.0
    elapsed: float = 0.0

    @property
    def scanned_bytes(self) -> int:
        return sum(report.scanned for report in self.drives)

    @property
    def reclaimable(self) -> int:
        return sum(group.reclaimable for group in self.duplicates)

    def without(self, paths: Iterable[str], guard: Guard) -> "StorageReport":
        """The report after ``paths`` went to the Recycle Bin."""
        gone = {_norm(path) for path in paths}
        if not gone:
            return self
        sizes: dict[str, int] = {}
        for info in [*self.biggest, *self.inbox_files, *(copy for group in self.duplicates for copy in group.copies)]:
            norm = _norm(info.path)
            if norm in gone:
                sizes[norm] = info.size
        for report in self.drives:
            for norm, size in sizes.items():
                _subtract(report.tree, norm, size)
        groups = [group.without(gone, guard) for group in self.duplicates]
        return replace(self, biggest=[info for info in self.biggest if _norm(info.path) not in gone],
                       inbox_files=[info for info in self.inbox_files if _norm(info.path) not in gone],
                       duplicates=sorted((group for group in groups if group is not None),
                                         key=lambda group: -group.reclaimable))


def _subtract(tree: FolderNode, norm: str, size: int) -> None:
    node = tree
    if not _within(norm, _norm(node.path)):
        return
    while True:
        node.size = max(0, node.size - size)
        node.files = max(0, node.files - 1)
        following = next((child for child in node.children if _within(norm, _norm(child.path))), None)
        if following is None:
            return
        node = following


@dataclass(frozen=True)
class ScanProgress:
    phase: str          # "walk" or "hash"
    fraction: float     # 0..1 for the whole scan
    current: str        # folder (walk) or file (hash) being read
    done_bytes: int
    entries: int


# --------------------------------------------------------------------------- the walk
def _list_dir(path: str) -> list[os.DirEntry] | None:
    """One folder's entries, read in full and closed (None if it can't be read)."""
    try:
        with os.scandir(path) as iterator:
            return list(iterator)
    except OSError:
        return None


class _Walker:
    def __init__(self, guard: Guard, *, top_n: int, min_dup_bytes: int, expected: int,
                 publish: Callable[[ScanProgress], None], should_cancel: Callable[[], bool],
                 clock: Callable[[], float], workers: int = WALK_WORKERS) -> None:
        self.guard = guard
        self.workers = workers
        self.top_n = top_n
        self.min_dup_bytes = min_dup_bytes
        self.expected = expected
        self.publish = publish
        self.should_cancel = should_cancel
        self.clock = clock
        self.last = clock()
        self.heap: list[tuple[int, int, FileInfo]] = []
        self.serial = 0
        self.buckets: dict[int, FileInfo | list[FileInfo]] = {}
        self.entries = 0
        self.scanned = 0
        self.prefix = "\\\\?\\" if os.name == "nt" else ""

    def tick(self, current: str) -> None:
        if self.should_cancel():
            raise ScanCancelled()
        now = self.clock()
        if now - self.last >= PROGRESS_EVERY:
            self.last = now
            fraction = WALK_SHARE * min(1.0, self.scanned / self.expected) if self.expected else 0.0
            self.publish(ScanProgress("walk", fraction, current, self.scanned, self.entries))

    def walk(self, drive: Drive, *, bin_info: Callable[[str], tuple[int, int] | None] | None) -> DriveReport:
        root = os.path.abspath(drive.root)
        base_flags = self.guard.path_flags(root)
        tree = FolderNode(root, drive.title, flags=base_flags or 0)
        if base_flags is None:
            return DriveReport(drive, tree, skipped=True)
        prefix = self.prefix if not root.startswith("\\\\") else ""
        keep = max(16 * MiB, int(drive.used * 0.001)) if drive.used else 16 * MiB
        state = {"unreadable": 0, "examples": [], "links": 0}
        parents: dict[int, tuple[FolderNode | None, int]] = {id(tree): (None, 0)}
        waiting: dict[int, int] = {}  # folder -> subfolders not finished yet

        def finish(node: FolderNode) -> None:
            """A folder and everything in it is counted: fold it into its parent (and up)."""
            while True:
                parent, depth = parents.pop(id(node))
                _prune(node, depth, keep)
                if parent is None:
                    return
                parent.size += node.size
                parent.files += node.files
                parent.children.append(node)
                key = id(parent)
                waiting[key] -= 1
                if waiting[key]:
                    return
                del waiting[key]
                node = parent

        def take(node: FolderNode, entries: list[os.DirEntry] | None, at_root: bool) -> None:
            pending = self._enter(node, entries, prefix, at_root, state)
            if not pending:
                finish(node)
                return
            depth = parents[id(node)][1]
            waiting[id(node)] = len(pending)
            for path, name, flags in pending:
                child = FolderNode(path, name, flags=flags)
                parents[id(child)] = (node, depth + 1)
                todo.append(child)

        todo: deque[FolderNode] = deque()
        take(tree, _list_dir(prefix + root), _is_drive_root(root))
        if self.workers <= 1:
            while todo:
                node = todo.pop()
                take(node, _list_dir(prefix + node.path), False)
        else:
            with ThreadPoolExecutor(self.workers, thread_name_prefix="storage-walk") as pool:
                running: dict[Future, FolderNode] = {}
                try:
                    while todo or running:
                        while todo and len(running) < self.workers * 4:
                            node = todo.pop()  # newest first keeps the backlog small
                            running[pool.submit(_list_dir, prefix + node.path)] = node
                        done, _ = wait(running, timeout=PROGRESS_EVERY, return_when=FIRST_COMPLETED)
                        current = ""
                        for future in done:
                            node = running.pop(future)
                            current = node.path
                            take(node, future.result(), False)
                        self.tick(current or root)
                except BaseException:
                    for future in running:
                        future.cancel()
                    raise
        bin_bytes = None
        if bin_info is not None and _is_drive_root(root):
            info = bin_info(root)
            bin_bytes = info[0] if info else None
        return DriveReport(drive, tree, state["unreadable"], tuple(state["examples"]), state["links"], bin_bytes)

    def _enter(self, node: FolderNode, entries: list[os.DirEntry] | None, prefix: str, at_root: bool,
               state: dict) -> list[tuple[str, str, int]]:
        """Count one folder's files; return the subfolders still to read."""
        pending: list[tuple[str, str, int]] = []
        if entries is None:
            node.unreadable = True
            state["unreadable"] += 1
            if len(state["examples"]) < 20:
                state["examples"].append(node.path)
            return pending
        if _is_work_tree(entries):
            node.flags |= F_INTERNAL
        base = node.path if node.path.endswith(os.sep) else node.path + os.sep
        node_norm = os.path.normcase(node.path)
        posix = os.name != "nt"
        for entry in entries:
            self.entries += 1
            if not self.entries & 255:
                self.tick(node.path)
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            attrs = getattr(info, "st_file_attributes", 0)
            tag = getattr(info, "st_reparse_tag", 0)
            name = entry.name
            path = base + name
            if posix and entry.is_symlink():
                state["links"] += 1
                continue
            is_dir = bool(attrs & A_DIRECTORY) if not posix else entry.is_dir(follow_symlinks=False)
            flags = entry_flags(attrs, tag)
            if flags & F_LINK:
                state["links"] += 1
                continue
            if is_dir:
                if flags & F_RECALL:
                    continue
                extra = self.guard.child_flags(os.path.normcase(path), name.casefold(), node_norm, at_root)
                if extra is None:
                    continue
                pending.append((path, name, node.flags | flags | extra))
                continue
            flags |= node.flags
            if flags & F_PLACEHOLDER:
                size = 0
            else:
                size = info.st_size
                if attrs & (A_SPARSE | A_COMPRESSED):
                    size = _allocated_size(prefix + path, size)
            node.size += size
            node.files += 1
            self.scanned += size
            if size:
                self._consider(path, size, info, attrs, flags)
        return pending

    def _consider(self, path: str, size: int, info: os.stat_result, attrs: int, flags: int) -> None:
        wants_heap = len(self.heap) < self.top_n or size > self.heap[0][0]
        wants_bucket = (info.st_size >= self.min_dup_bytes and not flags & BLOCKED
                        and os.path.splitext(path)[1].casefold() not in PROGRAM_EXTENSIONS)
        if not wants_heap and not wants_bucket:
            return
        if len(path) >= MAX_RECYCLE_PATH:
            flags |= F_LONG
        birth = getattr(info, "st_birthtime", None)
        record = FileInfo(path, size, info.st_size, info.st_mtime_ns, float(birth if birth is not None else 0.0),
                          attrs, flags)
        if wants_heap:
            self.serial += 1
            if len(self.heap) < self.top_n:
                heapq.heappush(self.heap, (size, self.serial, record))
            else:
                heapq.heapreplace(self.heap, (size, self.serial, record))
        if wants_bucket and not flags & F_LONG:
            bucket = self.buckets.get(info.st_size)
            if bucket is None:
                self.buckets[info.st_size] = record
            elif isinstance(bucket, list):
                bucket.append(record)
            else:
                self.buckets[info.st_size] = [bucket, record]


def _prune(node: FolderNode, depth: int, keep: int) -> None:
    """Keep a folder's big children (all of them near the top), the 40 largest at most."""
    if not node.children:
        return
    kept = [child for child in node.children if depth + 1 <= 2 or child.size >= keep]
    kept.sort(key=lambda child: (-child.size, child.name.casefold()))
    node.children = kept[:40]


# --------------------------------------------------------------------------- duplicates
def choose_keeper(copies: Sequence[FileInfo], guard: Guard) -> list[FileInfo]:
    """Order copies best-to-keep first.

    A copy that can't be cleared anyway (synced, a program file) is kept; then
    one in the sorted library rather than the parked Duplicates folder or an
    inbox; then a plain name over "(1)" / "- Copy"; then the oldest, then the
    shortest path.
    """
    def rank(info: FileInfo) -> tuple:
        norm = _norm(info.path)
        stem = os.path.splitext(os.path.basename(info.path))[0]
        return (
            info.locked(duplicate=True) is None,
            any(_within(norm, base) for base in guard.parked),
            not any(_within(norm, base) for base in guard.preferred),
            guard.in_inbox(norm),
            bool(COPY_NAME.search(stem)),
            info.birth or float("inf"),
            len(info.path),
            norm,
        )

    return sorted(copies, key=rank)


def find_duplicates(buckets: dict[int, FileInfo | list[FileInfo]], guard: Guard, *,
                    should_cancel: Callable[[], bool], publish: Callable[[ScanProgress], None],
                    clock: Callable[[], float] = time.monotonic, start_fraction: float = WALK_SHARE,
                    ) -> tuple[list[DuplicateGroup], bool]:
    """Groups of identical files; returns (groups, cancelled part-way)."""
    lists = sorted((members for members in buckets.values() if isinstance(members, list)),
                   key=lambda members: -members[0].length)
    total = sum(members[0].length * len(members) for members in lists) or 1
    done = 0
    last = clock()
    groups: list[DuplicateGroup] = []

    def report(current: str) -> None:
        nonlocal last
        now = clock()
        if now - last >= PROGRESS_EVERY:
            last = now
            share = start_fraction + (1 - start_fraction) * min(1.0, done / total)
            publish(ScanProgress("hash", share, current, done, 0))

    def count(chunk: int) -> None:
        nonlocal done
        done += chunk

    try:
        for members in lists:
            if should_cancel():
                raise ScanCancelled()
            length = members[0].length
            unique: dict[tuple[int, int], FileInfo] = {}
            for index, info in enumerate(members):
                try:
                    stat = os.stat(_long(info.path))
                except OSError:
                    done += length
                    continue
                key = (stat.st_dev, stat.st_ino) if stat.st_ino else (0, index)
                if key in unique:  # a hard link: the same file under two names, nothing to free
                    done += length
                    continue
                unique[key] = info
            if len(unique) < 2:
                continue
            by_quick: dict[str, list[FileInfo]] = defaultdict(list)
            for info in unique.values():
                quick = partial_digest(_long(info.path))
                if quick is None:
                    done += length
                    continue
                by_quick[quick].append(info)
            for same in by_quick.values():
                if len(same) < 2:
                    done += length * len(same)
                    continue
                by_full: dict[str, list[FileInfo]] = defaultdict(list)
                for info in same:
                    report(info.path)
                    digest = file_digest(_long(info.path), should_cancel=should_cancel, on_bytes=count)
                    if digest is not None:
                        by_full[digest].append(info)
                for digest, copies in by_full.items():
                    if len(copies) >= 2:
                        marked = [replace(copy, flags=copy.flags | guard.file_flags(copy.path)) for copy in copies]
                        groups.append(DuplicateGroup(length, digest, tuple(choose_keeper(marked, guard))))
            report(members[0].path)
    except ScanCancelled:
        return _sorted_groups(groups), True
    return _sorted_groups(groups), False


def _sorted_groups(groups: list[DuplicateGroup]) -> list[DuplicateGroup]:
    return sorted(groups, key=lambda group: (-group.reclaimable, -group.size))


# --------------------------------------------------------------------------- inboxes
def _downloads_folder() -> list[str]:
    try:
        from .known_folders import known_folder

        return [str(known_folder("Downloads"))]
    except Exception:
        return []


def scan_inboxes(settings: Settings, guard: Guard, *, should_cancel: Callable[[], bool] = lambda: False,
                 deep: Iterable[str] | None = None) -> list[FileInfo]:
    """Every file waiting in the inbox folders (Downloads, Desktop, …) that could be cleared.

    Inboxes in ``deep`` (Downloads by default) are read with their subfolders;
    the others only when the settings sort subfolders too. Project work trees
    are never entered.
    """
    deep_norms = {_norm(path) for path in (_downloads_folder() if deep is None else deep)}
    partial = set(DEFAULT_IGNORED_EXTENSIONS)
    library = _norm(str(settings.library_root))
    files: list[FileInfo] = []
    seen: set[str] = set()
    for inbox in settings.inbox_folders:
        start = os.path.abspath(str(inbox))
        base_flags = guard.path_flags(start)
        if base_flags is None or not os.path.isdir(start):
            continue
        recursive = settings.recursive or _norm(start) in deep_norms
        stack = [(start, base_flags)]
        while stack:
            folder, folder_flags = stack.pop()
            if should_cancel():
                raise ScanCancelled()
            try:
                with os.scandir(_long(folder)) as iterator:
                    entries = list(iterator)
            except OSError:
                continue
            if folder != start and _is_work_tree(entries):
                continue
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                attrs = getattr(info, "st_file_attributes", 0)
                flags = entry_flags(attrs, getattr(info, "st_reparse_tag", 0)) | folder_flags
                path = os.path.join(folder, entry.name)
                if flags & F_LINK or entry.is_symlink():
                    continue
                if (attrs & A_DIRECTORY) if os.name == "nt" else entry.is_dir(follow_symlinks=False):
                    norm = _norm(path)
                    if recursive and not _within(norm, library) and not flags & (F_RECALL | F_HIDDEN):
                        extra = guard.child_flags(norm, entry.name.casefold(), _norm(folder), False)
                        if extra is not None and not extra & (F_INTERNAL | F_PROTECTED):
                            stack.append((path, flags | extra))
                    continue
                name = entry.name
                extension = os.path.splitext(name)[1].casefold()
                if name.startswith("~$") or flags & (F_HIDDEN | F_PLACEHOLDER):
                    continue
                if (not settings.include_hidden and name.startswith(".")) or extension in SHORTCUT_EXTENSIONS:
                    continue
                if extension in settings.ignored_extensions and extension not in partial:
                    continue
                if any(_matches(pattern, name, path) for pattern in settings.ignore_patterns):
                    continue
                norm = _norm(path)
                if norm in seen or _within(norm, library):
                    continue
                seen.add(norm)
                flags |= guard.file_flags(path)
                if len(path) >= MAX_RECYCLE_PATH:
                    flags |= F_LONG
                birth = getattr(info, "st_birthtime", None)
                files.append(FileInfo(path, info.st_size, info.st_size, info.st_mtime_ns,
                                      float(birth if birth is not None else 0.0), attrs, flags))
    return files


def _matches(pattern: str, name: str, path: str) -> bool:
    import fnmatch

    return fnmatch.fnmatch(name.casefold(), pattern) or fnmatch.fnmatch(path.casefold(), pattern)


def old_files(files: Iterable[FileInfo], *, older_than_days: int, now: float | None = None) -> list[FileInfo]:
    """Files not changed or added for ``older_than_days``, biggest first."""
    cutoff = (time.time() if now is None else now) - older_than_days * 86400
    return sorted((info for info in files if info.last_touched < cutoff), key=lambda info: (-info.size, info.path))


# --------------------------------------------------------------------------- the whole scan
def scan(drives: Sequence[Drive], *, guard: Guard, settings: Settings | None = None, top_n: int = 500,
         min_dup_bytes: int = MiB, on_progress: Callable[[ScanProgress], None] | None = None,
         should_cancel: Callable[[], bool] | None = None, clock: Callable[[], float] = time.monotonic,
         bin_info: Callable[[str], tuple[int, int] | None] | None = winshell.recycle_bin_info,
         workers: int = WALK_WORKERS) -> StorageReport:
    """Walk ``drives`` (read-only) and gather everything the Storage page shows.

    Cancelling during the walk raises ScanCancelled; cancelling while
    duplicates are being compared keeps what was found (``hash_cancelled``).
    """
    started = clock()
    publish = on_progress or (lambda progress: None)
    cancel = should_cancel or (lambda: False)
    walker = _Walker(guard, top_n=top_n, min_dup_bytes=min_dup_bytes,
                     expected=sum(drive.used for drive in drives if not drive.locked),
                     publish=publish, should_cancel=cancel, clock=clock, workers=workers)
    reports = [walker.walk(drive, bin_info=bin_info) for drive in drives if not drive.locked]
    inbox_files = scan_inboxes(settings, guard, should_cancel=cancel) if settings is not None else []
    publish(ScanProgress("hash", WALK_SHARE, "Comparing look-alike files…", walker.scanned, walker.entries))
    groups, cancelled = find_duplicates(walker.buckets, guard, should_cancel=cancel, publish=publish, clock=clock)
    biggest = [replace(info, flags=info.flags | guard.file_flags(info.path))
               for _, _, info in sorted(walker.heap, reverse=True)]
    return StorageReport(reports, biggest, groups, inbox_files, cancelled, time.time(), clock() - started)


class BackgroundScan:
    """Runs one scan on a daemon thread; the UI polls it (nothing is shared but this box)."""

    def __init__(self, work: Callable[[Callable[[ScanProgress], None], Callable[[], bool]], StorageReport]) -> None:
        self.cancel_event = threading.Event()
        self._work = work
        self._lock = threading.Lock()
        self._progress: ScanProgress | None = None
        self._result: StorageReport | None = None
        self._error: BaseException | None = None
        self._done = False
        self._thread = threading.Thread(target=self._run, name="storage-scan", daemon=True)

    def start(self) -> "BackgroundScan":
        self._thread.start()
        return self

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def running(self) -> bool:
        with self._lock:
            return not self._done

    def _publish(self, progress: ScanProgress) -> None:
        with self._lock:
            self._progress = progress

    def _run(self) -> None:
        try:
            result = self._work(self._publish, self.cancel_event.is_set)
        except BaseException as exc:  # reported to the UI thread by poll()
            with self._lock:
                self._error, self._done = exc, True
            return
        with self._lock:
            self._result, self._done = result, True

    def poll(self) -> tuple[ScanProgress | None, StorageReport | None, BaseException | None, bool]:
        with self._lock:
            return self._progress, self._result, self._error, self._done

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)


# --------------------------------------------------------------------------- clean-up
@dataclass(frozen=True)
class RecycleItem:
    info: FileInfo
    category: str               # "Duplicate", "Big file" or "Old download"
    reason: str
    keeper: FileInfo | None = None


@dataclass
class RecycleResult:
    batch_id: str
    recycled: list[RecycleItem] = field(default_factory=list)
    refused: list[tuple[RecycleItem, str]] = field(default_factory=list)
    cancelled: bool = False
    log_error: str | None = None

    @property
    def bytes(self) -> int:
        return sum(item.info.size for item in self.recycled)


def _signature(path: str) -> tuple[int, int, int] | None:
    try:
        info = os.lstat(_long(path))
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns, getattr(info, "st_file_attributes", 0) & SIGNATURE_ATTRS


def _drive_root(path: str) -> str:
    drive = os.path.splitdrive(path)[0]
    return drive + "\\" if drive else os.sep


def plan_recycle(items: Iterable[RecycleItem], guard: Guard, *,
                 policy: Callable[[str], tuple[bool, int | None]] = winshell.recycle_bin_policy,
                 ) -> tuple[list[RecycleItem], list[tuple[RecycleItem, str]]]:
    """Split a clean-up into what may go and what must stay (with why)."""
    items = list(items)
    # A row that is its own group's kept copy never goes; it also doesn't block the extras.
    victims = {_norm(item.info.path) for item in items
               if item.keeper is None or _norm(item.keeper.path) != _norm(item.info.path)}
    policies: dict[str, tuple[bool, int | None]] = {}
    ready: list[RecycleItem] = []
    refused: list[tuple[RecycleItem, str]] = []
    seen: set[str] = set()
    for item in items:
        norm = _norm(item.info.path)
        if norm in seen:
            continue
        seen.add(norm)
        duplicate = item.keeper is not None
        flags = item.info.flags | guard.file_flags(item.info.path)
        locked = replace(item.info, flags=flags).locked(duplicate=duplicate)
        if locked:
            refused.append((item, f"kept: {locked}"))
            continue
        problem = winshell.recycle_path_problem(item.info.path)
        if problem:
            refused.append((item, f"kept: {problem}"))
            continue
        if item.keeper is not None:
            keeper = _norm(item.keeper.path)
            if keeper == norm:
                refused.append((item, "kept: it is the copy being kept"))
                continue
            if keeper in victims:
                refused.append((item, "kept: its kept copy is in the same clean-up"))
                continue
        root = _drive_root(item.info.path)
        if root not in policies:
            policies[root] = policy(root)
        nuke, capacity = policies[root]
        if nuke:
            refused.append((item, f"kept: the Recycle Bin is off for {root[:2]}, so Windows would delete it outright"))
            continue
        if capacity is not None and item.info.length > capacity:
            refused.append((item, f"kept: too big for the Recycle Bin on {root[:2]}"))
            continue
        ready.append(item)
    return ready, refused


def verify_recycle(items: Iterable[RecycleItem], *, should_cancel: Callable[[], bool] = lambda: False,
                   ) -> tuple[list[RecycleItem], list[tuple[RecycleItem, str]]]:
    """Re-check every file against the scan; duplicates are hashed again in full.

    Runs before the file lock is taken (hashing big pairs can take a while).
    Raises ScanCancelled if asked to stop — nothing has changed by then.
    """
    ready: list[RecycleItem] = []
    refused: list[tuple[RecycleItem, str]] = []
    for item in items:
        if should_cancel():
            raise ScanCancelled()
        signature = _signature(item.info.path)
        if signature is None:
            refused.append((item, "kept: it is gone"))
            continue
        if signature != item.info.signature:
            refused.append((item, "kept: it changed since the scan"))
            continue
        if item.keeper is not None:
            keeper_signature = _signature(item.keeper.path)
            if keeper_signature is None:
                refused.append((item, "kept: the copy being kept is gone"))
                continue
            if keeper_signature != item.keeper.signature:
                refused.append((item, "kept: the copy being kept changed since the scan"))
                continue
            try:
                if os.path.samefile(_long(item.info.path), _long(item.keeper.path)):
                    refused.append((item, "kept: both names are the same file"))
                    continue
            except OSError:
                refused.append((item, "kept: the copies could not be compared"))
                continue
            mine = file_digest(_long(item.info.path), should_cancel=should_cancel)
            theirs = file_digest(_long(item.keeper.path), should_cancel=should_cancel)
            if mine is None or theirs is None or mine != theirs:
                refused.append((item, "kept: the copies are no longer identical"))
                continue
        ready.append(item)
    return ready, refused


def recycle_items(items: Sequence[RecycleItem], *, organizer: Organizer, recycler: Callable[[str], None],
                  should_cancel: Callable[[], bool] = lambda: False,
                  on_progress: Callable[[int, int, str], None] | None = None) -> RecycleResult:
    """Send verified files to the Recycle Bin and log each one. Hold the file lock.

    Each file is checked once more right before it goes (same size, time and
    attributes as the scan; its kept copy still there). Stopping part-way
    returns what was done; a history log that can't be written stops the batch.
    """
    result = RecycleResult(str(uuid.uuid4()))
    if not organizer.log_writable():
        raise OSError(f"Can't write the history log ({organizer.settings.log_file}), so nothing was recycled.")
    for index, item in enumerate(items):
        if should_cancel():
            result.cancelled = True
            break
        if on_progress is not None:
            on_progress(index, len(items), item.info.path)
        if _signature(item.info.path) != item.info.signature:
            result.refused.append((item, "kept: it changed since the scan"))
            continue
        if item.keeper is not None and _signature(item.keeper.path) != item.keeper.signature:
            result.refused.append((item, "kept: the copy being kept changed"))
            continue
        try:
            recycler(item.info.path)
        except OSError as exc:
            result.refused.append((item, str(exc) or "kept: Windows refused"))
            continue
        result.recycled.append(item)
        record = {
            "event": "recycle",
            "operation_id": str(uuid.uuid4()),
            "batch_id": result.batch_id,
            "timestamp": _utc_now(),
            "source": item.info.path,
            "destination": "Recycle Bin",
            "size": item.info.size,
            "category": item.category,
            "reason": item.reason,
            "keeper": item.keeper.path if item.keeper is not None else None,
            "classifier": "storage manager",
        }
        try:
            organizer.append_record(record)
        except OSError as exc:
            result.log_error = str(exc)
            result.cancelled = True
            break
    return result
