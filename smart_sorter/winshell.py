"""Thin Windows integration: Explorer, sign-in startup, single instance."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "SmartFileOrganizer"
MUTEX_NAME = "Local\\SmartFileOrganizer.SingleInstance"
HANDOFF_NAME = "handoff.json"
_ERROR_ALREADY_EXISTS = 183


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
    """Leave a request (e.g. a folder to preview) for the running window."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / HANDOFF_NAME
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temp, target)
    return target


def take_handoff(directory: Path) -> dict[str, object] | None:
    target = directory / HANDOFF_NAME
    if not target.exists():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    try:
        target.unlink()
    except OSError:
        pass
    return payload if isinstance(payload, dict) else None
