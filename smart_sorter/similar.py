"""Photos that look the same, even when their bytes differ.

A resized copy, a re-saved JPEG, a screenshot saved twice as PNG and JPG, or a
burst of near-identical shots are not exact duplicates, so the duplicate
finder misses them. Each picture gets a 128-bit "difference hash" (how the
brightness changes left-to-right and top-to-bottom on a tiny grey version of
it); pictures whose hashes differ in only a few bits look alike.

Nothing here deletes anything: it only groups pictures and picks which one
to keep (the biggest, sharpest one). The Storage page lets the person decide.
"""
from __future__ import annotations

import os
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence, TypeVar

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"})
MIN_IMAGE_BYTES = 16 * 1024        # icons and tiny thumbnails are left out
MIN_SIDE = 96                      # pixels
MAX_PIXELS = 80_000_000            # bigger than this is a panorama or a scan; skip rather than stall
INDEX_THRESHOLD = 6                # bits of the horizontal hash that may differ…
PAIR_THRESHOLD = 12                # …and of both hashes together
KEEPER_THRESHOLD = 14              # a group member must stay this close to the photo being kept
FLAT_BITS = 6                      # hashes with almost no detail (blank pages, solid colours)
ASPECT_TOLERANCE = 0.05
FINGERPRINT_WORKERS = 4

T = TypeVar("T")


@dataclass(frozen=True)
class Fingerprint:
    width: int
    height: int
    horizontal: int   # 64 bits
    vertical: int     # 64 bits

    @property
    def pixels(self) -> int:
        return self.width * self.height

    @property
    def aspect(self) -> float:
        return self.width / self.height if self.height else 0.0

    @property
    def flat(self) -> bool:
        return self.horizontal.bit_count() <= FLAT_BITS and self.vertical.bit_count() <= FLAT_BITS

    def distance(self, other: "Fingerprint") -> int:
        return (self.horizontal ^ other.horizontal).bit_count() + (self.vertical ^ other.vertical).bit_count()

    def encode(self) -> str:
        return f"{self.width}x{self.height}:{self.horizontal:016x}:{self.vertical:016x}"

    @staticmethod
    def decode(text: str) -> "Fingerprint | None":
        try:
            size, horizontal, vertical = text.split(":")
            width, height = size.split("x")
            return Fingerprint(int(width), int(height), int(horizontal, 16), int(vertical, 16))
        except (ValueError, AttributeError):
            return None


def is_picture(path: str) -> bool:
    return os.path.splitext(path)[1].casefold() in IMAGE_EXTENSIONS


def _bits(values: Sequence[int], width: int, height: int, *, across: bool) -> int:
    result = 0
    if across:
        for row in range(height):
            base = row * width
            for column in range(width - 1):
                result = (result << 1) | (values[base + column] > values[base + column + 1])
    else:
        for row in range(height - 1):
            base = row * width
            for column in range(width):
                result = (result << 1) | (values[base + column] > values[base + width + column])
    return result


def _orientations() -> dict[int, int]:
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover
        return {}
    flip = Image.Transpose
    return {2: flip.FLIP_LEFT_RIGHT, 3: flip.ROTATE_180, 4: flip.FLIP_TOP_BOTTOM, 5: flip.TRANSPOSE,
            6: flip.ROTATE_270, 7: flip.TRANSVERSE, 8: flip.ROTATE_90}


_ORIENTATION = _orientations()


