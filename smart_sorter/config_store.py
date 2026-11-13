"""Edit config.json safely: validate first, keep a backup, never half-write."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .config import DEFAULT_IGNORED_EXTENSIONS, Settings, load_settings


def read_raw(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig") as handle:  # a hand-edited file may start with a BOM
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise ValueError("The settings file must contain a JSON object")
    return raw


def validate_raw(path: Path, raw: dict[str, Any]) -> Settings:
    """Load ``raw`` as if it were saved at ``path`` (relative paths included)."""
    descriptor, temp_name = tempfile.mkstemp(prefix=".config-check-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(raw, handle, indent=2)
        return load_settings(Path(temp_name))
    finally:
        try:
            os.unlink(temp_name)
        except OSError:
            pass


def save_raw(path: Path, raw: dict[str, Any]) -> Settings:
    """Validate, back up the current file to ``.bak``, then replace atomically."""
    path = path.resolve()
    settings = validate_raw(path, raw)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    descriptor, temp_name = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(raw, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return settings


def update(path: Path, changes: dict[str, Any]) -> Settings:
    """Merge top-level ``changes`` (nested dicts merged one level) and save."""
    raw = read_raw(path)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(raw.get(key), dict):
            raw[key] = {**raw[key], **value}
        else:
            raw[key] = value
    return save_raw(path, raw)


def add_ignore(path: Path, *, extension: str | None = None, pattern: str | None = None) -> Settings:
    """Teach the sorter to leave a kind of file alone from now on."""
    raw = read_raw(path)
    if extension:
        cleaned = extension.casefold() if extension.startswith(".") else f".{extension.casefold()}"
        # Start from the built-in defaults when the key is absent so adding
        # one extension never re-enables sorting of partial downloads.
        items = list(raw.get("ignored_extensions", DEFAULT_IGNORED_EXTENSIONS))
        if cleaned not in [str(item).casefold() for item in items]:
            items.append(cleaned)
        raw["ignored_extensions"] = items
    if pattern:
        items = list(raw.get("ignore_patterns", []))
        if pattern.casefold() not in [str(item).casefold() for item in items]:
            items.append(pattern)
        raw["ignore_patterns"] = items
    return save_raw(path, raw)


def rule_to_raw(name: str, destination: str, keywords: list[str], extensions: list[str], priority: int) -> dict[str, Any]:
    return {
        "name": name.strip(),
        "destination": destination.strip(),
        "keywords": [word.strip() for word in keywords if word.strip()],
        "extensions": [
            (ext if ext.startswith(".") else f".{ext}").casefold()
            for ext in (item.strip() for item in extensions)
            if ext
        ],
        "priority": int(priority),
    }


def save_rules(path: Path, rules: list[dict[str, Any]]) -> Settings:
    names = [str(rule.get("name", "")).strip().casefold() for rule in rules]
    if any(not name for name in names):
        raise ValueError("Every rule needs a name")
    if len(set(names)) != len(names):
        raise ValueError("Two rules share the same name")
    raw = read_raw(path)
    raw["rules"] = rules
    return save_raw(path, raw)
