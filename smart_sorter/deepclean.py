"""Deep clean: temporary files, caches and leftovers that Windows and apps pile up.

Each kind of junk lives in a known folder (``%TEMP%``, a browser's cache…).
``analyze`` measures them read-only. ``run_clean`` clears the ones picked:

* temporary files and caches are **deleted** — apps make them again when they
  need them, and putting them in the Recycle Bin would free nothing;
* leftovers in Downloads (unfinished downloads, old installers) go to the
  **Recycle Bin** through the Storage page's own checks;
* the Recycle Bin itself is **emptied** only when that row is picked;
* empty folders are removed (an empty folder holds no data).

Safety rules for deleting: only inside the listed folders, never a folder
that holds (or is inside) your own files, never through a link, never a file
touched recently, never a read-only or system file, never a folder another
program still has a file open in, and caches only while their app is closed.
Every clean-up is written to the history log.
"""
from __future__ import annotations

import fnmatch
import glob
import heapq
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

from . import storage, winshell
from .organizer import Organizer, ScanCancelled, _utc_now

DELETE = "delete"
RECYCLE = "recycle"
EMPTY_BIN = "empty-bin"
FOLDERS = "folders"

A_READONLY = 0x1
A_HIDDEN = 0x2
A_SYSTEM = 0x4
A_DIRECTORY = 0x10
A_REPARSE = 0x400
HOUR = 3600
DAY = 86400
TOP_FILES = 15
EMPTY_FOLDER_AGE_HOURS = 1.0


@dataclass(frozen=True)
class JunkKind:
    key: str
    title: str
    detail: str
    how: str                          # DELETE, RECYCLE, EMPTY_BIN or FOLDERS
    roots: tuple[str, ...]
    group: str = "Windows"
    min_age_hours: float = 72.0
    patterns: tuple[str, ...] = ()    # name patterns (casefolded); empty means every file
    recursive: bool = True
    apps: tuple[str, ...] = ()        # programs that must be closed first (lower-case exe names)
    app_name: str = ""
    default: bool = True              # ticked on the Clean up tab
    auto: bool = False                # cleared by the optional weekly clean-up
    units: bool = False               # each top-level folder is all-or-nothing (temp folders of running apps)

    @property
    def what_happens(self) -> str:
        return {DELETE: "Deleted · apps make them again", RECYCLE: "Recycle Bin",
                EMPTY_BIN: "Emptied for good", FOLDERS: "Removed"}.get(self.how, "")


@dataclass
class JunkFinding:
    kind: JunkKind
    bytes: int = 0
    files: int = 0
    folders: list[str] = field(default_factory=list)   # empty folders (FOLDERS) to remove
    biggest: list[tuple[int, str]] = field(default_factory=list)
    items: list[storage.FileInfo] = field(default_factory=list)  # RECYCLE: exactly what was found
    blocked: str = ""                 # why it can't be cleared right now
    unreadable: int = 0

    @property
    def cleanable(self) -> bool:
        return not self.blocked and bool(self.bytes or self.files or self.folders)


@dataclass
class JunkReport:
    findings: list[JunkFinding]
    finished_at: float = 0.0
    elapsed: float = 0.0

    @property
    def total(self) -> int:
        return sum(finding.bytes for finding in self.findings if finding.cleanable)

    def by_key(self, key: str) -> JunkFinding | None:
        return next((finding for finding in self.findings if finding.kind.key == key), None)


@dataclass
class CleanOutcome:
    kind: JunkKind
    bytes: int = 0
    files: int = 0
    in_use: int = 0
    failed: int = 0
    note: str = ""
    removed: list[str] = field(default_factory=list)  # FOLDERS: exactly which folders went


@dataclass
class CleanResult:
    batch_id: str
    outcomes: list[CleanOutcome] = field(default_factory=list)
    recycle: storage.RecycleResult | None = None
    cancelled: bool = False
    log_error: str | None = None

    @property
    def bytes(self) -> int:
        return sum(outcome.bytes for outcome in self.outcomes) + (self.recycle.bytes if self.recycle else 0)

    @property
    def files(self) -> int:
        return sum(outcome.files for outcome in self.outcomes) + (len(self.recycle.recycled) if self.recycle else 0)


# --------------------------------------------------------------------------- where junk lives
def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _within(norm: str, base: str) -> bool:
    return norm == base or norm.startswith(base.rstrip("\\/") + os.sep)


