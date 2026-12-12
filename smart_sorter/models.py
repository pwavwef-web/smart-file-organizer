from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Classification:
    category: str
    destination: str
    confidence: float
    reason: str
    source: str
    # A short description for a generic file name ("API usage quotas"), or "".
    title: str = ""


@dataclass(frozen=True)
class PlannedMove:
    source: Path
    destination: Path
    classification: Classification
    note: str = ""
    # An older version sitting at ``destination`` that steps aside into
    # "Older versions" just before this file takes its name.
    displace: Path | None = None
