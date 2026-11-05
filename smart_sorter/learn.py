"""Teach the sorter once: a correction becomes a rule for every file like it.

When you change a file's category, *Always sort files like this here* saves
the distinctive part of its name ("google services", "luban workshop
restaurant") as a keyword of that category's rule, so the next download of
the same kind goes to the right place without asking again.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import config_store
from .config import Settings
from .versions import is_generic_name, split_copy_number

LEARNED_PRIORITY = 90
# Trailing bits that change from one download to the next.
_NOISE = re.compile(r"^(?:\d+|v\d+|ver\d+|rev\d+|final|draft|copy|new|old|edited|updated|latest|signed|"
                    r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)$")


def _normalise(value: str) -> str:
    """The same folding the classifier applies to names before matching."""
    return re.sub(r"[_\-.]+", " ", value).casefold()


def suggested_keyword(name: str) -> str:
    """The part of a file name worth remembering, or "" when the name is generic.

    ``google-services (3).json`` → ``google services``;
    ``LUBAN WORKSHOP RESTAURANT v2 final.docx`` → ``luban workshop restaurant``.
    """
    base, _ = split_copy_number(Path(name).stem)
    words = [word for word in re.split(r"\s+", _normalise(base)) if word]
    words = [re.sub(r"^[()\[\]{}]+|[()\[\]{}]+$", "", word) for word in words]
    words = [word for word in words if word]
    while words and _NOISE.match(words[-1]):
        words.pop()
    while words and _NOISE.match(words[0]) and words[0].isdigit():
        words.pop(0)
    keyword = " ".join(words)
    if len(keyword) < 3 or is_generic_name(keyword):
        return ""
    return keyword


def find_rule(raw: dict[str, Any], category: str) -> dict[str, Any] | None:
    for rule in raw.get("rules", []):
        if isinstance(rule, dict) and str(rule.get("name", "")).strip().casefold() == category.strip().casefold():
            return rule
    return None


def teach(config_path: Path, *, category: str, destination: str, keyword: str,
          extension: str | None = None) -> Settings:
    """Add ``keyword`` (optionally for one file type) to ``category``'s rule.

    The category's existing custom rule is extended; otherwise a rule named
    after the category is created with that category's usual destination.
    Validated and backed up like every other settings change.
    """
    keyword = _normalise(keyword).strip()
    keyword = re.sub(r"\s+", " ", keyword)
    if len(keyword) < 2:
        raise ValueError("Type a few letters of the name to look for")
    extension = (extension or "").strip().casefold()
    if extension and not extension.startswith("."):
        extension = f".{extension}"
    raw = config_store.read_raw(config_path)
    rules = [dict(rule) for rule in raw.get("rules", []) if isinstance(rule, dict)]
    raw["rules"] = rules
    rule = find_rule(raw, category)
    if rule is not None:
        keywords = [str(word) for word in rule.get("keywords", [])]
        if keyword not in [word.casefold() for word in keywords]:
            keywords.append(keyword)
        rule["keywords"] = keywords
        extensions = [str(item) for item in rule.get("extensions", [])]
        if extensions and extension and extension not in [item.casefold() for item in extensions]:
            extensions.append(extension)  # an unrestricted rule already covers every type
        rule["extensions"] = extensions
    else:
        rules.append(config_store.rule_to_raw(category, destination, [keyword],
                                              [extension] if extension else [], LEARNED_PRIORITY))
    return config_store.save_raw(config_path, raw)