@dataclass(frozen=True)
class Precious:
    """Folders that hold people's own files.

    ``around``: a junk folder may never be one of these or hold one (the home
    folder included). ``inside``: nothing is ever deleted inside these
    (Documents, Desktop, the library…; the home folder itself isn't listed,
    since %TEMP% and app caches live under it).
    """
    around: tuple[str, ...] = ()
    inside: tuple[str, ...] = ()


def precious_folders(settings=None, env: dict[str, str] | None = None) -> Precious:
    env = os.environ if env is None else env
    home = env.get("USERPROFILE") or str(Path.home())
    homes = {_norm(home)}
    found: list[str] = []
    try:
        from .known_folders import known_folder_map

        for name, path in known_folder_map().items():
            if name == "Home":
                homes.add(_norm(str(path)))  # the profile folder itself: around, not inside
            else:
                found.append(str(path))
    except Exception:
        found += [os.path.join(home, name) for name in ("Documents", "Desktop", "Downloads", "Pictures", "Music",
                                                         "Videos")]
    if settings is not None:
        found += [str(settings.library_root), str(Path(settings.log_file).parent),
                  *(str(path) for path in settings.inbox_folders),
                  *(str(path) for path in getattr(getattr(settings, "storage", None), "exclude", ()))]
    local = env.get("LOCALAPPDATA")
    if local:
        found += [os.path.join(local, "Smart File Organizer"), os.path.join(local, "Programs", "Smart File Organizer")]
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if env.get(name):
            found.append(env[name])
    inside = tuple(dict.fromkeys(_norm(path) for path in found if path))
    return Precious(around=tuple(dict.fromkeys([*sorted(homes), *inside])),
                    inside=tuple(path for path in inside if path not in homes))


def root_problem(root: str, how: str, precious: Precious) -> str | None:
    """Why a junk folder must not be cleared, or None when it's safe."""
    if not os.path.isabs(root):
        return "not a full path"
    norm = _norm(root)
    drive, rest = os.path.splitdrive(norm)
    parts = [part for part in rest.split(os.sep) if part]
    if len(parts) < 2:
        return "too close to the top of the drive"
    if how == DELETE:
        for base in precious.around:
            if _within(base, norm):
                return "it holds your own files"
        for base in precious.inside:
            if _within(norm, base):
                return "it is inside your own files"
    return None


def _globbed(*patterns: str) -> list[str]:
    found: list[str] = []
    for pattern in patterns:
        found += [path for path in glob.glob(pattern) if os.path.isdir(path)]
    return sorted(dict.fromkeys(found))


def _chromium(key: str, name: str, base: str, exe: str) -> JunkKind | None:
    if not os.path.isdir(base):
        return None
    roots = _globbed(os.path.join(base, "*", "Cache", "Cache_Data"), os.path.join(base, "*", "Code Cache"),
                     os.path.join(base, "*", "GPUCache"), os.path.join(base, "*", "DawnCache"),
                     os.path.join(base, "*", "DawnWebGPUCache"), os.path.join(base, "*", "DawnGraphiteCache"),
                     os.path.join(base, "ShaderCache"), os.path.join(base, "GrShaderCache"),
                     os.path.join(base, "GraphiteDawnCache"))
    if not roots:
        return None
    return JunkKind(key, f"{name} cache", f"Copies of web pages and pictures {name} saved to load sites faster. "
                    "You stay signed in; sites may load a little slower at first.", DELETE, tuple(roots),
                    group="Browsers", min_age_hours=0, apps=(exe,), app_name=name, default=True)


def _electron(key: str, name: str, base: str, exe: str, *, extra: Iterable[str] = ()) -> JunkKind | None:
    if not os.path.isdir(base):
        return None
    roots = _globbed(os.path.join(base, "Cache", "Cache_Data"), os.path.join(base, "Code Cache"),
                     os.path.join(base, "GPUCache"), os.path.join(base, "DawnCache"),
                     os.path.join(base, "DawnWebGPUCache"), *(os.path.join(base, item) for item in extra))
    if not roots:
        return None
    return JunkKind(key, f"{name} cache", f"Downloaded pictures and code {name} keeps to start faster. "
                    "Your messages, files and settings stay.", DELETE, tuple(roots), group="Apps",
                    min_age_hours=0, apps=(exe,), app_name=name, default=True)


