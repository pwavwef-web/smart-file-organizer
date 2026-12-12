from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .destinations import validate_template
from .known_folders import known_folder_map
from .schedule import TidySchedule


@dataclass(frozen=True)
class Rule:
    name: str
    destination: str
    keywords: tuple[str, ...]
    extensions: tuple[str, ...]
    priority: int


@dataclass(frozen=True)
class GeminiSettings:
    enabled: bool
    model: str
    send_images: bool
    send_pdf_files: bool
    send_document_text: bool
    suggest_subfolder: bool
    max_file_bytes: int
    # File into an existing look-alike folder ("Action Plans") instead of a new twin.
    reuse_similar_folders: bool = True
    # Give generic names a short description: "Screenshot 2026-11-04 191104 - API usage quotas.png".
    describe_generic_names: bool = True


@dataclass(frozen=True)
class ClaudeSettings:
    """Claude as the AI that looks inside files (``"claude"`` in the settings file).

    Picked with ``"ai_provider": "claude"``. The switches under ``"gemini"``
    (on/off, what may be sent, subfolders, descriptions) apply to whichever AI is picked.
    """

    model: str = "claude-opus-5-5"
    effort: str = "low"  # how hard Claude thinks per file: low is plenty for sorting


@dataclass(frozen=True)
class NotificationSettings:
    enabled: bool
    max_files: int


@dataclass(frozen=True)
class StorageSettings:
    """The Storage page and its background checks (``"storage"`` in the settings file)."""

    alerts: bool = True              # a Windows notification when a drive runs low on space
    low_space_percent: int = 10      # "low" below this share free (with sensible floors and caps)
    weekly_check: bool = True        # look for junk once a week and say when there's a lot
    auto_clean: bool = False         # clear temporary files and crash reports by itself once a week
    min_duplicate_kb: int = 1024     # the smallest file the duplicate finder compares
    similar_photos: bool = True      # also find photos that look the same (resized, re-saved, bursts)
    duplicate_folders: bool = True   # also find whole folders that are copies of each other
    exclude: tuple[Path, ...] = ()   # folders never offered for clearing or moving
    cloud_folder: str = "Smart File Organizer"  # the Google Drive folder files are moved into
    cloud_min_mb: int = 50           # files at least this big are suggested for Google Drive…
    cloud_untouched_days: int = 180  # …when they haven't changed for this long


@dataclass(frozen=True)
class Settings:
    inbox_folders: tuple[Path, ...]
    library_root: Path
    locations: dict[str, Path]
    default_location: str
    on_duplicate: str
    minimum_confidence: float
    review_location: str
    minimum_age_seconds: int
    scan_interval_seconds: int
    recursive: bool
    ignored_extensions: tuple[str, ...]
    ignore_patterns: tuple[str, ...]
    include_hidden: bool
    log_file: Path
    gemini: GeminiSettings
    notifications: NotificationSettings
    rules: tuple[Rule, ...]
    cleanup_empty_folders: bool = False
    # Same name, different content: "versions" keeps the newest under the plain
    # name and moves older ones into "Older versions"; "number" adds (1), (2)…
    on_name_clash: str = "versions"
    storage: StorageSettings = StorageSettings()
    schedule: TidySchedule = TidySchedule()
    # Which AI looks inside files when ``gemini.enabled`` is on: "gemini" or "claude".
    ai_provider: str = "gemini"
    claude: ClaudeSettings = ClaudeSettings()


_DUPLICATE_POLICIES = {"version", "skip", "separate"}
NAME_CLASH_POLICIES = ("versions", "number")
AI_PROVIDERS = ("gemini", "claude")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def ai_service(settings: Settings) -> tuple[str, str, str]:
    """The AI the settings pick: (display name, model, API key environment variable)."""
    if settings.ai_provider == "claude":
        return "Claude", settings.claude.model, "ANTHROPIC_API_KEY"
    return "Gemini", settings.gemini.model, "GEMINI_API_KEY"


def _claude_settings(raw: Any) -> ClaudeSettings:
    if raw is None:
        return ClaudeSettings()
    if not isinstance(raw, dict):
        raise ValueError("claude must be an object")
    effort = str(raw.get("effort", "low")).strip().casefold()
    if effort not in CLAUDE_EFFORTS:
        raise ValueError(f"claude.effort must be one of {list(CLAUDE_EFFORTS)}")
    return ClaudeSettings(model=str(raw.get("model", "")).strip() or "claude-opus-5-5", effort=effort)
DEFAULT_IGNORED_EXTENSIONS = (".crdownload", ".download", ".opdownload", ".part", ".partial", ".tmp")


def _expanded_path(value: str, base: Path) -> Path:
    expanded = Path(os.path.expandvars(os.path.expanduser(value)))
    return (base / expanded).resolve() if not expanded.is_absolute() else expanded.resolve()


def _build_location_map(raw: dict[str, Any], base: Path, library_root: Path) -> dict[str, Path]:
    """Known Windows folders, overlaid with config `locations`, plus Library."""
    root_map: dict[str, Path] = dict(known_folder_map())
    root_map["Library"] = library_root
    for name, value in raw.get("locations", {}).items():
        root_map[str(name)] = _expanded_path(str(value), base)
    return root_map


