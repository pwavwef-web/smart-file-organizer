"""Spot folder names that mean the same thing ("Action Plan" / "Action Plans").

Gemini names content subfolders freely, so one topic can come back as
"Academic", "Academics" or "Course Work" / "Coursework". Matching a new name
against the folders already on disk keeps one home per topic.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

MATCH_THRESHOLD = 0.9

_WORD_RE = re.compile(r"[a-z0-9]+")
# Words that add nothing to a folder's meaning: "Academic Documents" is "Academic".
_FILLER = frozenset({
    "a", "an", "and", "the", "of", "for", "my", "misc", "stuff",
    "file", "files", "doc", "docs", "document", "documents", "item", "items",
})
# Endings that look plural but are not: status, analysis, campus, glass.
_NOT_PLURAL = ("ss", "us", "is")
# "es" is only a plural ending after these: boxes, classes, matches, wishes, heroes.
_ES_STEMS = ("s", "x", "z", "ch", "sh", "o")


def _forms(word: str) -> set[str]:
    """The word plus the singular spellings it may share with a twin."""
    forms = {word}
    if len(word) > 3 and word.endswith("s") and not word.endswith(_NOT_PLURAL):
        forms.add(word[:-1])
        if word.endswith("ies"):
            forms.add(word[:-3] + "y")
        elif word.endswith("es") and word[:-2].endswith(_ES_STEMS):
            forms.add(word[:-2])
    return forms


def _words(name: str) -> list[str]:
    words = _WORD_RE.findall(name.casefold().replace("&", " and "))
    meaningful = [word for word in words if word not in _FILLER]
    return meaningful or words


def _one_edit_apart(a: str, b: str) -> bool:
    """One typo apart: a swapped, missing, extra or switched-round letter."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    if len(a) < len(b):
        return a[i:] == b[i + 1:]
    return (a[i + 1:] == b[i + 1:]
            or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:]))


def similarity(a: str, b: str) -> float:
    """1.0 for the same name, 0.9 or more for near-twins, 0.0 otherwise."""
    if a.strip().casefold() == b.strip().casefold():
        return 1.0
    words_a, words_b = _words(a), _words(b)
    if not words_a or not words_b:
        return 0.0
    if words_a == words_b:
        return 0.98  # case, punctuation or filler only: "action-plans", "Academic Documents"
    if len(words_a) == len(words_b) and all(_forms(x) & _forms(y) for x, y in zip(words_a, words_b)):
        return 0.95  # singular / plural: "Action Plan", "Policies" / "Policy"
    joined_a, joined_b = "".join(words_a), "".join(words_b)
    if joined_a == joined_b:
        return 0.95  # spacing: "Course Work" / "Coursework"
    if _forms(joined_a) & _forms(joined_b):
        return 0.93  # spacing and plural: "Course Works" / "Coursework"
    if min(len(joined_a), len(joined_b)) >= 10 and _one_edit_apart(joined_a, joined_b):
        return 0.9  # a typo or spelling variant: "Organisation" / "Organization"
    return 0.0


def best_match(name: str, candidates: Iterable[str], *, threshold: float = MATCH_THRESHOLD) -> str | None:
    """The candidate most like ``name``; earlier candidates win ties."""
    best: str | None = None
    best_score = 0.0
    for candidate in candidates:
        score = similarity(name, candidate)
        if score >= threshold and score > best_score:
            best, best_score = candidate, score
    return best


def entry_count(folder: Path) -> int:
    """Files and folders anywhere below ``folder`` (0 if it cannot be read)."""
    total = 0
    for _, directories, files in os.walk(folder):
        total += len(directories) + len(files)
    return total


# Kept beside sorted files for superseded copies; never a topic of its own.
_RESERVED = frozenset({"older versions"})


def subfolder_names(parent: Path) -> list[str]:
    try:
        return sorted((entry.name for entry in os.scandir(parent)
                       if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")
                       and entry.name.casefold() not in _RESERVED),
                      key=str.casefold)
    except OSError:
        return []


def find_existing(parent: Path, name: str, *, planned: Iterable[str] = ()) -> str | None:
    """The existing (or already planned) folder in ``parent`` to use for ``name``.

    When several twins exist ("Academic" with 5 files, "Academics" with 1),
    the fullest one wins even over an exact name, so a topic drifts back into
    one folder instead of staying split. Ties go to the closer name.
    """
    on_disk = subfolder_names(parent)
    known = {item.casefold() for item in on_disk}
    candidates = on_disk + [item for item in planned if item.casefold() not in known]
    matches = [(candidate, score) for candidate in candidates
               if (score := similarity(name, candidate)) >= MATCH_THRESHOLD]
    if len(matches) < 2:
        return matches[0][0] if matches else None
    return max(matches, key=lambda match: (entry_count(parent / match[0]), match[1]))[0]


@dataclass(frozen=True)
class FolderGroup:
    """Look-alike sibling folders; ``keep`` is the suggested survivor."""
    parent: Path
    keep: str
    others: tuple[str, ...]
    counts: dict[str, int]

    @property
    def names(self) -> tuple[str, ...]:
        return (self.keep, *self.others)

    @property
    def merge(self) -> tuple[Path, list[Path]]:
        """(folder to keep, folders to fold into it) for Organizer.merge_folders."""
        return self.parent / self.keep, [self.parent / name for name in self.others]

    @property
    def files_to_move(self) -> int:
        return sum(self.counts.get(name, 0) for name in self.others)

    def with_keep(self, name: str) -> "FolderGroup":
        if name not in self.names:
            raise ValueError(f"{name} is not part of this group")
        return FolderGroup(self.parent, name, tuple(item for item in self.names if item != name), self.counts)


def look_alike_groups(parent: Path) -> list[FolderGroup]:
    """Group the subfolders of ``parent`` whose names are near-twins."""
    names = subfolder_names(parent)
    owner = list(range(len(names)))

    def find(index: int) -> int:
        while owner[index] != index:
            owner[index] = owner[owner[index]]
            index = owner[index]
        return index

    for i, first in enumerate(names):
        for j in range(i + 1, len(names)):
            if similarity(first, names[j]) >= MATCH_THRESHOLD:
                owner[find(j)] = find(i)
    clusters: dict[int, list[str]] = {}
    for index, name in enumerate(names):
        clusters.setdefault(find(index), []).append(name)
    groups: list[FolderGroup] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        counts = {name: entry_count(parent / name) for name in members}
        # Keep the fullest folder; on a tie prefer the plural/longer name, then A-Z.
        keep = min(members, key=lambda name: (-counts[name], -len(name), name.casefold()))
        groups.append(FolderGroup(parent, keep, tuple(name for name in members if name != keep), counts))
    return sorted(groups, key=lambda group: group.keep.casefold())