def junk_kinds(settings=None, *, env: dict[str, str] | None = None, downloads: str | None = None,
               drives: Sequence[str] | None = None) -> list[JunkKind]:
    """Every kind of junk this PC has, with its folders (missing ones left out)."""
    env = os.environ if env is None else env
    local = env.get("LOCALAPPDATA", "")
    roaming = env.get("APPDATA", "")
    program_data = env.get("ProgramData", "")
    system_root = env.get("SystemRoot", env.get("windir", ""))
    kinds: list[JunkKind] = []

    temps = [path for path in dict.fromkeys(_norm(value) for value in (
        env.get("TEMP", ""), env.get("TMP", ""), os.path.join(local, "Temp") if local else "") if value)
        if os.path.isdir(path)]
    if temps:
        kinds.append(JunkKind("temp", "Temporary files", "Left behind by installers, updates and apps. "
                              "Anything used in the last 3 days is kept.", DELETE, tuple(temps),
                              min_age_hours=72, default=True, auto=True, units=True))
    if system_root and os.path.isdir(os.path.join(system_root, "Temp")):
        kinds.append(JunkKind("windows-temp", "Windows temporary files", "Windows' own temporary folder. "
                              "Reading it usually needs administrator rights.", DELETE,
                              (os.path.join(system_root, "Temp"),), min_age_hours=72, default=True, units=True))
    reports = _globbed(*(os.path.join(base, "Microsoft", "Windows", "WER", name)
                         for base in (local, program_data) if base for name in ("ReportArchive", "ReportQueue")))
    if local and os.path.isdir(os.path.join(local, "CrashDumps")):
        reports.append(os.path.join(local, "CrashDumps"))
    if reports:
        kinds.append(JunkKind("crash-reports", "Crash reports", "Error reports and memory dumps saved when an app "
                              "crashed. Only useful to developers.", DELETE, tuple(reports), min_age_hours=24,
                              default=True, auto=True))

    if local:
        for key, name, base, exe in (
                ("cache-chrome", "Chrome", os.path.join(local, "Google", "Chrome", "User Data"), "chrome.exe"),
                ("cache-edge", "Edge", os.path.join(local, "Microsoft", "Edge", "User Data"), "msedge.exe"),
                ("cache-brave", "Brave", os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data"),
                 "brave.exe"),
                ("cache-vivaldi", "Vivaldi", os.path.join(local, "Vivaldi", "User Data"), "vivaldi.exe"),
                ("cache-opera", "Opera", os.path.join(local, "Opera Software", "Opera Stable"), "opera.exe")):
            if key == "cache-opera":
                kind = _electron(key, name, base, exe)
                kind = JunkKind(kind.key, kind.title, kind.detail, kind.how, kind.roots, group="Browsers",
                                min_age_hours=0, apps=kind.apps, app_name=name) if kind else None
            else:
                kind = _chromium(key, name, base, exe)
            if kind is not None:
                kinds.append(kind)
        firefox = _globbed(os.path.join(local, "Mozilla", "Firefox", "Profiles", "*", "cache2"))
        if firefox:
            kinds.append(JunkKind("cache-firefox", "Firefox cache", "Copies of web pages Firefox saved to load sites "
                                  "faster. You stay signed in.", DELETE, tuple(firefox), group="Browsers",
                                  min_age_hours=0, apps=("firefox.exe",), app_name="Firefox"))
    if roaming:
        for key, name, base, exe, extra in (
                ("cache-discord", "Discord", os.path.join(roaming, "discord"), "discord.exe", ()),
                ("cache-slack", "Slack", os.path.join(roaming, "Slack"), "slack.exe", ()),
                ("cache-teams", "Teams (classic)", os.path.join(roaming, "Microsoft", "Teams"), "teams.exe",
                 ("Cache", "tmp")),
                ("cache-vscode", "VS Code", os.path.join(roaming, "Code"), "code.exe",
                 ("CachedData", "CachedExtensionVSIXs")),
                ("cache-zoom", "Zoom", os.path.join(roaming, "Zoom"), "zoom.exe", ())):
            kind = _electron(key, name, base, exe, extra=extra)
            if kind is not None:
                kinds.append(kind)
    if local:
        dev = _globbed(os.path.join(local, "pip", "Cache"), os.path.join(local, "pip", "cache"),
                       os.path.join(local, "npm-cache", "_cacache"), os.path.join(local, "Yarn", "Cache"),
                       os.path.join(local, "NuGet", "v3-cache"), os.path.join(local, "NuGet", "plugins-cache"),
                       os.path.join(local, "go-build"))
        if dev:
            kinds.append(JunkKind("dev-caches", "Developer package caches", "Packages pip, npm, Yarn, NuGet and Go "
                                  "downloaded before. They're downloaded again when a project needs them.", DELETE,
                                  tuple(dev), group="Developer tools", min_age_hours=24, default=False, units=True))

    download_folder = downloads
    if download_folder is None:
        try:
            from .known_folders import known_folder

            download_folder = str(known_folder("Downloads"))
        except Exception:
            download_folder = os.path.join(env.get("USERPROFILE", str(Path.home())), "Downloads")
    if download_folder and os.path.isdir(download_folder):
        kinds.append(JunkKind("partial-downloads", "Unfinished downloads", "Downloads that stopped part-way "
                              "(.crdownload, .part) and haven't changed for 2 days. They go to the Recycle Bin.",
                              RECYCLE, (download_folder,), group="Downloads", min_age_hours=48,
                              patterns=("*.crdownload", "*.part", "*.partial", "*.opdownload", "*.download"),
                              recursive=False, default=True))
        kinds.append(JunkKind("old-installers", "Old installers", "Setup files you downloaded a month or more ago. "
                              "They go to the Recycle Bin, so you can still get one back.", RECYCLE,
                              (download_folder,), group="Downloads", min_age_hours=30 * 24,
                              patterns=("*.exe", "*.msi", "*.msix", "*.msixbundle", "*.appx", "*.appxbundle"),
                              recursive=False, default=False))
    if settings is not None:
        bases = [str(settings.library_root)]
        if download_folder:
            bases.append(download_folder)
        bases = [path for path in dict.fromkeys(bases) if os.path.isdir(path)]
        if bases:
            kinds.append(JunkKind("empty-folders", "Empty folders", "Folders with nothing in them, left in your "
                                  "library and Downloads (often after an undo). No space, just clutter — so it's "
                                  "never ticked for you.", FOLDERS, tuple(bases), group="Folders",
                                  min_age_hours=EMPTY_FOLDER_AGE_HOURS, default=False))
    if drives is None:
        try:
            drives = [drive.root for drive in storage.list_drives() if not drive.locked]
        except OSError:
            drives = []
    if drives:
        kinds.append(JunkKind("recycle-bin", "Recycle Bin", "Files you deleted earlier. Emptying it frees the space "
                              "for good — open it first if you're not sure.", EMPTY_BIN, tuple(drives),
                              group="Recycle Bin", min_age_hours=0, default=False))
    return kinds


