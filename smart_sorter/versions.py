"""One clean name per file: the newest version keeps it, older ones step aside.

Downloading ``Report.docx`` again used to file it as ``Report (1).docx``, then
``(2)``, ``(3)``… Now the newest copy keeps the plain name and the older ones
move into an ``Older versions`` folder beside it, stamped with the time they
last changed. Generic names (``download.jpg``, ``Screenshot 2026-11-04``,
``IMG_1234``) are different files that happen to share a name, so they keep
the old numbering.

This module also names files: :func:`described_name` adds a short description
to a generic name, and :func:`copy_stacks` finds old ``(1)``/``(2)`` pile-ups.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

OLDER_VERSIONS = "Older versions"
STAMP_FORMAT = "%Y-%m-%d %H.%M"

_COPY_SUFFIX = re.compile(r"^(?P<base>.+?) \((?P<number>\d{1,4})\)$")
_WORD = re.compile(r"[a-z]+")
_HASHLIKE = re.compile(r"[0-9a-f][0-9a-f_\-]{7,}")
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
# Words that say nothing about what a file holds: camera and app prefixes,
# default document names, "download", "scan"…
GENERIC_WORDS = frozenset({
    "a", "at", "the", "of", "and", "new", "copy", "final", "draft", "edit", "edited", "version", "v",
    "download", "downloads", "downloaded", "file", "files", "untitled", "unnamed", "noname", "unknown",
    "document", "doc", "docs", "text", "microsoft", "word", "excel", "powerpoint", "sheet", "worksheet",
    "book", "presentation", "slide", "slides", "spreadsheet", "image", "images", "img", "picture", "pic",
    "photo", "photos", "screenshot", "screenshots", "screen", "shot", "capture", "snip", "snipping", "tool",
    "recording", "record", "rec", "video", "vid", "audio", "aud", "voice", "note", "memo", "ptt", "clip",
    "movie", "frame", "scan", "scanned", "attachment", "export", "output", "temp", "tmp", "blob", "media",
    "dsc", "dscn", "dcim", "pxl", "mvimg", "pano", "burst", "wa", "whatsapp", "telegram", "signal",
    "snapchat", "instagram", "messenger", "gif", "sticker", "camera", "cam", "webcam", "mmexport", "wp",
})
_MAX_TITLE = 60


def split_copy_number(stem: str) -> tuple[str, int | None]:
    """``("Report", 3)`` for ``Report (3)``; ``("Report", None)`` for ``Report``."""
    match = _COPY_SUFFIX.match(stem)
    if match is None:
        return stem, None
    return match.group("base"), int(match.group("number"))


def is_generic_name(stem: str) -> bool:
    """True for names that don't describe the file: ``IMG_2041``, ``download (3)``,
    ``Screenshot 2026-11-04 191104``, ``5714290386``, ``Document1``."""
    base, _ = split_copy_number(stem.strip())
    folded = base.casefold().strip()
    if not folded or (_HASHLIKE.fullmatch(folded) and any(character.isdigit() for character in folded)):
        return True
    words = _WORD.findall(folded)
    return all(word in GENERIC_WORDS or len(word) == 1 for word in words)


def is_versionable(path: Path) -> bool:
    """Can a same-named file be a newer version of this one?

    Yes for documents, PDFs, spreadsheets, slides, code and data. Photos,
    music and videos with the same name are usually different pictures or
    recordings, so they keep numbered names, and so do generic names.
    """
    from .classifier import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

    if path.suffix.casefold() in IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | VIDEO_EXTENSIONS:
        return False
    return not is_generic_name(path.stem)


def clean_title(value: object) -> str:
    """A model-suggested description made safe for a file name ("" if unusable)."""
    text = _ILLEGAL.sub(" ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" .-_")
    if len(text) > _MAX_TITLE:
        text = text[:_MAX_TITLE].rsplit(" ", 1)[0].rstrip(" .-_") or text[:_MAX_TITLE]
    if not text or is_generic_name(text):
        return ""
    return text


def described_name(name: str, title: str) -> str:
    """``Screenshot 2026-11-04 191104 - API usage quotas.png`` from a generic name.

    A bare generic word (``download.jpg``, ``Untitled.docx``) is replaced by the
    description; a name carrying a date or counter keeps it as a prefix so the
    file still sorts by time and can be recognised.
    """
    title = clean_title(title)
    path = Path(name)
    if not title or not is_generic_name(path.stem):
        return name
    base, _ = split_copy_number(path.stem)
    if any(character.isdigit() for character in base):
        return f"{base.strip()} - {title}{path.suffix}"
    return f"{title}{path.suffix}"


def modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def stamped_name(path: Path, when: float | None = None) -> str:
    """``Report (2026-09-30 13.08).docx``: the name an older version is kept under."""
    stamp = modified(path) if when is None else when
    try:
        moment = datetime.fromtimestamp(stamp)
    except (OSError, OverflowError, ValueError):
        # Windows can't convert dates before 1970 (or absurd ones) to local time.
        moment = datetime(1970, 1, 1) + timedelta(seconds=max(-62_000_000_000, min(stamp, 250_000_000_000)))
    base, _ = split_copy_number(path.stem)
    return f"{base} ({moment.strftime(STAMP_FORMAT)}){path.suffix}"


def older_versions_dir(plain: Path) -> Path:
    """Where older versions of ``plain`` live: an Older versions folder beside it."""
    return plain.parent / OLDER_VERSIONS


def in_older_versions(path: Path) -> bool:
    return path.parent.name.casefold() == OLDER_VERSIONS.casefold()


@dataclass(frozen=True)
class CopyStack:
    """Numbered copies of one file in one folder: ``Report.docx``, ``Report (1).docx``…

    ``newest`` keeps (or takes) the plain name; ``older`` move into
    ``Older versions`` with a time stamp.
    """
    folder: Path
    plain_name: str
    members: tuple[Path, ...]  # newest first

    @property
    def newest(self) -> Path:
        return self.members[0]

    @property
    def older(self) -> tuple[Path, ...]:
        return self.members[1:]

    @property
    def plain(self) -> Path:
        return self.folder / self.plain_name

    def moves(self) -> list[tuple[Path, Path, str]]:
        """(source, destination, role) in the order they must happen.

        The plain-named file steps aside first (if it isn't the newest) so the
        newest copy can take its name.
        """
        aside = older_versions_dir(self.plain)
        steps: list[tuple[Path, Path, str]] = []
        taken: set[str] = set()

        def stamped(member: Path) -> Path:
            name = Path(stamped_name(self.plain, modified(member)))
            target = aside / name.name
            counter = 1
            while os.path.normcase(str(target)) in taken or target.exists():
                target = aside / f"{name.stem} ({counter}){name.suffix}"
                counter += 1
            taken.add(os.path.normcase(str(target)))
            return target

        plain_key = os.path.normcase(str(self.plain))
        plain_member = next((member for member in self.members if os.path.normcase(str(member)) == plain_key), None)
        if plain_member is not None and plain_member != self.newest:
            steps.append((plain_member, stamped(plain_member), "older version"))
        for member in self.older:
            if member == plain_member:
                continue
            steps.append((member, stamped(member), "older version"))
        if os.path.normcase(str(self.newest)) != plain_key:
            steps.append((self.newest, self.plain, "newest version"))
        return steps


def copy_stacks(folder: Path) -> list[CopyStack]:
    """Pile-ups of numbered copies directly inside ``folder``.

    A stack needs at least two files, at least one of them carrying a
    ``(number)``, and a file that can have versions (see :func:`is_versionable`):
    ``download (3).jpg`` and ``download (4).jpg`` are different pictures.
    """
    try:
        entries = [Path(entry.path) for entry in os.scandir(folder)
                   if entry.is_file(follow_symlinks=False) and not entry.name.startswith((".", "~$"))]
    except OSError:
        return []
    groups: dict[tuple[str, str], list[tuple[Path, bool]]] = {}
    for path in entries:
        base, number = split_copy_number(path.stem)
        if not is_versionable(path.with_name(f"{base}{path.suffix}")):
            continue
        groups.setdefault((base.casefold(), path.suffix.casefold()), []).append((path, number is not None))
    stacks: list[CopyStack] = []
    for (_, _), members in groups.items():
        if len(members) < 2 or not any(numbered for _, numbered in members):
            continue
        plain = next((path for path, numbered in members if not numbered), None)
        if plain is not None:
            plain_name = plain.name
        else:
            first = members[0][0]
            plain_name = f"{split_copy_number(first.stem)[0]}{first.suffix}"
        ordered = tuple(sorted((path for path, _ in members), key=lambda path: (-modified(path), path.name.casefold())))
        stacks.append(CopyStack(folder, plain_name, ordered))
    return sorted(stacks, key=lambda stack: stack.plain_name.casefold())


def walk_folders(bases: Iterable[Path], *, depth: int = 3) -> Iterable[Path]:
    """Each base and its subfolders down to ``depth`` levels; hidden folders and
    Older versions folders are skipped."""
    seen: set[str] = set()
    for base in bases:
        level = [base]
        for _ in range(depth + 1):
            following: list[Path] = []
            for directory in level:
                key = os.path.normcase(str(directory))
                if key in seen:
                    continue
                seen.add(key)
                yield directory
                try:
                    following.extend(Path(entry.path) for entry in os.scandir(directory)
                                     if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")
                                     and entry.name.casefold() != OLDER_VERSIONS.casefold())
                except OSError:
                    continue
            level = following
