"""Standalone desktop entry point with writable, upgrade-safe user settings."""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

from .config import _expanded_path, load_settings
from .winshell import SingleInstance, write_handoff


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
    raw = json.loads(source.read_text(encoding="utf-8"))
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="SmartFileOrganizer", add_help=False)
    parser.add_argument("--folder", help="Preview this folder straight away (used by the Explorer menu)")
    parser.add_argument("--background", action="store_true", help="Start minimized (used at sign-in)")
    parser.add_argument("folder_arg", nargs="?", help=argparse.SUPPRESS)
    args, _ = parser.parse_known_args(argv)
    args.folder = args.folder or args.folder_arg
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    directory = user_data_dir()
    instance = SingleInstance()
    if instance.already_running:
        # Hand the request to the open window instead of starting a second one.
        write_handoff(directory, {"folder": args.folder or "", "show": not args.background})
        return 0
    try:
        config = prepare_user_config()
        from .ui import run
        return run(config, handoff_dir=directory, start_folder=args.folder, background=args.background)
    except Exception:
        directory = user_data_dir()
        directory.mkdir(parents=True, exist_ok=True)
        log = directory / "desktop-error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Smart File Organizer", f"The app could not start. Details were saved to:\n{log}")
        root.destroy()
        return 1
    finally:
        instance.release()


if __name__ == "__main__":
    sys.exit(main())