# --------------------------------------------------------------------------- reading
def _long(path: str) -> str:
    if os.name == "nt" and len(path) >= 240 and not path.startswith("\\\\"):
        return "\\\\?\\" + path
    return path


def _listing(folder: str) -> list[os.DirEntry] | None:
    try:
        with os.scandir(_long(folder)) as iterator:
            return list(iterator)
    except OSError:
        return None


def _touched(info: os.stat_result) -> float:
    birth = getattr(info, "st_birthtime", None)
    return max(info.st_mtime, float(birth) if birth is not None else 0.0)


def _matches(kind: JunkKind, name: str) -> bool:
    if not kind.patterns:
        return True
    lowered = name.casefold()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in kind.patterns)


@dataclass
class _Unit:
    files: list[tuple[str, int, int, int, float]] = field(default_factory=list)  # path, size, mtime_ns, attrs, birth
    dirs: list[str] = field(default_factory=list)
    fresh: bool = False
    unreadable: int = 0


def _gather(kind: JunkKind, root: str, *, cutoff: float, should_cancel: Callable[[], bool]) -> list[_Unit]:
    """Old-enough files under one root, grouped into all-or-nothing units."""
    entries = _listing(root)
    if entries is None:
        return [_Unit(unreadable=1)]
    units: list[_Unit] = []
    loose = _Unit()
    for entry in entries:
        if should_cancel():
            raise ScanCancelled()
        unit = _Unit() if kind.units else loose
        _take(kind, entry, unit, cutoff=cutoff, should_cancel=should_cancel, depth=0)
        if kind.units and (unit.files or unit.dirs or unit.fresh or unit.unreadable):
            units.append(unit)
    if loose.files or loose.dirs or loose.unreadable:
        units.append(loose)
    return units