def _storage_settings(raw: Any, base: Path) -> StorageSettings:
    if raw is None:
        return StorageSettings()
    if not isinstance(raw, dict):
        raise ValueError("storage must be an object")

    def whole(key: str, default: int, low: int, high: int) -> int:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"storage.{key} must be a whole number")
        try:
            number = int(value)
        except ValueError:
            raise ValueError(f"storage.{key} must be a whole number") from None
        return max(low, min(high, number))

    folder = str(raw.get("cloud_folder", "Smart File Organizer")).strip().strip("/\\")
    if not folder or any(character in folder for character in '<>:"|?*'):
        raise ValueError("storage.cloud_folder must be a plain folder name")
    exclude = raw.get("exclude", [])
    if not isinstance(exclude, list):
        raise ValueError("storage.exclude must be a list of folders")
    return StorageSettings(
        alerts=bool(raw.get("alerts", True)),
        low_space_percent=whole("low_space_percent", 10, 1, 50),
        weekly_check=bool(raw.get("weekly_check", True)),
        auto_clean=bool(raw.get("auto_clean", False)),
        min_duplicate_kb=whole("min_duplicate_kb", 1024, 1, 10 * 1024 * 1024),
        similar_photos=bool(raw.get("similar_photos", True)),
        duplicate_folders=bool(raw.get("duplicate_folders", True)),
        exclude=tuple(_expanded_path(str(item), base) for item in exclude if str(item).strip()),
        cloud_folder=folder,
        cloud_min_mb=whole("cloud_min_mb", 50, 1, 1024 * 1024),
        cloud_untouched_days=whole("cloud_untouched_days", 180, 0, 36500),
    )


def load_settings(path: Path) -> Settings:
    path = path.resolve()
    # utf-8-sig: Notepad and PowerShell 5 save UTF-8 with a byte-order mark.
    with path.open("r", encoding="utf-8-sig") as handle:
        raw: dict[str, Any] = json.load(handle)

    base = path.parent
    library_root = _expanded_path(raw["library_root"], base)
    locations = _build_location_map(raw, base, library_root)
    default_location = str(raw.get("default_location", "Library"))
    if default_location not in locations:
        raise ValueError(f"default_location '{default_location}' is not a known root")

    on_duplicate = str(raw.get("on_duplicate", "separate")).casefold()
    if on_duplicate not in _DUPLICATE_POLICIES:
        raise ValueError(f"on_duplicate must be one of {sorted(_DUPLICATE_POLICIES)}")
    on_name_clash = str(raw.get("on_name_clash", "versions")).casefold()
    if on_name_clash not in NAME_CLASH_POLICIES:
        raise ValueError(f"on_name_clash must be one of {list(NAME_CLASH_POLICIES)}")
    ai_provider = str(raw.get("ai_provider", "gemini")).strip().casefold()
    if ai_provider not in AI_PROVIDERS:
        raise ValueError(f"ai_provider must be one of {list(AI_PROVIDERS)}")
    minimum_confidence = max(0.0, min(1.0, float(raw.get("minimum_confidence", 0.0))))
    review_location = validate_template(
        str(raw.get("review_location", "{Library}\\Review\\{category}")),
        root_tokens=set(locations),
        default_root=default_location,
    )

    root_tokens = set(locations)
    rules = tuple(
        Rule(
            name=item["name"],
            destination=validate_template(
                str(item["destination"]), root_tokens=root_tokens, default_root=default_location
            ),
            keywords=tuple(str(word).casefold() for word in item.get("keywords", [])),
            extensions=tuple(
                extension.casefold() if extension.startswith(".") else f".{extension.casefold()}"
                for extension in item.get("extensions", [])
            ),
            priority=int(item.get("priority", 50)),
        )
        for item in raw.get("rules", [])
    )

    gemini_raw = raw.get("gemini", {})
    notifications_raw = raw.get("notifications", {})
    return Settings(
        inbox_folders=tuple(_expanded_path(item, base) for item in raw["inbox_folders"]),
        library_root=library_root,
        locations=locations,
        default_location=default_location,
        on_duplicate=on_duplicate,
        minimum_confidence=minimum_confidence,
        review_location=review_location,
        minimum_age_seconds=max(0, int(raw.get("minimum_age_seconds", 10))),
        scan_interval_seconds=max(2, int(raw.get("scan_interval_seconds", 15))),
        recursive=bool(raw.get("recursive", False)),
        ignored_extensions=tuple(
            extension.casefold() if extension.startswith(".") else f".{extension.casefold()}"
            for extension in raw.get("ignored_extensions", DEFAULT_IGNORED_EXTENSIONS)
        ),
        ignore_patterns=tuple(str(pattern).casefold() for pattern in raw.get("ignore_patterns", [])),
        include_hidden=bool(raw.get("include_hidden", False)),
        log_file=_expanded_path(raw.get("log_file", ".smart-sorter/history.jsonl"), base),
        gemini=GeminiSettings(
            enabled=bool(gemini_raw.get("enabled", True)),
            model=str(gemini_raw.get("model", "gemini-3.6-flash")),
            send_images=bool(gemini_raw.get("send_images", True)),
            send_pdf_files=bool(gemini_raw.get("send_pdf_files", True)),
            send_document_text=bool(gemini_raw.get("send_document_text", True)),
            suggest_subfolder=bool(gemini_raw.get("suggest_subfolder", False)),
            max_file_bytes=max(1, int(gemini_raw.get("max_file_bytes", 12_000_000))),
            reuse_similar_folders=bool(gemini_raw.get("reuse_similar_folders", True)),
            describe_generic_names=bool(gemini_raw.get("describe_generic_names", True)),
        ),
        notifications=NotificationSettings(
            enabled=bool(notifications_raw.get("enabled", True)),
            max_files=max(1, int(notifications_raw.get("max_files", 5))),
        ),
        rules=tuple(sorted(rules, key=lambda rule: rule.priority, reverse=True)),
        cleanup_empty_folders=bool(raw.get("cleanup_empty_folders", False)),
        on_name_clash=on_name_clash,
        storage=_storage_settings(raw.get("storage"), base),
        schedule=TidySchedule.from_raw(raw.get("schedule")),
        ai_provider=ai_provider,
        claude=_claude_settings(raw.get("claude")),
    )
