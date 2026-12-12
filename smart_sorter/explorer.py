"""Explorer's right-click menu for files: Smart File Organizer ▸ Sort now / Preview where they'd go.

Why a "DropTarget" verb rather than a command line
--------------------------------------------------
A classic menu entry (``"app.exe" "%1"``) is run once for *each* selected file,
so forty files would start forty copies of the app. A DropTarget entry makes
Explorer start the app once, as a COM local server (``LocalServer32``, which
Windows starts with ``-Embedding``), and "drop" the whole selection on it with
``IDropTarget::Drop`` as one CF_HDROP list of paths. The server runs in its own
process: nothing is loaded into Explorer, so a problem here can't crash it.
Everything lives under HKCU\\Software\\Classes, so no admin rights are needed.

The COM objects are built with ctypes (two vtables), so there is no extra
dependency. On Windows 11 these entries sit under "Show more options" (or
Shift+right-click), like every classic menu entry; only MSIX-packaged apps
can add to the short menu.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import sys
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, ContextManager, Iterable

from .config import Settings
from .models import PlannedMove

log = logging.getLogger(__name__)

LOG_NAME = "explorer.log"  # helper processes log here, so they never rotate the app's own log under it
CLASSES = r"Software\Classes"
FILES_VERB = r"*\shell\SmartFileOrganizer"
FILES_MENU = "SmartFileOrganizer.FilesMenu"  # the cascade's own verbs live under this key
FOLDER_VERB = r"Directory\shell\SmartFileOrganizer"
BACKGROUND_VERB = r"Directory\Background\shell\SmartFileOrganizer"
ACTIONS = ("sort", "preview")
CLSIDS = {
    "sort": "{98863A73-E6DE-4E3A-ACD2-897E15502236}",
    "preview": "{59E63D57-9012-40E1-A6D5-DF8E07A082D0}",
}
TITLES = {"sort": "Sort now", "preview": "Preview where they'd go…"}
SORT_MUTEX = "Local\\SmartFileOrganizer.ExplorerSort"


# ------------------------------------------------------------------ choosing files
@dataclass(frozen=True)
class Selection:
    files: list[Path]
    left_out: list[tuple[Path, str]] = field(default_factory=list)


def _matches(path: Path, patterns: Iterable[str]) -> bool:
    name, full = path.name.casefold(), str(path).casefold()
    return any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(full, pattern) for pattern in patterns)


def gather(paths: Iterable[str | Path], settings: Settings) -> Selection:
    """The files a right-click selection stands for, and why any are left out.

    A file the person picked is taken even if it is hidden or already in the
    library (it may be misfiled). Kinds the settings never move (shortcuts,
    ``desktop.ini``, ignore patterns) and Office lock files are left out and
    named. A folder in the selection stands for the files directly inside it,
    chosen as previewing that folder would.
    """
    from .organizer import Organizer

    files: list[Path] = []
    left_out: list[tuple[Path, str]] = []
    seen: set[str] = set()
    organizer: Organizer | None = None

    def add(path: Path) -> None:
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            files.append(path)

    for raw in paths:
        path = Path(raw)
        try:
            if path.is_symlink():
                left_out.append((path, "it's a link, not the file itself"))
            elif path.is_dir():
                organizer = organizer or Organizer(settings)
                for found in organizer.discover(path, recursive=False):
                    add(found)
            elif not path.exists():
                left_out.append((path, "it's no longer there"))
            elif not path.is_file():
                left_out.append((path, "it isn't a file"))
            elif path.name.startswith("~$"):
                left_out.append((path, "it's an Office lock file"))
            elif path.suffix.casefold() in settings.ignored_extensions:
                left_out.append((path, f"{path.suffix.lower()} files are never moved (see ignored types)"))
            elif _matches(path, settings.ignore_patterns):
                left_out.append((path, "it matches one of your ignore patterns"))
            else:
                add(path.resolve())
        except OSError as exc:
            left_out.append((path, exc.strerror or str(exc)))
    return Selection(files, left_out)


@dataclass(frozen=True)
class SortOutcome:
    """What sorting a selection did. ``moves`` holds what really happened."""

    picked: int
    batch_id: str = ""
    moves: list[PlannedMove] = field(default_factory=list)
    failures: list[tuple[PlannedMove, str]] = field(default_factory=list)
    left_out: list[tuple[Path, str]] = field(default_factory=list)
    in_place: int = 0
    ai_error: str | None = None

    @property
    def moved(self) -> list[PlannedMove]:
        return [move for move in self.moves if move.note != "duplicate skipped"]

    @property
    def skipped_duplicates(self) -> int:
        return sum(1 for move in self.moves if move.note == "duplicate skipped")


def sort_selection(settings: Settings, paths: Iterable[str | Path], *, lock: ContextManager[object] | None = None,
                   on_progress: Callable[[int, int, Path], None] | None = None,
                   should_cancel: Callable[[], bool] | None = None) -> SortOutcome:
    """Plan and move the picked files in one undoable batch."""
    from .organizer import Organizer

    selection = gather(paths, settings)
    organizer = Organizer(settings)
    planned = organizer.plan(selection.files, on_progress=on_progress, should_cancel=should_cancel)
    left_out = selection.left_out + [(path, f"it couldn't be read ({why})") for path, why in organizer.last_plan_errors]
    in_place, ai_error = organizer.last_skipped_in_place, organizer.classifier.last_ai_error
    if not planned:
        return SortOutcome(len(selection.files), left_out=left_out, in_place=in_place, ai_error=ai_error)
    with lock if lock is not None else nullcontext():
        batch_id, results = organizer.apply(planned, on_progress=on_progress)
    return SortOutcome(len(selection.files), batch_id, results, list(organizer.last_failures), left_out,
                       in_place, ai_error)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def describe(outcome: SortOutcome, *, home: Path | None = None, limit: int = 3) -> tuple[str, str, Path | None]:
    """(title, message, folder to open) for the notification after Sort now."""
    from .notifier import friendly_folder

    home = home or Path.home()
    moved = outcome.moved
    lines: list[str] = []
    if moved:
        title = f"Sorted {_plural(len(moved), 'file')}"
        folders = {move.destination.parent for move in moved}
        if len(folders) > 1:
            title += f" into {len(folders)} folders"
        lines += [f"{move.source.name} → {friendly_folder(move.destination.parent, home)}" for move in moved[:limit]]
        if len(moved) > limit:
            lines.append(f"…and {len(moved) - limit} more")
    elif outcome.failures:
        title = "Nothing was moved"
    elif outcome.picked and outcome.in_place + outcome.skipped_duplicates >= outcome.picked:
        title = "Already sorted"
        lines.append("These files are already where they belong." if outcome.picked > 1 else
                     "This file is already where it belongs.")
    else:
        title = "Nothing to sort"
    extras = []
    if moved and outcome.in_place:
        extras.append(f"{outcome.in_place} already in place")
    if outcome.skipped_duplicates:
        extras.append(f"{_plural(outcome.skipped_duplicates, 'duplicate')} left where {'it was' if outcome.skipped_duplicates == 1 else 'they were'}")
    if outcome.failures:
        extras.append(f"{len(outcome.failures)} stayed put (open in another app?)")
    if outcome.left_out:
        first = outcome.left_out[0]
        extras.append(f"{first[0].name} left out: {first[1]}" if len(outcome.left_out) == 1 else
                      f"{len(outcome.left_out)} left out — they can't be sorted")
    if extras:
        lines.append(" · ".join(extras))
    if moved:
        lines.append("Undo it from Activity in Smart File Organizer.")
    folder = moved[0].destination.parent if moved else None
    return title, "\n".join(lines), folder


def sort_now(paths: list[str], config_path: Path) -> int:
    """Explorer's *Sort now* while the app is closed: sort, notify, exit.

    Two quick right-clicks take turns (a named mutex) rather than racing.
    """
    from . import notifier
    from .config import load_settings

    with _named_mutex(SORT_MUTEX):
        settings = load_settings(config_path)
        outcome = sort_selection(settings, paths)
    log.info("Sorted from Explorer: %d picked, %d moved, %d failed, %d left out (batch %s)", outcome.picked,
             len(outcome.moved), len(outcome.failures), len(outcome.left_out), outcome.batch_id or "-")
    for path, why in outcome.left_out:
        log.info("Left out %s: %s", path, why)
    title, message, folder = describe(outcome)
    notifier.notify(title, message, open_folder=folder)
    return 0


class _named_mutex:
    """Hold a named Windows mutex for the ``with`` block (no-op elsewhere)."""

    def __init__(self, name: str, timeout: float = 600.0) -> None:
        self.name, self.timeout, self.handle = name, timeout, None

    def __enter__(self) -> "_named_mutex":
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.ReleaseMutex.argtypes = kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self.kernel32 = kernel32
            self.handle = kernel32.CreateMutexW(None, False, self.name)
            if self.handle and kernel32.WaitForSingleObject(self.handle, int(self.timeout * 1000)) not in (0, 0x80):
                kernel32.CloseHandle(self.handle)  # waited long enough: go ahead rather than drop the request
                self.handle = None
        return self

    def __exit__(self, *exc: object) -> None:
        if self.handle:
            self.kernel32.ReleaseMutex(self.handle)
            self.kernel32.CloseHandle(self.handle)
            self.handle = None


# ------------------------------------------------------------------ registry
@dataclass(frozen=True)
class MenuValue:
    key: str    # below Software\Classes
    name: str   # "" is the key's default value
    value: str


def _app_icon() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}",0'
    return str(Path(__file__).resolve().parent / "assets" / "organizer.ico")


def menu_values(command: Callable[..., str] | None = None, icon: str | None = None) -> list[MenuValue]:
    """Every registry value the right-click menus need, for this copy of the app."""
    if command is None:
        from .winshell import launch_command as command
    icon = icon or _app_icon()
    values = [
        MenuValue(FILES_VERB, "MUIVerb", "Smart File Organizer"),
        MenuValue(FILES_VERB, "Icon", icon),
        MenuValue(FILES_VERB, "MultiSelectModel", "Player"),  # stay on the menu for any number of files
        MenuValue(FILES_VERB, "ExtendedSubCommandsKey", FILES_MENU),
    ]
    for index, action in enumerate(ACTIONS, start=1):
        verb = rf"{FILES_MENU}\shell\{index}{action}"
        clsid = CLSIDS[action]
        values += [
            MenuValue(verb, "MUIVerb", TITLES[action]),
            MenuValue(verb, "Icon", icon),
            MenuValue(verb, "MultiSelectModel", "Player"),
            MenuValue(rf"{verb}\DropTarget", "CLSID", clsid),
            MenuValue(rf"CLSID\{clsid}", "", f"Smart File Organizer: {TITLES[action].rstrip('…').lower()}"),
            MenuValue(rf"CLSID\{clsid}\LocalServer32", "", command("--explorer", action)),
        ]
    values += [
        MenuValue(FOLDER_VERB, "", "Tidy with Smart File Organizer"),
        MenuValue(FOLDER_VERB, "Icon", icon),
        MenuValue(rf"{FOLDER_VERB}\command", "", command("--folder") + ' "%1"'),
        MenuValue(BACKGROUND_VERB, "", "Tidy this folder with Smart File Organizer"),
        MenuValue(BACKGROUND_VERB, "Icon", icon),
        MenuValue(rf"{BACKGROUND_VERB}\command", "", command("--folder") + ' "%V"'),
    ]
    return values


def menu_keys() -> list[str]:
    """The keys ``register`` creates that ``unregister`` removes, whole."""
    return [FILES_VERB, FILES_MENU, *(rf"CLSID\{clsid}" for clsid in CLSIDS.values()), FOLDER_VERB, BACKGROUND_VERB]


def _delete_tree(winreg, hive: int, key: str) -> None:  # noqa: ANN001 - the winreg module
    try:
        handle = winreg.OpenKey(hive, key, 0, winreg.KEY_READ | winreg.KEY_WRITE)
    except FileNotFoundError:
        return
    with handle:
        children = []
        index = 0
        while True:
            try:
                children.append(winreg.EnumKey(handle, index))
            except OSError:
                break
            index += 1
    for child in children:
        _delete_tree(winreg, hive, rf"{key}\{child}")
    try:
        winreg.DeleteKey(hive, key)
    except FileNotFoundError:
        pass


def register(*, root: str = CLASSES, command: Callable[..., str] | None = None, icon: str | None = None) -> None:
    """Add the file and folder menus for this copy of the app (replacing any older ones)."""
    import winreg

    unregister(root=root, notify=False)
    for item in menu_values(command, icon):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{root}\{item.key}") as key:
            winreg.SetValueEx(key, item.name, 0, winreg.REG_SZ, item.value)
    if root == CLASSES:
        _notify_shell()


def unregister(*, root: str = CLASSES, notify: bool = True) -> None:
    import winreg

    for key in menu_keys():
        _delete_tree(winreg, winreg.HKEY_CURRENT_USER, rf"{root}\{key}")
    if notify and root == CLASSES:
        _notify_shell()


def registered(*, root: str = CLASSES) -> bool:
    """Whether the file menu is there and its server is set up."""
    if os.name != "nt":
        return False
    import winreg

    try:
        for key in (FILES_VERB, rf"CLSID\{CLSIDS['sort']}\LocalServer32"):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{root}\{key}"):
                pass
        return True
    except OSError:
        return False


def _notify_shell() -> None:
    """Tell Explorer that menus changed (SHCNE_ASSOCCHANGED), so it drops cached ones."""
    try:
        import ctypes

        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass


def allow_foreground() -> None:
    """Let the already-open window come to the front for the request we hand it."""
    try:
        import ctypes

        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # type: ignore[attr-defined]  # ASFW_ANY
    except (AttributeError, OSError):
        pass


# ------------------------------------------------------------------ COM server
def _hr(code: int) -> int:
    """An HRESULT as the signed 32-bit number ctypes hands back to COM."""
    return code - (1 << 32) if code & 0x80000000 else code


S_OK = 0
E_NOINTERFACE = _hr(0x80004002)
E_POINTER = _hr(0x80004003)
E_FAIL = _hr(0x80004005)
E_UNEXPECTED = _hr(0x8000FFFF)
CLASS_E_NOAGGREGATION = _hr(0x80040110)
IID_IUNKNOWN = "{00000000-0000-0000-C000-000000000046}"
IID_ICLASSFACTORY = "{00000001-0000-0000-C000-000000000046}"
IID_IDROPTARGET = "{00000122-0000-0000-C000-000000000046}"
IID_IDATAOBJECT = "{0000010E-0000-0000-C000-000000000046}"
CF_HDROP = 15
DVASPECT_CONTENT = 1
TYMED_HGLOBAL = 1
DROPEFFECT_COPY = 1
CLSCTX_LOCAL_SERVER = 4
REGCLS_SINGLEUSE = 0
COINIT_APARTMENTTHREADED = 2

_COM: dict[str, object] = {}


def _com() -> dict[str, object]:
    """ctypes types, prototypes and Windows functions, made once (Windows only)."""
    if _COM:
        return _COM
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8)]

    class FORMATETC(ctypes.Structure):
        _fields_ = [("cfFormat", wintypes.WORD), ("ptd", ctypes.c_void_p), ("dwAspect", wintypes.DWORD),
                    ("lindex", wintypes.LONG), ("tymed", wintypes.DWORD)]

    class STGMEDIUM(ctypes.Structure):
        _fields_ = [("tymed", wintypes.DWORD), ("handle", ctypes.c_void_p), ("pUnkForRelease", ctypes.c_void_p)]

    hresult, void_p, dword = ctypes.c_long, ctypes.c_void_p, ctypes.c_ulong
    # POINTL is passed by value; c_int64 has the same size and calling convention on x86 and x64.
    point = ctypes.c_int64
    prototypes = {
        "qi": ctypes.WINFUNCTYPE(hresult, void_p, ctypes.POINTER(GUID), ctypes.POINTER(void_p)),
        "ref": ctypes.WINFUNCTYPE(ctypes.c_ulong, void_p),
        "create": ctypes.WINFUNCTYPE(hresult, void_p, void_p, ctypes.POINTER(GUID), ctypes.POINTER(void_p)),
        "lock": ctypes.WINFUNCTYPE(hresult, void_p, ctypes.c_int),
        "enter": ctypes.WINFUNCTYPE(hresult, void_p, void_p, dword, point, ctypes.POINTER(dword)),
        "over": ctypes.WINFUNCTYPE(hresult, void_p, dword, point, ctypes.POINTER(dword)),
        "leave": ctypes.WINFUNCTYPE(hresult, void_p),
        "get_data": ctypes.WINFUNCTYPE(hresult, void_p, ctypes.POINTER(FORMATETC), ctypes.POINTER(STGMEDIUM)),
    }
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [void_p, dword]
    ole32.CoInitializeEx.restype = hresult
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoRegisterClassObject.argtypes = [ctypes.POINTER(GUID), void_p, dword, dword, ctypes.POINTER(dword)]
    ole32.CoRegisterClassObject.restype = hresult
    ole32.CoRevokeClassObject.argtypes = [dword]
    ole32.CoRevokeClassObject.restype = hresult
    ole32.ReleaseStgMedium.argtypes = [ctypes.POINTER(STGMEDIUM)]
    ole32.ReleaseStgMedium.restype = None
    ole32.CoTaskMemFree.argtypes = [void_p]
    ole32.CoTaskMemFree.restype = None
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.DragQueryFileW.argtypes = [void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    shell32.DragQueryFileW.restype = ctypes.c_uint
    shell32.SHParseDisplayName.argtypes = [ctypes.c_wchar_p, void_p, ctypes.POINTER(void_p), dword, void_p]
    shell32.SHParseDisplayName.restype = hresult
    shell32.ILFindLastID.argtypes = [void_p]
    shell32.ILFindLastID.restype = void_p
    shell32.SHCreateDataObject.argtypes = [void_p, ctypes.c_uint, ctypes.POINTER(void_p), void_p,
                                           ctypes.POINTER(GUID), ctypes.POINTER(void_p)]
    shell32.SHCreateDataObject.restype = hresult
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, ctypes.c_uint, void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    _COM.update(ctypes=ctypes, GUID=GUID, FORMATETC=FORMATETC, STGMEDIUM=STGMEDIUM, ole32=ole32,
                shell32=shell32, user32=user32, MSG=wintypes.MSG, **prototypes)
    return _COM


def _guid(text: str):  # noqa: ANN202 - a GUID structure
    return _com()["GUID"].from_buffer_copy(uuid.UUID(text).bytes_le)  # type: ignore[union-attr]


def _method(pointer: int, index: int, prototype: str):  # noqa: ANN202 - a ctypes function
    """Method ``index`` of the COM object at ``pointer``, callable from Python."""
    com = _com()
    ctypes = com["ctypes"]
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents  # type: ignore[attr-defined]
    return com[prototype](table[index])  # type: ignore[operator]


def hdrop_paths(data_object: int) -> list[str]:
    """The file paths in a CF_HDROP data object (what Explorer drops)."""
    com = _com()
    ctypes = com["ctypes"]
    wanted = com["FORMATETC"](CF_HDROP, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)  # type: ignore[operator]
    medium = com["STGMEDIUM"]()  # type: ignore[operator]
    result = _method(data_object, 3, "get_data")(data_object, ctypes.byref(wanted), ctypes.byref(medium))  # type: ignore[attr-defined]
    if result != S_OK:
        raise OSError(f"Explorer didn't hand over the file names (0x{result & 0xFFFFFFFF:08X})")
    shell32 = com["shell32"]
    paths: list[str] = []
    try:
        for index in range(shell32.DragQueryFileW(medium.handle, 0xFFFFFFFF, None, 0)):  # type: ignore[attr-defined]
            length = shell32.DragQueryFileW(medium.handle, index, None, 0)  # type: ignore[attr-defined]
            buffer = ctypes.create_unicode_buffer(length + 1)  # type: ignore[attr-defined]
            shell32.DragQueryFileW(medium.handle, index, buffer, length + 1)  # type: ignore[attr-defined]
            if buffer.value:
                paths.append(buffer.value)
    finally:
        com["ole32"].ReleaseStgMedium(ctypes.byref(medium))  # type: ignore[attr-defined]
    return paths


class _ComObject:
    """One COM object: a vtable of Python callbacks and the struct that points at it."""

    def __init__(self, interfaces: tuple[str, ...], methods: list[tuple[str, Callable[..., int]]]) -> None:
        com = _com()
        ctypes = com["ctypes"]
        self.refs = 0
        self.interfaces = {bytes(_guid(iid)) for iid in (IID_IUNKNOWN, *interfaces)}
        self.callbacks = [com["qi"](self._query), com["ref"](self._add_ref), com["ref"](self._release)]  # type: ignore[operator]
        self.callbacks += [com[kind](self._guarded(function)) for kind, function in methods]  # type: ignore[operator]
        self.table = (ctypes.c_void_p * len(self.callbacks))(  # type: ignore[attr-defined]
            *[ctypes.cast(callback, ctypes.c_void_p).value for callback in self.callbacks])  # type: ignore[attr-defined]
        self.instance = (ctypes.c_void_p * 1)(ctypes.addressof(self.table))  # type: ignore[attr-defined]
        self.pointer: int = ctypes.addressof(self.instance)  # type: ignore[attr-defined]

    @staticmethod
    def _guarded(function: Callable[..., int]) -> Callable[..., int]:
        def call(*args: object) -> int:
            try:
                return function(*args)
            except Exception:  # an exception must never reach COM as a silent S_OK
                log.exception("Explorer menu: %s failed", getattr(function, "__name__", "call"))
                return E_UNEXPECTED
        return call

    def _query(self, this: int, iid, out) -> int:  # noqa: ANN001 - ctypes pointers
        if not out:
            return E_POINTER
        if iid and bytes(iid.contents) in self.interfaces:
            out[0] = this
            self.refs += 1
            return S_OK
        out[0] = None
        return E_NOINTERFACE

    def _add_ref(self, this: int) -> int:
        self.refs += 1
        return self.refs

    def _release(self, this: int) -> int:
        self.refs = max(0, self.refs - 1)
        return self.refs


class DropServer:
    """IClassFactory + IDropTarget: collects the paths Explorer drops on us."""

    def __init__(self) -> None:
        self.paths: list[str] | None = None
        self.created = False
        self.cancelled = False
        self.target = _ComObject((IID_IDROPTARGET,), [
            ("enter", self._drag_enter), ("over", self._drag_over), ("leave", self._drag_leave),
            ("enter", self._drop)])
        self.factory = _ComObject((IID_ICLASSFACTORY,), [("create", self._create), ("lock", self._lock)])

    @property
    def finished(self) -> bool:
        return self.paths is not None or self.cancelled

    # IClassFactory
    def _create(self, this: int, outer: int, iid, out) -> int:  # noqa: ANN001
        if not out:
            return E_POINTER
        out[0] = None
        if outer:
            return CLASS_E_NOAGGREGATION
        self.created = True
        return self.target._query(self.target.pointer, iid, out)

    def _lock(self, this: int, lock: int) -> int:
        return S_OK

    # IDropTarget
    @staticmethod
    def _accept(effect) -> None:  # noqa: ANN001
        if effect:
            effect[0] = DROPEFFECT_COPY

    def _drag_enter(self, this: int, data: int, keys: int, point: int, effect) -> int:  # noqa: ANN001
        self._accept(effect)
        return S_OK

    def _drag_over(self, this: int, keys: int, point: int, effect) -> int:  # noqa: ANN001
        self._accept(effect)
        return S_OK

    def _drag_leave(self, this: int) -> int:
        self.cancelled = True
        return S_OK

    def _drop(self, this: int, data: int, keys: int, point: int, effect) -> int:  # noqa: ANN001
        try:
            self.paths = hdrop_paths(data) if data else []
        except OSError:
            log.exception("Explorer menu: couldn't read the selection")
            self.paths = []
            return E_FAIL
        self._accept(effect)
        return S_OK


def receive_selection(action: str, *, timeout: float = 60.0, linger: float = 2.0) -> list[str]:
    """Serve Explorer's DropTarget call for ``action`` and return the dropped paths.

    Started by COM with ``-Embedding``. Returns [] if nothing arrives within
    ``timeout`` seconds or the drop is cancelled. After the drop, keeps
    answering for up to ``linger`` seconds so Explorer can let go cleanly.
    """
    com = _com()
    ctypes, ole32, user32 = com["ctypes"], com["ole32"], com["user32"]
    initialized = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED) in (0, 1)  # type: ignore[attr-defined]
    server = DropServer()
    cookie = ctypes.c_ulong()  # type: ignore[attr-defined]
    timer = 0
    try:
        result = ole32.CoRegisterClassObject(  # type: ignore[attr-defined]
            ctypes.byref(_guid(CLSIDS[action])), server.factory.pointer, CLSCTX_LOCAL_SERVER,  # type: ignore[attr-defined]
            REGCLS_SINGLEUSE, ctypes.byref(cookie))  # type: ignore[attr-defined]
        if result != S_OK:
            raise OSError(f"Couldn't offer the Explorer menu server (0x{result & 0xFFFFFFFF:08X})")
        timer = user32.SetTimer(None, 0, 100, None)  # type: ignore[attr-defined]  # wakes the loop to check the time
        message = com["MSG"]()  # type: ignore[operator]
        deadline = time.monotonic() + timeout
        done_at: float | None = None
        while True:
            if user32.GetMessageW(ctypes.byref(message), None, 0, 0) <= 0:  # type: ignore[attr-defined]
                break
            user32.TranslateMessage(ctypes.byref(message))  # type: ignore[attr-defined]
            user32.DispatchMessageW(ctypes.byref(message))  # type: ignore[attr-defined]
            now = time.monotonic()
            if server.finished:
                done_at = done_at or now
                if server.target.refs == 0 or now - done_at >= linger:
                    break
            elif now >= deadline:
                log.warning("Explorer menu: no selection arrived within %.0f s", timeout)
                break
    finally:
        if timer:
            user32.KillTimer(None, timer)  # type: ignore[attr-defined]
        if cookie.value:
            ole32.CoRevokeClassObject(cookie.value)  # type: ignore[attr-defined]
        if initialized:
            ole32.CoUninitialize()  # type: ignore[attr-defined]
    return list(server.paths or [])


def data_object_for(paths: list[Path]) -> int:
    """A shell IDataObject for files in one folder, like the one Explorer drops.

    Used by the build's self-check and the tests to drive ``DropServer`` the
    way Explorer does. COM must be initialized; release it with ``release``.
    """
    com = _com()
    ctypes, shell32, ole32 = com["ctypes"], com["shell32"], com["ole32"]
    folders = {path.parent for path in paths}
    if len(folders) != 1:
        raise ValueError("The files must share one folder")
    pidls: list[ctypes.c_void_p] = []  # type: ignore[name-defined]

    def parse(path: Path) -> object:
        pidl = ctypes.c_void_p()  # type: ignore[attr-defined]
        result = shell32.SHParseDisplayName(str(path), None, ctypes.byref(pidl), 0, None)  # type: ignore[attr-defined]
        if result != S_OK:
            raise OSError(f"Windows couldn't find {path} (0x{result & 0xFFFFFFFF:08X})")
        pidls.append(pidl)
        return pidl

    try:
        folder = parse(folders.pop())
        children = [shell32.ILFindLastID(parse(path)) for path in paths]  # type: ignore[attr-defined]
        array = (ctypes.c_void_p * len(children))(*children)  # type: ignore[attr-defined]
        data = ctypes.c_void_p()  # type: ignore[attr-defined]
        result = shell32.SHCreateDataObject(folder, len(children), array, None,  # type: ignore[attr-defined]
                                            ctypes.byref(_guid(IID_IDATAOBJECT)), ctypes.byref(data))  # type: ignore[attr-defined]
        if result != S_OK or not data.value:
            raise OSError(f"Windows couldn't describe the files (0x{result & 0xFFFFFFFF:08X})")
        return int(data.value)
    finally:
        for pidl in pidls:
            ole32.CoTaskMemFree(pidl)  # type: ignore[attr-defined]


def release(pointer: int) -> None:
    _method(pointer, 2, "ref")(pointer)


def drop_on(server: DropServer, data_object: int) -> int:
    """Do in-process what Explorer does across processes: create, enter, drop, release."""
    ctypes = _com()["ctypes"]
    target = ctypes.c_void_p()  # type: ignore[attr-defined]
    result = _method(server.factory.pointer, 3, "create")(  # type: ignore[operator]
        server.factory.pointer, None, ctypes.byref(_guid(IID_IDROPTARGET)), ctypes.byref(target))  # type: ignore[attr-defined]
    if result != S_OK:
        return result
    effect = ctypes.c_ulong(DROPEFFECT_COPY | 2)  # type: ignore[attr-defined]  # copy or move allowed
    try:
        result = _method(target.value, 3, "enter")(target.value, data_object, 1, 0, ctypes.byref(effect))  # type: ignore[attr-defined]
        if result == S_OK and effect.value:
            result = _method(target.value, 6, "enter")(target.value, data_object, 1, 0, ctypes.byref(effect))  # type: ignore[attr-defined]
        return result
    finally:
        release(target.value)


def self_check() -> bool:
    """Prove the COM objects work in this build: drop a real file on an in-process server."""
    import tempfile

    com = _com()
    ole32 = com["ole32"]
    initialized = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED) in (0, 1)  # type: ignore[attr-defined]
    try:
        with tempfile.TemporaryDirectory(prefix="sfo-check-") as folder:
            sample = Path(folder) / "self check.txt"
            sample.write_text("check", encoding="utf-8")
            data = data_object_for([sample])
            try:
                server = DropServer()
                ok = drop_on(server, data) == S_OK and [Path(p).name for p in server.paths or []] == [sample.name]
            finally:
                release(data)
            return ok and server.target.refs == 0
    finally:
        if initialized:
            ole32.CoUninitialize()  # type: ignore[attr-defined]