def _take(kind: JunkKind, entry: os.DirEntry, unit: _Unit, *, cutoff: float, should_cancel: Callable[[], bool],
          depth: int) -> None:
    try:
        info = entry.stat(follow_symlinks=False)
    except OSError:
        unit.unreadable += 1
        return
    attrs = getattr(info, "st_file_attributes", 0)
    if attrs & A_REPARSE or entry.is_symlink():
        return  # never through a link (and never a link itself)
    if attrs & A_DIRECTORY if os.name == "nt" else entry.is_dir(follow_symlinks=False):
        if not kind.recursive:
            return
        if _touched(info) >= cutoff:
            unit.fresh = True
        children = _listing(entry.path)
        if children is None:
            unit.unreadable += 1
            unit.fresh = True  # can't see inside: leave the whole unit alone
            return
        unit.dirs.append(entry.path)
        for child in children:
            if should_cancel():
                raise ScanCancelled()
            _take(kind, child, unit, cutoff=cutoff, should_cancel=should_cancel, depth=depth + 1)
        return
    if attrs & (A_SYSTEM | A_READONLY) or not _matches(kind, entry.name):
        if attrs & (A_SYSTEM | A_READONLY):
            unit.fresh = unit.fresh or kind.units  # a protected file: the unit isn't ours to empty
        return
    if kind.how == RECYCLE and attrs & A_HIDDEN:
        return
    if _touched(info) >= cutoff:
        unit.fresh = True
        return
    birth = getattr(info, "st_birthtime", None)
    unit.files.append((entry.path, info.st_size, info.st_mtime_ns, attrs, float(birth) if birth is not None else 0.0))


def _empty_folders(base: str, *, cutoff: float, should_cancel: Callable[[], bool],
                   keep: Sequence[str] = ()) -> list[str]:
    """Folders below ``base`` with no files at any depth, deepest first.

    ``base`` itself and the folders in ``keep`` (Documents, Downloads…) are
    never listed, however empty.
    """
    found: list[str] = []
    kept = set(keep)

    def visit(folder: str, top: bool) -> bool:
        if should_cancel():
            raise ScanCancelled()
        entries = _listing(folder)
        if entries is None:
            return False
        empty = True
        names = {entry.name.casefold() for entry in entries}
        if names & storage.REPO_MARKERS:
            return False
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                empty = False
                continue
            attrs = getattr(info, "st_file_attributes", 0)
            is_dir = attrs & A_DIRECTORY if os.name == "nt" else entry.is_dir(follow_symlinks=False)
            if not is_dir or attrs & (A_REPARSE | A_HIDDEN | A_SYSTEM) or entry.is_symlink():
                empty = False
                continue
            if not visit(entry.path, False):
                empty = False
        if empty and not top:
            if _norm(folder) in kept:
                return False
            try:
                info = os.stat(_long(folder))
            except OSError:
                return False
            if _touched(info) >= cutoff:
                return False
            found.append(folder)
        return empty

    norm = _norm(base)
    parts = [part for part in os.path.splitdrive(norm)[1].split(os.sep) if part]
    if len(parts) < 2:  # never sweep a whole drive or C:\Users
        return found
    visit(base, True)
    return found


