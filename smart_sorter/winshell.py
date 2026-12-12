"""Thin Windows integration: Explorer, sign-in startup, single instance."""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "SmartFileOrganizer"
MUTEX_NAME = "Local\\SmartFileOrganizer.SingleInstance"
_ERROR_ALREADY_EXISTS = 183
_HANDOFF_SEQUENCE = itertools.count()


def nearest_existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def open_path(path: Path) -> None:
    """Open a file or folder with its default app (folders open in Explorer)."""
    os.startfile(nearest_existing(path))  # type: ignore[attr-defined]


def reveal(path: Path) -> None:
    """Open Explorer with the file selected, or its nearest existing folder."""
    if path.exists() and path.is_file():
        subprocess.Popen(["explorer.exe", f"/select,{path}"])
    else:
        open_path(path.parent if not path.is_dir() else path)


def launch_command(*arguments: str) -> str:
    """Command line that starts this desktop app again, frozen or from source."""
    if getattr(sys, "frozen", False):
        parts = [sys.executable, *arguments]
    else:
        interpreter = Path(sys.executable)
        windowed = interpreter.with_name("pythonw.exe")
        launcher = Path(__file__).resolve().parent.parent / "desktop_launcher.pyw"
        parts = [str(windowed if windowed.exists() else interpreter), str(launcher), *arguments]
    return subprocess.list2cmdline([str(part) for part in parts])


def startup_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
        return True
    except OSError:
        return False


def set_startup(enabled: bool, command: str | None = None) -> None:
    """Add or remove the per-user 'open at sign-in' entry."""
    if os.name != "nt":
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command or launch_command("--background"))
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass


class SingleInstance:
    """Holds a named mutex; ``already_running`` is True for a second launch."""

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self.handle = None
        self.already_running = False
        if os.name != "nt":
            return
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        self.handle = kernel32.CreateMutexW(None, False, name)
        self.already_running = kernel32.GetLastError() == _ERROR_ALREADY_EXISTS

    def release(self) -> None:
        if self.handle:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(self.handle)  # type: ignore[attr-defined]
            self.handle = None


def write_handoff(directory: Path, payload: dict[str, object]) -> Path:
    """Leave a request (a folder to preview, files from Explorer) for the running window.

    Each request gets its own file, so two quick right-clicks queue up instead
    of the second one replacing the first.
    """
    directory.mkdir(parents=True, exist_ok=True)
    # Time first so the queue reads oldest first. The clock can stand still between two quick
    # requests (it ticks every ~15 ms on some Pythons), so a per-process sequence number keeps
    # their order and a random tail keeps every name unique, even across processes.
    name = f"handoff-{time.time_ns():020d}-{next(_HANDOFF_SEQUENCE):06d}-{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    target = directory / name
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temp, target)
    return target


def _handoff_files(directory: Path) -> list[Path]:
    try:
        found = [path for path in directory.glob("handoff*.json") if path.is_file()]
    except OSError:
        return []
    # "handoff.json" (from an older copy of the app) first, then the queue, oldest first.
    return sorted(found, key=lambda path: (path.name != "handoff.json", path.name))


def take_handoff(directory: Path) -> dict[str, object] | None:
    """The oldest waiting request, removed from the queue (unreadable ones are dropped)."""
    for target in _handoff_files(directory):
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        try:
            target.unlink()
        except OSError:
            pass
        if isinstance(payload, dict):
            return payload
    return None


# ---------------------------------------------------------------- Recycle Bin
# Everything here goes through the shell's own delete-to-bin path
# (SHFileOperationW with FOF_ALLOWUNDO), so files land in the Recycle Bin and
# can be restored from there. FOF_WANTNUKEWARNING makes Windows ask before it
# would ever delete something outright (file too big for the bin, no bin).

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000
RECYCLE_FLAGS = FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI | FOF_WANTNUKEWARNING
MAX_RECYCLE_PATH = 260  # SHFileOperationW does not take \\?\ paths
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
BITBUCKET_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket"
POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"

# Legacy DE_* codes SHFileOperationW returns (they are not GetLastError values).
_SHELL_ERRORS = {
    2: "the file was not found",
    3: "the folder was not found",
    5: "access was denied",
    32: "the file is open in another program",
    0x71: "the source and destination are the same file",
    0x75: "the operation was cancelled",
    0x78: "access was denied",
    0x79: "the path is too deep",
    0x7C: "the path is not valid",
    0x81: "the name is too long",
    0x85: "the file is too large for the Recycle Bin",
    0x402: "an unknown error occurred",
    0x10000: "an error occurred at the destination",
}


class RecycleError(OSError):
    """A file could not be sent to the Recycle Bin (it is left where it was)."""


