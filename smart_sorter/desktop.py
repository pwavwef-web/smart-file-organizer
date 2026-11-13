"""Standalone desktop entry point with writable, upgrade-safe user settings."""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

from . import __version__, applog
from .config import _expanded_path, load_settings
from .winshell import SingleInstance, write_handoff

log = logging.getLogger(__name__)

# What a settings file that parses but doesn't make sense raises from load_settings.
CONFIG_ERRORS = (ValueError, KeyError, TypeError, AttributeError)


def user_data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Smart File Organizer"


def prepare_user_config(source: Path | None = None, *, data_dir: Path | None = None) -> Path:
    """Import once, resolving relative paths against their original config folder.

    Keep using the original history file when importing so CLI and desktop undo
    see the same batches. Upgrades never overwrite an existing user config.
    """
    directory = data_dir if data_dir is not None else user_data_dir()
    target = directory / "config.json"
    if target.exists():
        load_settings(target)
        return target
    source = source or Path(__file__).parent / "assets" / "default_config.json"
    settings = load_settings(source)
    raw = json.loads(source.read_text(encoding="utf-8-sig"))
    raw["inbox_folders"] = [str(path) for path in settings.inbox_folders]
    raw["library_root"] = str(settings.library_root)
    raw["locations"] = {name: str(_expanded_path(str(value), source.parent))
                        for name, value in raw.get("locations", {}).items()}
    bundled = source.resolve() == (Path(__file__).parent / "assets" / "default_config.json").resolve()
    raw["log_file"] = str(directory / "history.jsonl" if bundled else settings.log_file)
    directory.mkdir(parents=True, exist_ok=True)
    # Exclusive creation avoids replacing settings if two launches race.
    try:
        with target.open("x", encoding="utf-8") as handle:
            json.dump(raw, handle, indent=2)
    except FileExistsError:
        pass
    return target


def _history_named_in(path: Path, base: Path) -> Path | None:
    """The history file a (possibly broken) settings file points at, if it still says."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        value = raw.get("log_file") if isinstance(raw, dict) else None
        return _expanded_path(value, base) if isinstance(value, str) and value.strip() else None
    except (OSError, ValueError, TypeError):
        return None


def repair_user_config(target: Path) -> str | None:
    """Make a settings file that no longer loads usable again.

    The unreadable file is kept beside it as ``config.broken-<time>.json``.
    The last good copy (``config.json.bak``) comes back if it loads; otherwise
    fresh defaults do, still pointing at the old history file when either file
    names it, so undo and Find keep working. Returns a sentence for the user,
    or None when the file was fine. An unreadable *disk* (OSError) is not
    repaired: that is reported as a start-up failure instead.
    """
    try:
        load_settings(target)
        return None
    except FileNotFoundError:
        prepare_user_config(data_dir=target.parent)
        return None
    except CONFIG_ERRORS as exc:
        problem = str(exc) or type(exc).__name__
    kept = target.with_name(f"config.broken-{time.strftime('%Y%m%d-%H%M%S')}.json")
    backup = target.with_name(target.name + ".bak")
    os.replace(target, kept)
    log.warning("Settings file could not be loaded (%s); kept it as %s", problem, kept)
    try:
        load_settings(backup)
        shutil.copy2(backup, target)
        log.warning("Restored settings from %s", backup)
        return (f"Your settings file couldn't be read ({problem}), so the last good copy was put back.\n\n"
                f"The unreadable file was kept as {kept.name} in {target.parent}.")
    except (OSError, *CONFIG_ERRORS):
        pass
    history = _history_named_in(kept, target.parent) or _history_named_in(backup, target.parent)
    prepare_user_config(data_dir=target.parent)
    if history is not None:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        raw["log_file"] = str(history)
        target.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        try:
            load_settings(target)
        except CONFIG_ERRORS:
            target.unlink()
            prepare_user_config(data_dir=target.parent)
            history = None
    log.warning("Started from default settings%s", f" (history kept at {history})" if history else "")
    return (f"Your settings file couldn't be read ({problem}), so Smart File Organizer started with its "
            f"default settings{' and kept your history' if history else ''}.\n\n"
            f"The unreadable file was kept as {kept.name} in {target.parent}.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="SmartFileOrganizer", add_help=False)
    parser.add_argument("--folder", help="Preview this folder straight away (used by the Explorer menu)")
    parser.add_argument("--background", action="store_true", help="Start minimized (used at sign-in)")
    parser.add_argument("--self-check", action="store_true", help=argparse.SUPPRESS)  # used by the build
    parser.add_argument("folder_arg", nargs="?", help=argparse.SUPPRESS)
    args, _ = parser.parse_known_args(argv)
    args.folder = args.folder or args.folder_arg
    return args


SELF_CHECK_MODULES = ("smart_sorter.ui", "smart_sorter.tray", "smart_sorter.storage", "smart_sorter.ui_storage",
                      "smart_sorter.ui_find", "smart_sorter.notifier", "smart_sorter.deepclean", "smart_sorter.cloud",
                      "smart_sorter.similar", "smart_sorter.space_watch", "smart_sorter.storecache",
                      "smart_sorter.ui_cleanup", "smart_sorter.ui_cloud", "smart_sorter.schedule", "sqlite3", "http.server", "PIL.Image",
                      "PIL.ImageTk", "PIL.ImageDraw", "pypdf")


def self_check() -> int:
    """Load everything the packaged app needs, then exit without opening a window.

    The build runs the frozen exe with ``--self-check`` so a missing module,
    asset or Tcl/Tk runtime fails the build instead of the user's first launch.
    Exit codes: 0 fine, 2 an import or Tcl failed, 3 a bundled asset is missing.
    """
    import importlib

    try:
        for name in SELF_CHECK_MODULES:
            importlib.import_module(name)
        import tkinter

        root = tkinter.Tk()  # proves the bundled Tcl/Tk loads; never shown
        root.withdraw()
        root.destroy()
    except Exception:
        return 2
    assets = Path(__file__).parent / "assets"
    try:
        load_settings(assets / "default_config.json")
    except (OSError, *CONFIG_ERRORS):
        return 3
    return 0 if (assets / "organizer.ico").is_file() else 3


def _report_start_failure(directory: Path) -> None:
    details = traceback.format_exc()
    log.critical("The app could not start\n%s", details)
    log_file = directory / "desktop-error.log"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        log_file.write_text(details, encoding="utf-8")
    except OSError:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Smart File Organizer", f"The app could not start. Details were saved to:\n{log_file}")
        root.destroy()
    except Exception:  # No window system either: the log is all we can leave.
        pass


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.self_check:
        return self_check()
    directory = user_data_dir()
    instance = SingleInstance()
    if instance.already_running:
        # Hand the request to the open window instead of starting a second one.
        write_handoff(directory, {"folder": args.folder or "", "show": not args.background})
        return 0
    applog.setup(directory, version=__version__)
    try:
        notice = None
        try:
            config = prepare_user_config()
        except CONFIG_ERRORS:
            config = directory / "config.json"
            notice = repair_user_config(config)
        from .ui import run
        code = run(config, handoff_dir=directory, start_folder=args.folder, background=args.background,
                   notice=notice)
        log.info("Closed normally")
        return code
    except Exception:
        _report_start_failure(directory)
        return 1
    finally:
        instance.release()
        applog.shutdown()


if __name__ == "__main__":
    sys.exit(main())