def analyze(kinds: Sequence[JunkKind], *, precious: Precious = Precious(), now: float | None = None,
            should_cancel: Callable[[], bool] = lambda: False, running: set[str] | None = None,
            bin_info: Callable[[str], tuple[int, int] | None] | None = winshell.recycle_bin_info,
            on_progress: Callable[[storage.ScanProgress], None] | None = None) -> JunkReport:
    """Measure every kind of junk (read-only)."""
    started = time.monotonic()
    moment = time.time() if now is None else now
    if running is None:
        try:
            running = winshell.running_processes()
        except OSError:
            running = set()
    findings: list[JunkFinding] = []
    for position, kind in enumerate(kinds):
        if should_cancel():
            raise ScanCancelled()
        if on_progress is not None:
            on_progress(storage.ScanProgress("junk", position / max(1, len(kinds)), kind.title, 0, position))
        finding = JunkFinding(kind)
        findings.append(finding)
        if kind.how == EMPTY_BIN:
            for root in kind.roots:
                info = bin_info(root) if bin_info is not None else None
                if info:
                    finding.bytes += info[0]
                    finding.files += info[1]
            continue
        problems = [root_problem(root, kind.how, precious) for root in kind.roots]
        if problems and all(problems):
            finding.blocked = f"Left alone: {problems[0]}"
            continue
        cutoff = moment - kind.min_age_hours * HOUR
        if kind.how == FOLDERS:
            for root in kind.roots:
                finding.folders += _empty_folders(root, cutoff=cutoff, should_cancel=should_cancel,
                                                  keep=precious.around)
            finding.files = len(finding.folders)
            continue
        top: list[tuple[int, str]] = []
        for index, root in enumerate(kind.roots):
            if problems and problems[index]:
                continue
            for unit in _gather(kind, root, cutoff=cutoff, should_cancel=should_cancel):
                finding.unreadable += unit.unreadable
                if unit.fresh and kind.units:
                    continue
                for path, size, mtime_ns, attrs, birth in unit.files:
                    finding.bytes += size
                    finding.files += 1
                    if len(top) < TOP_FILES:
                        heapq.heappush(top, (size, path))
                    elif size > top[0][0]:
                        heapq.heapreplace(top, (size, path))
                    if kind.how == RECYCLE:
                        flags = storage.entry_flags(attrs)
                        if len(path) >= storage.MAX_RECYCLE_PATH:
                            flags |= storage.F_LONG
                        finding.items.append(storage.FileInfo(path, size, size, mtime_ns, birth, attrs, flags))
        finding.biggest = sorted(top, reverse=True)
        if finding.unreadable and not finding.files and all(_listing(root) is None for root in kind.roots):
            finding.blocked = "Needs administrator rights to read"
        elif kind.apps and running & set(kind.apps):
            finding.blocked = f"Close {kind.app_name or kind.title} first"
    return JunkReport(findings, time.time(), time.monotonic() - started)


# --------------------------------------------------------------------------- clearing
def _remove_file(path: str) -> bool:
    try:
        os.remove(_long(path))
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _clear_unit(unit: _Unit, outcome: CleanOutcome, in_use: Callable[[str], bool],
                should_cancel: Callable[[], bool], *, all_or_nothing: bool) -> None:
    if all_or_nothing:
        busy = next((path for path, *_ in unit.files if in_use(path)), None)
        if busy is not None:
            outcome.in_use += len(unit.files)
            return
    for path, size, *_ in unit.files:
        if should_cancel():
            raise ScanCancelled()
        if _remove_file(path):
            outcome.bytes += size
            outcome.files += 1
        else:
            outcome.in_use += 1
    for folder in sorted(unit.dirs, key=len, reverse=True):
        try:
            os.rmdir(_long(folder))  # only succeeds when it's empty
        except OSError:
            pass


def _file_in_use(path: str) -> bool:
    from .fileops import in_use

    return in_use(Path(path))


def clean_kind(finding: JunkFinding, *, precious: Precious, now: float | None = None,
               should_cancel: Callable[[], bool] = lambda: False, running: set[str] | None = None,
               in_use: Callable[[str], bool] = _file_in_use, hwnd: int = 0,
               empty_bin: Callable[[str, int], None] | None = None) -> CleanOutcome:
    """Clear one kind of junk again from scratch (what is junk *now*, by the same rules)."""
    kind = finding.kind
    outcome = CleanOutcome(kind)
    moment = time.time() if now is None else now
    if kind.apps:
        if running is None:
            running = winshell.running_processes()
        if running & set(kind.apps):
            outcome.note = f"{kind.app_name or kind.title} is open"
            return outcome
    if kind.how == EMPTY_BIN:
        emptier = empty_bin or (lambda root, window: winshell.empty_recycle_bin(root, hwnd=window))
        for root in kind.roots:
            before = winshell.recycle_bin_info(root) if empty_bin is None else None
            try:
                emptier(root, hwnd)
            except OSError as exc:
                outcome.failed += 1
                outcome.note = str(exc)
                continue
            if before:
                outcome.bytes += before[0]
                outcome.files += before[1]
        if empty_bin is not None:
            outcome.bytes, outcome.files = finding.bytes, finding.files
        return outcome
    cutoff = moment - kind.min_age_hours * HOUR
    if kind.how == FOLDERS:
        keep = set(precious.around)
        for folder in finding.folders:
            if should_cancel():
                raise ScanCancelled()
            if _norm(folder) in keep:
                continue
            try:
                os.rmdir(_long(folder))  # refuses a folder that isn't empty any more
                outcome.files += 1
                outcome.removed.append(folder)
            except OSError:
                outcome.failed += 1
        return outcome
    if kind.how != DELETE:
        return outcome
    for root in kind.roots:
        if root_problem(root, kind.how, precious):
            continue
        for unit in _gather(kind, root, cutoff=cutoff, should_cancel=should_cancel):
            if unit.fresh and kind.units:
                continue
            _clear_unit(unit, outcome, in_use, should_cancel, all_or_nothing=kind.units)
    return outcome


