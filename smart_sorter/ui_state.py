"""Per-user window preferences, stored next to the settings file."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


MAX_RECENT = 8


@dataclass
class UIState:
    geometry: str = ""
    zoomed: bool = False
    theme: str = "light"
    page: str = "plan"
    recent_folders: list[str] = field(default_factory=list)
    welcomed: bool = False
    auto_tidy: bool = False
    show_details: bool = True
    age_unit: str = "seconds"
    sort_column: str = ""
    sort_descending: bool = False
    animations: bool = True
    storage_drives: list[str] = field(default_factory=list)  # drive letters to scan; empty = all fixed drives
    storage_tab: str = "overview"
    storage_months: str = "6"
    close_to_tray: bool = True   # closing the window keeps the app (and auto-tidy) in the notification area
    tray_hint_shown: bool = False

    def remember_folder(self, folder: str) -> None:
        cleaned = folder.strip()
        if not cleaned:
            return
        items = [item for item in self.recent_folders if item.casefold() != cleaned.casefold()]
        self.recent_folders = [cleaned, *items][:MAX_RECENT]


def state_path(config_path: Path) -> Path:
    return config_path.with_name("ui-state.json")


def load_state(path: Path) -> UIState:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return UIState()
    if not isinstance(raw, dict):
        return UIState()
    known = {item.name: item for item in fields(UIState)}
    state = UIState()
    for name, value in raw.items():
        if name not in known:
            continue
        default = getattr(state, name)
        # Ignore values of the wrong type rather than crash on a hand-edited file.
        if isinstance(default, bool) and isinstance(value, bool):
            setattr(state, name, value)
        elif isinstance(default, str) and isinstance(value, str):
            setattr(state, name, value)
        elif isinstance(default, list) and isinstance(value, list):
            setattr(state, name, [str(item) for item in value][:MAX_RECENT])
    return state


def save_state(path: Path, state: UIState) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass  # Preferences are a convenience; never fail the app over them.