def fingerprint(path: str) -> Fingerprint | None:
    """The picture's difference hash, or None if it can't be read as a picture."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow ships with the app
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(path) as image:
                width, height = image.size
                if width < MIN_SIDE or height < MIN_SIDE or width * height > MAX_PIXELS:
                    return None
                orientation = 1
                try:
                    orientation = int(image.getexif().get(0x0112, 1) or 1)
                except Exception:
                    orientation = 1
                if image.format == "JPEG":
                    image.draft("L", (64, 64))  # decode at 1/8 scale: many times faster
                try:
                    image.seek(0)
                except EOFError:
                    pass
                grey = image.convert("L")
                factor = min(grey.width, grey.height) // 64
                if factor > 1:
                    grey = grey.reduce(factor)
                turn = _ORIENTATION.get(orientation)
                if turn is not None:
                    grey = grey.transpose(turn)
                if orientation in (5, 6, 7, 8):
                    width, height = height, width
                across = grey.resize((9, 8), Image.Resampling.LANCZOS)
                down = grey.resize((8, 9), Image.Resampling.LANCZOS)
                horizontal = _bits(across.tobytes(), 9, 8, across=True)
                vertical = _bits(down.tobytes(), 8, 9, across=False)
        return Fingerprint(width, height, horizontal, vertical)
    except Exception:  # damaged, truncated, unsupported: not a picture we can compare
        return None


def fingerprint_many(paths: Sequence[str], *, should_cancel: Callable[[], bool] = lambda: False,
                     on_done: Callable[[int, str], None] | None = None,
                     workers: int = FINGERPRINT_WORKERS) -> list[Fingerprint | None]:
    """Fingerprints in the same order as ``paths``; decoding runs on a few threads.

    Stops early (remaining entries stay None) when ``should_cancel`` turns true.
    """
    results: list[Fingerprint | None] = [None] * len(paths)
    if not paths:
        return results
    if workers <= 1:
        for index, path in enumerate(paths):
            if should_cancel():
                break
            results[index] = fingerprint(path)
            if on_done is not None:
                on_done(index, path)
        return results
    with ThreadPoolExecutor(workers, thread_name_prefix="storage-photos") as pool:
        window = workers * 4
        position = 0
        running: dict = {}
        while position < len(paths) or running:
            while position < len(paths) and len(running) < window and not should_cancel():
                running[pool.submit(fingerprint, paths[position])] = position
                position += 1
            if not running:
                break
            future = next(iter(running))
            index = running.pop(future)
            results[index] = future.result()
            if on_done is not None:
                on_done(index, paths[index])
            if should_cancel():
                for other in running:
                    other.cancel()
                break
    return results


def _blocks(value: int, count: int) -> list[tuple[int, int]]:
    """``value`` (64 bits) cut into ``count`` blocks: (block number, bits)."""
    sizes = [64 // count + (1 if index < 64 % count else 0) for index in range(count)]
    blocks: list[tuple[int, int]] = []
    shift = 64
    for index, size in enumerate(sizes):
        shift -= size
        blocks.append((index, (value >> shift) & ((1 << size) - 1)))
    return blocks


def similar_pairs(prints: Sequence[Fingerprint | None]) -> Iterable[tuple[int, int, int]]:
    """Index pairs (i, j, distance) of pictures that look alike.

    Two hashes within INDEX_THRESHOLD bits of each other must agree exactly on
    at least one of INDEX_THRESHOLD + 1 blocks (pigeonhole), so only pictures
    sharing a block are compared.
    """
    buckets: dict[tuple[int, int], list[int]] = {}
    count = INDEX_THRESHOLD + 1
    for index, item in enumerate(prints):
        if item is None or item.flat:
            continue
        for block in _blocks(item.horizontal, count):
            buckets.setdefault(block, []).append(index)
    seen: set[tuple[int, int]] = set()
    for members in buckets.values():
        if len(members) < 2:
            continue
        for position, first in enumerate(members):
            a = prints[first]
            assert a is not None
            for second in members[position + 1:]:
                pair = (first, second)
                if pair in seen:
                    continue
                seen.add(pair)
                b = prints[second]
                assert b is not None
                if (a.horizontal ^ b.horizontal).bit_count() > INDEX_THRESHOLD:
                    continue
                if abs(a.aspect - b.aspect) > ASPECT_TOLERANCE * max(a.aspect, b.aspect):
                    continue
                distance = a.distance(b)
                if distance <= PAIR_THRESHOLD:
                    yield first, second, distance


def group_similar(items: Sequence[T], prints: Sequence[Fingerprint | None], *,
                  rank: Callable[[T, Fingerprint], tuple]) -> list[list[tuple[T, Fingerprint]]]:
    """Groups of look-alike pictures, the one to keep first (lowest ``rank``).

    Pictures are linked when they look alike; each linked set keeps only the
    members that still look like the chosen keeper, so a long chain of small
    changes never groups two quite different pictures.
    """
    parent = list(range(len(items)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for first, second, _ in similar_pairs(prints):
        a, b = find(first), find(second)
        if a != b:
            parent[b] = a
    sets: dict[int, list[int]] = {}
    for index, item in enumerate(prints):
        if item is not None:
            sets.setdefault(find(index), []).append(index)
    groups: list[list[tuple[T, Fingerprint]]] = []
    for members in sets.values():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda index: rank(items[index], prints[index]))  # type: ignore[arg-type]
        keeper = prints[ordered[0]]
        assert keeper is not None
        kept = [(items[ordered[0]], keeper)]
        for index in ordered[1:]:
            item = prints[index]
            assert item is not None
            if keeper.distance(item) <= KEEPER_THRESHOLD:
                kept.append((items[index], item))
        if len(kept) >= 2:
            groups.append(kept)
    return groups


def thumbnail(path: str, box: tuple[int, int]):
    """A small upright PIL image for previews, or None."""
    try:
        from PIL import Image, ImageOps

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(path) as image:
                if image.format == "JPEG":
                    image.draft("RGB", (box[0] * 2, box[1] * 2))
                image = ImageOps.exif_transpose(image)
                image = image.convert("RGB")
                image.thumbnail(box, Image.Resampling.LANCZOS)
                return image.copy()
    except Exception:
        return None