def run_clean(findings: Sequence[JunkFinding], *, organizer: Organizer, precious: Precious,
              guard: storage.Guard | None = None, recycler: Callable[[str], None] | None = None,
              policy: Callable[[str], tuple[bool, int | None]] = winshell.recycle_bin_policy,
              should_cancel: Callable[[], bool] = lambda: False, hwnd: int = 0,
              on_progress: Callable[[int, int, str], None] | None = None,
              in_use: Callable[[str], bool] = _file_in_use, running: set[str] | None = None,
              empty_bin: Callable[[str, int], None] | None = None, lock=None,
              now: float | None = None) -> CleanResult:
    """Clear the chosen findings and write one history record per kind.

    Leftovers in Downloads (RECYCLE) go through the Storage page's own
    ``plan_recycle`` → ``verify_recycle`` → ``recycle_items`` checks.
    ``lock`` (the app's file lock) is held while files are removed.
    """
    result = CleanResult(str(uuid.uuid4()))
    if not organizer.log_writable():
        raise OSError(f"Can't write the history log ({organizer.settings.log_file}), so nothing was cleaned.")
    to_recycle = [item for finding in findings if finding.kind.how == RECYCLE and not finding.blocked
                  for item in finding.items]
    others = [finding for finding in findings if finding.kind.how != RECYCLE and not finding.blocked]
    total = len(others) + (1 if to_recycle else 0)
    if running is None and any(finding.kind.apps for finding in others):
        running = winshell.running_processes()

    class _NoLock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    guarded = lock if lock is not None else _NoLock()
    for position, finding in enumerate(others):
        if should_cancel():
            result.cancelled = True
            break
        if on_progress is not None:
            on_progress(position, total, f"Cleaning {finding.kind.title.lower()}")
        try:
            with guarded:
                outcome = clean_kind(finding, precious=precious, now=now, should_cancel=should_cancel,
                                     running=running, in_use=in_use, hwnd=hwnd, empty_bin=empty_bin)
        except ScanCancelled:
            result.cancelled = True
            break
        result.outcomes.append(outcome)
        if not (outcome.files or outcome.bytes):
            continue
        record = {
            "event": "clean",
            "operation_id": str(uuid.uuid4()),
            "batch_id": result.batch_id,
            "timestamp": _utc_now(),
            "category": finding.kind.title,
            "key": finding.kind.key,
            "files": outcome.files,
            "size": outcome.bytes,
            "in_use": outcome.in_use,
            "destination": {DELETE: "Deleted", EMPTY_BIN: "Recycle Bin emptied", FOLDERS: "Removed"}.get(
                finding.kind.how, ""),
            "source": "; ".join(finding.kind.roots)[:1000],
            "classifier": "deep clean",
        }
        if outcome.removed:
            record["folders"] = outcome.removed[:500]  # so Activity can say exactly which ones
        try:
            organizer.append_record(record)
        except OSError as exc:
            result.log_error = str(exc)
            result.cancelled = True
            return result
    if to_recycle and not result.cancelled and guard is not None and recycler is not None:
        if on_progress is not None:
            on_progress(total - 1, total, "Moving leftovers to the Recycle Bin")
        titles = {id(info): finding.kind.title for finding in findings for info in finding.items}
        items = [storage.RecycleItem(info, "Junk", titles.get(id(info), "Junk")) for info in to_recycle]
        ready, refused = storage.plan_recycle(items, guard, policy=policy)
        try:
            verified, stale = storage.verify_recycle(ready, should_cancel=should_cancel)
        except ScanCancelled:
            result.cancelled = True
            return result
        with guarded:
            recycled = storage.recycle_items(verified, organizer=organizer, recycler=recycler,
                                             should_cancel=should_cancel)
        recycled.refused[:0] = [*refused, *stale]
        result.recycle = recycled
        if recycled.log_error:
            result.log_error = recycled.log_error
    return result


def auto_kinds(kinds: Iterable[JunkKind]) -> list[JunkKind]:
    """The kinds the weekly automatic clean-up may clear without asking."""
    return [kind for kind in kinds if kind.auto and kind.how == DELETE]