def _shell_structs():
    """ctypes layouts for SHFILEOPSTRUCTW / SHQUERYRBINFO (packed to 1 on 32-bit only)."""
    import ctypes
    from ctypes import wintypes

    packed = ctypes.sizeof(ctypes.c_void_p) == 4

    class SHFILEOPSTRUCTW(ctypes.Structure):
        if packed:
            _pack_ = 1
            _layout_ = "ms"
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", ctypes.c_void_p),  # double-NUL-terminated list; pass a buffer address
            ("pTo", ctypes.c_void_p),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    class SHQUERYRBINFO(ctypes.Structure):
        if packed:
            _pack_ = 1
            _layout_ = "ms"
        _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]

    return SHFILEOPSTRUCTW, SHQUERYRBINFO


_SHELL: dict[str, object] = {}


def _shell() -> dict[str, object]:
    """Load shell32 once with our own argtypes (a private WinDLL, not the shared one)."""
    if not _SHELL:
        import ctypes
        from ctypes import wintypes

        op_struct, bin_struct = _shell_structs()
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        operation = shell32.SHFileOperationW
        operation.argtypes = [ctypes.POINTER(op_struct)]
        operation.restype = ctypes.c_int
        query = shell32.SHQueryRecycleBinW
        query.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(bin_struct)]
        query.restype = ctypes.c_long
        _SHELL.update(op=operation, query=query, op_struct=op_struct, bin_struct=bin_struct)
    return _SHELL


def _is_cloud_file(info: os.stat_result) -> bool:
    tag = getattr(info, "st_reparse_tag", 0)
    return (tag & 0xFFFF0FFF) == 0x9000001A


def recycle_path_problem(path: str, *, folder: bool = False) -> str | None:
    """Why ``path`` can't safely go to the Recycle Bin, or None if it can.

    ``folder`` allows a whole (real, not linked) folder instead of a file.
    """
    if not os.path.isabs(path) or os.path.splitdrive(path)[0] == "":
        return "the path is not a full path"
    if path.startswith("\\\\?\\") or path.startswith("\\\\.\\"):
        return "the path uses a device prefix"
    if len(path) >= MAX_RECYCLE_PATH:
        return "the path is too long for the Recycle Bin"
    drive, rest = os.path.splitdrive(os.path.normpath(path))
    if rest in ("", "\\", "/"):
        return "it is a whole drive"
    try:
        info = os.lstat(path)
    except OSError:
        return "the file is gone" if not folder else "the folder is gone"
    if getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT and not _is_cloud_file(info):
        return "it is a link, not a file"
    if folder:
        if not os.path.isdir(path):
            return "it is not a folder"
        return None
    if not os.path.isfile(path):
        return "it is not a file"
    return None


def recycle(path: Path | str, *, hwnd: int = 0, allow_folder: bool = False) -> None:
    """Send one file (or, with ``allow_folder``, one folder) to the Recycle Bin,
    or raise RecycleError and leave it be.

    ``hwnd`` should be the app's top-level window, so any question Windows
    still asks (e.g. "permanently delete?") stays on top of the app.
    """
    if os.name != "nt":
        raise RecycleError("The Recycle Bin is only available on Windows")
    import ctypes

    full = str(path)
    folder = allow_folder and os.path.isdir(full)
    problem = recycle_path_problem(full, folder=folder)
    if problem:
        raise RecycleError(f"Not recycled: {problem}")
    shell = _shell()
    buffer = ctypes.create_unicode_buffer(full + "\0")  # the buffer adds the second NUL
    operation = shell["op_struct"]()  # type: ignore[operator]
    operation.hwnd = hwnd or None
    operation.wFunc = FO_DELETE
    operation.pFrom = ctypes.addressof(buffer)
    operation.pTo = None
    operation.fFlags = RECYCLE_FLAGS
    result = shell["op"](ctypes.byref(operation))  # type: ignore[operator]
    if result:
        raise RecycleError(f"Not recycled: {_SHELL_ERRORS.get(result, f'shell error 0x{result:X}')}")
    if operation.fAnyOperationsAborted:
        raise RecycleError("Not recycled: the delete was cancelled")
    if os.path.lexists(full):
        raise RecycleError("Not recycled: Windows left the file in place")


def recycle_bin_info(root: str) -> tuple[int, int] | None:
    """(bytes, items) the Recycle Bin holds for the drive at ``root``."""
    if os.name != "nt":
        return None
    import ctypes

    try:
        shell = _shell()
        info = shell["bin_struct"]()  # type: ignore[operator]
        info.cbSize = ctypes.sizeof(info)
        if shell["query"](root, ctypes.byref(info)) != 0:  # type: ignore[operator]
            return None
        return int(info.i64Size), int(info.i64NumItems)
    except (OSError, AttributeError):
        return None


def volume_guid(root: str) -> str | None:
    """The "{GUID}" of the volume mounted at ``root`` (e.g. "C:\\")."""
    if os.name != "nt":
        return None
    import ctypes

    buffer = ctypes.create_unicode_buffer(64)
    mount = root if root.endswith("\\") else root + "\\"
    try:
        ok = ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(mount, buffer, 64)  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return None
    if not ok:
        return None
    name = buffer.value  # \\?\Volume{GUID}\
    start, end = name.find("{"), name.find("}")
    return name[start:end + 1] if start >= 0 and end > start else None


def recycle_bin_policy(root: str) -> tuple[bool, int | None]:
    """(deletes skip the bin, max bin size in bytes or None) for one drive.

    Reads the per-volume BitBucket settings and the "don't move files to the
    Recycle Bin" policy. Missing keys mean Windows' defaults.
    """
    if os.name != "nt":
        return True, None
    import winreg

    def read(hive: int, key: str, value: str) -> int | None:
        try:
            with winreg.OpenKey(hive, key) as handle:
                data, _ = winreg.QueryValueEx(handle, value)
            return int(data)
        except (OSError, TypeError, ValueError):
            return None

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        if read(hive, POLICY_KEY, "NoRecycleFiles") == 1:
            return True, None
    nuke = False
    capacity: int | None = None
    guid = volume_guid(root)
    if guid:
        key = rf"{BITBUCKET_KEY}\Volume\{guid}"
        nuke = read(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete") == 1
        megabytes = read(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
        if megabytes:
            capacity = megabytes * 1024 * 1024
    return nuke, capacity


class com_apartment:
    """``with com_apartment():`` — COM set up for the shell on a worker thread."""

    def __enter__(self) -> "com_apartment":
        self.owned = False
        if os.name == "nt":
            import ctypes

            try:
                result = ctypes.windll.ole32.CoInitializeEx(None, 0x2 | 0x4)  # type: ignore[attr-defined]
                self.owned = result in (0, 1)  # S_OK / S_FALSE; RPC_E_CHANGED_MODE leaves it alone
            except (OSError, AttributeError):
                pass
        return self

    def __exit__(self, *exc: object) -> None:
        if self.owned:
            import ctypes

            ctypes.windll.ole32.CoUninitialize()  # type: ignore[attr-defined]


def open_recycle_bin() -> None:
    subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"])


SHERB_NOCONFIRMATION = 0x1
SHERB_NOPROGRESSUI = 0x2
SHERB_NOSOUND = 0x4
_E_UNEXPECTED = 0x8000FFFF  # what SHEmptyRecycleBinW returns for a bin that is already empty


def empty_recycle_bin(root: str | None = None, *, hwnd: int = 0) -> None:
    """Permanently delete what the Recycle Bin holds (for one drive, or all of them).

    The caller asks the person first: this can't be undone.
    """
    if os.name != "nt":
        raise RecycleError("The Recycle Bin is only available on Windows")
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    empty = shell32.SHEmptyRecycleBinW
    empty.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.DWORD]
    empty.restype = ctypes.c_long
    result = empty(hwnd or None, root, SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND)
    if result != 0 and (result & 0xFFFFFFFF) != _E_UNEXPECTED:
        raise RecycleError(f"Windows couldn't empty the Recycle Bin (0x{result & 0xFFFFFFFF:08X})")


def running_processes() -> set[str]:
    """Lower-case program names (``chrome.exe``) of everything running now."""
    if os.name != "nt":
        return set()
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot_fn = kernel32.CreateToolhelp32Snapshot
    snapshot_fn.argtypes = [wintypes.DWORD, wintypes.DWORD]
    snapshot_fn.restype = wintypes.HANDLE
    first, following = kernel32.Process32FirstW, kernel32.Process32NextW
    first.argtypes = following.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    first.restype = following.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = snapshot_fn(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return set()
    names: set[str] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = first(snapshot, ctypes.byref(entry))
        while ok:
            names.add(entry.szExeFile.casefold())
            ok = following(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


STORAGE_SENSE_KEY = r"Software\Microsoft\Windows\CurrentVersion\StorageSense\Parameters\StoragePolicy"


def storage_sense_enabled() -> bool | None:
    """Whether Windows Storage Sense is on (None when Windows doesn't say)."""
    if os.name != "nt":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STORAGE_SENSE_KEY) as key:
            value, _ = winreg.QueryValueEx(key, "01")
        return bool(int(value))
    except (OSError, TypeError, ValueError):
        return None


def open_storage_settings() -> None:
    """Windows' own Storage settings (Storage Sense, update clean-up, Windows.old)."""
    os.startfile("ms-settings:storagesense")  # type: ignore[attr-defined]


def open_url(url: str) -> None:
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError("Only web links can be opened")
    os.startfile(url)  # type: ignore[attr-defined]
