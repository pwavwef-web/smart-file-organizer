from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

from . import __version__, notifier
from .config import Settings, ai_service, load_settings
from .formatting import batch_status, format_local_time
from .insights import summarize
from .models import PlannedMove
from .organizer import Organizer
from .watcher import fresh_files


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config.json"


def _display(moves: list[PlannedMove], *, applied: bool = False) -> None:
    if not moves:
        print("No eligible files found.")
        return
    for item in moves:
        info = item.classification
        skipped = item.note == "duplicate skipped"
        if applied:
            verb = "SKIPPED" if skipped else "MOVED"
        else:
            verb = "WOULD SKIP" if skipped else "WOULD MOVE"
        tag = " [duplicate]" if item.note else ""
        print(f"[{verb}]{tag} {item.source}")
        print(f"         -> {item.destination}")
        detail = f"         {info.category} | {info.confidence:.0%} | {info.source} | {info.reason}"
        if item.note:
            detail += f" | {item.note}"
        print(detail)


def _moves_payload(moves: list[PlannedMove], *, applied: bool = False) -> list[dict[str, object]]:
    return [
        {
            "action": "skipped" if item.note == "duplicate skipped" else "moved" if applied else "move",
            "source": str(item.source),
            "destination": str(item.destination),
            "category": item.classification.category,
            "confidence": item.classification.confidence,
            "classifier": item.classification.source,
            "reason": item.classification.reason,
            "note": item.note,
        }
        for item in moves
    ]


def _summary(moves: list[PlannedMove], organizer: Organizer) -> None:
    counts = Counter(item.classification.category for item in moves if item.note != "duplicate skipped")
    if counts:
        print("\nSummary by category:")
        for category, count in counts.most_common():
            print(f"  {count:>4}  {category}")
    extras = []
    if organizer.last_skipped_in_place:
        extras.append(f"{organizer.last_skipped_in_place} already in place")
    if organizer.last_duplicates:
        extras.append(f"{organizer.last_duplicates} duplicate(s) detected")
    if extras:
        print("Skipped: " + ", ".join(extras))


def _notify_moves(moves: list[PlannedMove], settings: Settings) -> None:
    if not settings.notifications.enabled:
        return
    applied = [item for item in moves if item.note != "duplicate skipped"]
    if not applied:
        return
    home = Path.home()
    limit = settings.notifications.max_files
    if len(applied) == 1:
        item = applied[0]
        title = "Smart Sorter"
        message = f"Moved {item.source.name}\n-> {notifier.friendly_folder(item.destination.parent, home)}"
    else:
        lines = [
            f"{item.source.name} -> {notifier.friendly_folder(item.destination.parent, home)}"
            for item in applied[:limit]
        ]
        if len(applied) > limit:
            lines.append(f"...and {len(applied) - limit} more")
        title = f"Smart Sorter - {len(applied)} files sorted"
        message = "\n".join(lines)
    notifier.notify(title, message, open_folder=applied[0].destination.parent)


def _configured_folders(settings: Settings, selected: str | None) -> list[Path]:
    return [Path(selected).expanduser().resolve()] if selected else list(settings.inbox_folders)


def _extension_set(values: list[str] | None) -> set[str]:
    result: set[str] = set()
    for value in values or []:
        for item in value.split(","):
            cleaned = item.strip().casefold()
            if cleaned:
                result.add(cleaned if cleaned.startswith(".") else f".{cleaned}")
    return result


def _scan_files(
    organizer: Organizer,
    folders: list[Path],
    *,
    recursive: bool,
    minimum_age: int,
    only_ext: set[str],
    limit: int | None,
) -> list[Path]:
    files: list[Path] = []
    for folder in folders:
        files.extend(organizer.discover(folder, recursive=recursive, minimum_age=minimum_age))
    if only_ext:
        files = [path for path in files if path.suffix.casefold() in only_ext]
    return files[:limit] if limit is not None else files


def _filter_moves(moves: list[PlannedMove], categories: list[str] | None) -> list[PlannedMove]:
    wanted = {category.casefold() for category in categories or []}
    if not wanted:
        return moves
    return [move for move in moves if move.classification.category.casefold() in wanted]


def _print_stats(files: list[Path], moves: list[PlannedMove]) -> None:
    print("\nScan stats:")
    print(f"  Files considered: {len(files)}")
    print(f"  Planned actions:  {len(moves)}")
    for suffix, count in Counter(path.suffix.casefold() or "(none)" for path in files).most_common(8):
        print(f"  {suffix:>8}  {count}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Preview, sort, watch, and undo personal file organization.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Path to config.json")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="Scan once; preview unless --apply is supplied")
    scan.add_argument("--folder", help="Scan one folder instead of configured inboxes")
    scan.add_argument("--recursive", action="store_true", help="Include subfolders")
    scan.add_argument("--min-age", type=int, default=0, help="Only include files older than N seconds")
    scan.add_argument("--limit", type=int, help="Process at most N discovered files")
    scan.add_argument("--only-ext", action="append", help="Only include extensions, e.g. pdf,jpg")
    scan.add_argument("--category", action="append", help="Only show/apply a planned category")
    scan.add_argument("--json", action="store_true", help="Print planned/applied actions as JSON")
    scan.add_argument("--stats", action="store_true", help="Print scan counts by extension")
    scan.add_argument("--apply", action="store_true", help="Actually move the proposed files")
    scan.add_argument("--cleanup-empty", action="store_true",
                      help="After --apply, remove empty subfolders left behind in scanned folders")

    picked = subparsers.add_parser("files", help="Sort just the files you name (what Explorer's right-click "
                                                 "'Sort now' does); preview unless --apply is supplied")
    picked.add_argument("paths", nargs="+", help="Files to sort; a folder stands for the files directly inside it")
    picked.add_argument("--json", action="store_true", help="Print planned/applied actions as JSON")
    picked.add_argument("--apply", action="store_true", help="Actually move the files, as one undoable batch")

    watch = subparsers.add_parser("watch", help="Poll configured inboxes; preview unless --apply is supplied")
    watch.add_argument("--folder", help="Watch one folder instead of configured inboxes")
    watch.add_argument("--recursive", action="store_true", help="Include subfolders")
    watch.add_argument("--only-ext", action="append", help="Only include extensions, e.g. pdf,jpg")
    watch.add_argument("--category", action="append", help="Only show/apply a planned category")
    watch.add_argument("--json", action="store_true", help="Print new actions as JSON lines")
    watch.add_argument("--apply", action="store_true", help="Automatically move newly eligible files")

    undo = subparsers.add_parser("undo", help="Undo the latest non-undone move batch")
    undo.add_argument("--batch", help="Undo this batch id instead of the latest one")
    history = subparsers.add_parser("history", help="Show recent move batches")
    history.add_argument("--limit", type=int, default=10, help="Number of batches to show")
    history.add_argument("--json", action="store_true", help="Print history as JSON")
    stats = subparsers.add_parser("stats", help="Show all-time sorting statistics")
    stats.add_argument("--json", action="store_true", help="Print statistics as JSON")
    folders = subparsers.add_parser("folders", help="List look-alike folders (e.g. 'Action Plan' / 'Action Plans')")
    folders.add_argument("--merge", action="store_true", help="Merge each group into its fullest folder (undoable)")
    copies = subparsers.add_parser("copies", help="List numbered copy pile-ups (e.g. 'Report (1).docx', 'Report (2).docx')")
    copies.add_argument("--stack", action="store_true",
                        help="Keep the newest under the plain name and move the rest into 'Older versions' (undoable)")
    find = subparsers.add_parser("find", help="Find where a file you sorted is now, by any name it has had")
    find.add_argument("query", nargs="+", help="Words from the file name, folder or category")
    find.add_argument("--limit", type=int, default=20, help="Number of matches to show")
    store = subparsers.add_parser("storage", help="Free space, junk and suggestions (read-only; clearing happens in "
                                                  "the app's Storage page)")
    store.add_argument("--scan", action="store_true",
                       help="Also scan whole drives for duplicates, copied folders, similar photos and big files")
    store.add_argument("--drive", action="append", help="With --scan: only these drives, e.g. C: (default: all fixed)")
    store.add_argument("--json", action="store_true", help="Print the report as JSON")
    subparsers.add_parser("check", help="Check configuration, folders, roots, and Gemini availability")
    subparsers.add_parser("ui", help="Open the desktop interface")
    return parser


def _run_storage(settings: Settings, config_path: Path, args: argparse.Namespace) -> int:
    """A read-only look at free space, junk and what would help."""
    from . import deepclean, space_watch, storage, winshell
    from .formatting import format_size
    from .storecache import StorageCache, cache_path

    drives = [drive for drive in storage.list_drives() if not drive.locked]
    junk = deepclean.analyze(deepclean.junk_kinds(settings), precious=deepclean.precious_folders(settings))
    report = None
    if args.scan:
        wanted = {item.upper().rstrip("\\") for item in args.drive or []}
        chosen = [drive for drive in drives if not wanted or drive.key.upper() in wanted] or drives
        guard = storage.default_guard(settings, config_path=config_path)
        progress = {"last": 0.0}

        def show(update: storage.ScanProgress) -> None:
            if not args.json and time.monotonic() - progress["last"] > 2:
                progress["last"] = time.monotonic()
                print(f"  {update.fraction:5.0%}  {update.phase:7}  {update.current[-70:]}", file=sys.stderr)

        with StorageCache(cache_path(settings)) as cache:
            report = storage.scan(chosen, guard=guard, settings=settings, on_progress=show, cache=cache)
    state = space_watch.load_state(space_watch.state_path(Path(config_path).resolve()))
    candidates = space_watch.cloud_candidates(report.biggest, min_bytes=settings.storage.cloud_min_mb * 1024 ** 2,
                                              untouched_days=settings.storage.cloud_untouched_days) if report else []
    tips = space_watch.suggestions(drives=drives, state=state, report=report, junk=junk,
                                   low_percent=settings.storage.low_space_percent, cloud_candidates=candidates,
                                   storage_sense=winshell.storage_sense_enabled(),
                                   windows_old=space_watch.windows_old_size())
    if args.json:
        print(json.dumps({
            "drives": [{"drive": drive.key, "free": drive.free, "total": drive.total,
                        "level": space_watch.space_level(drive.free, drive.total,
                                                         low_percent=settings.storage.low_space_percent)}
                       for drive in drives],
            "junk": [{"key": finding.kind.key, "title": finding.kind.title, "bytes": finding.bytes,
                      "files": finding.files, "blocked": finding.blocked} for finding in junk.findings],
            "duplicates": report.reclaimable if report else None,
            "similar_photos": report.similar_reclaimable if report else None,
            "suggestions": [{"title": tip.title, "detail": tip.detail, "bytes": tip.bytes} for tip in tips],
        }, indent=2))
        return 0
    print("Drives:")
    for drive in drives:
        level = space_watch.space_level(drive.free, drive.total, low_percent=settings.storage.low_space_percent)
        forecast = state.forecast(drive.key)
        note = f"  ({forecast.describe()})" if forecast and forecast.describe() else ""
        print(f"  {drive.title}: {format_size(drive.free)} free of {format_size(drive.total)}"
              f"{'  [' + level.upper() + ']' if level != 'ok' else ''}{note}")
    print("\nJunk (what Clean up on the Storage page would clear):")
    for finding in junk.findings:
        if finding.bytes or finding.files or finding.blocked:
            extra = f"  - {finding.blocked}" if finding.blocked else ""
            print(f"  {finding.kind.title:28} {format_size(finding.bytes):>10}  {finding.files:>7,} item(s){extra}")
    if report is not None:
        print(f"\nScanned {format_size(report.scanned_bytes)} in {report.elapsed:.0f} s: "
              f"{format_size(report.reclaimable)} in duplicate copies, "
              f"{format_size(report.similar_reclaimable)} in similar photos.")
    print("\nSuggestions:")
    for tip in tips:
        size = f"  {format_size(tip.bytes)}" if tip.bytes else ""
        print(f"  * {tip.title}{size}\n    {tip.detail}")
    print("\nNothing was changed. Clear files from the app's Storage page.")
    return 0


def _run_files(settings: Settings, organizer: Organizer, args: argparse.Namespace) -> int:
    """Sort just the named files, the way Explorer's right-click menu does."""
    from .explorer import gather

    selection = gather(args.paths, settings)
    for path, reason in selection.left_out:
        print(f"LEFT OUT: {path} ({reason})", file=sys.stderr)
    moves = organizer.plan(selection.files)
    for path, reason in organizer.last_plan_errors:
        print(f"WARNING: left {path} alone, it couldn't be read: {reason}", file=sys.stderr)
    if args.apply and moves:
        batch_id, results = organizer.apply(moves)
        for failed, reason in organizer.last_failures:
            print(f"WARNING: could not move {failed.source}: {reason}", file=sys.stderr)
        if args.json:
            print(json.dumps({"batch_id": batch_id, "moves": _moves_payload(results, applied=True)}, indent=2))
        else:
            _display(results, applied=True)
            _summary(results, organizer)
            moved = sum(1 for item in results if item.note != "duplicate skipped")
            print(f"\nApplied batch {batch_id}: {moved} file(s) moved. Run 'undo' to restore it.")
        _notify_moves(results, settings)
    elif args.json:
        print(json.dumps({"moves": _moves_payload(moves, applied=False)}, indent=2))
    else:
        _display(moves)
        _summary(moves, organizer)
        if moves:
            print("\nPreview only: nothing was changed. Add --apply when the destinations look right.")
    if organizer.classifier.last_ai_error:
        print(f"WARNING: {ai_service(settings)[0]} was unavailable; local fallback used: "
              f"{organizer.classifier.last_ai_error}")
    return 0 if selection.files or not selection.left_out else 1


def _run_check(settings: Settings, config_path: Path) -> int:
    print(f"Config: {config_path.resolve()}")
    print(f"Duplicate policy: {settings.on_duplicate}   Default root: {settings.default_location}")
    print(f"Review below: {settings.minimum_confidence:.0%} -> {settings.review_location}")
    print("\nDestination roots (resolved):")
    for name, path in sorted(settings.locations.items()):
        marker = "ready" if path.exists() else "will be created"
        print(f"  {{{name}}} -> {path} ({marker})")
    print("\nInboxes:")
    for folder in settings.inbox_folders:
        print(f"  {folder} ({'ready' if folder.exists() else 'not found; skipped'})")
    ai_name, ai_model, ai_key = ai_service(settings)
    if settings.gemini.enabled:
        state = "ready" if os.environ.get(ai_key) else f"enabled, but {ai_key} is not set"
        print(f"\n{ai_name}: {state}  (model {ai_model})")
        print(f"{ai_name} content subfolders: {'on' if settings.gemini.suggest_subfolder else 'off'}"
              f"  (reuse look-alike folders: {'on' if settings.gemini.reuse_similar_folders else 'off'})")
    else:
        print(f"\n{ai_name}: disabled")
    notify = settings.notifications
    print(f"Notifications: {'on' if notify.enabled else 'off'} (up to {notify.max_files} files per toast)")
    print(f"Hidden files: {'included' if settings.include_hidden else 'skipped'}")
    if settings.ignore_patterns:
        print(f"Ignore patterns: {', '.join(settings.ignore_patterns)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "ui":
        from .ui import run

        return run(args.config)

    try:
        settings = load_settings(args.config)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    organizer = Organizer(settings)

    if args.command == "check":
        return _run_check(settings, args.config)

    if args.command == "files":
        return _run_files(settings, organizer, args)

    if args.command == "storage":
        return _run_storage(settings, args.config, args)

    if args.command == "folders":
        groups = organizer.look_alike_folders()
        if not groups:
            print("No look-alike folders found.")
            return 0
        for group in groups:
            others = ", ".join(f"{name} ({group.counts[name]})" for name in group.others)
            print(f"{group.parent}\n  keep {group.keep} ({group.counts[group.keep]})  <-  {others}")
        if not args.merge:
            print("\nRun with --merge to fold each group into the folder marked 'keep'.")
            return 0
        batch_id, moved, removed = organizer.merge_folders(group.merge for group in groups)
        print(f"\nMerged {len(groups)} group(s): {len(moved)} file(s) moved, {removed} empty folder(s) removed.")
        if moved:
            print(f"Undo with: undo --batch {batch_id}")
        for failed, reason in organizer.last_failures:
            print(f"WARNING: could not move {failed.source}: {reason}")
        return 0 if not organizer.last_failures else 1

    if args.command == "copies":
        stacks = organizer.copy_stacks()
        if not stacks:
            print("No numbered copy pile-ups found.")
            return 0
        for stack in stacks:
            print(f"{stack.folder}\n  {stack.plain_name}: {len(stack.members)} copies, newest {stack.newest.name}")
        if not args.stack:
            print("\nRun with --stack to keep the newest under the plain name and move the rest into 'Older versions'.")
            return 0
        batch_id, moved, _ = organizer.merge_folders((), stacks)
        print(f"\nStacked {len(stacks)} pile-up(s): {len(moved)} file(s) moved.")
        if moved:
            print(f"Undo with: undo --batch {batch_id}")
        for failed, reason in organizer.last_failures:
            print(f"WARNING: could not move {failed.source}: {reason}")
        return 0 if not organizer.last_failures else 1

    if args.command == "find":
        from .locate import build_index, refresh_state, search

        matches = search(build_index(organizer.records()), " ".join(args.query), limit=max(1, args.limit))
        if not matches:
            print("Nothing in the history matches that.")
            return 0
        for trail in matches:
            state = refresh_state(trail)
            when = format_local_time(trail.timestamp) if trail.timestamp else ""
            earlier = [name for name in trail.names if name != trail.name]
            print(f"{trail.name}  [{state}]  {when}")
            print(f"  now:  {trail.path}")
            if earlier:
                print(f"  was:  {', '.join(earlier[-3:])}")
        return 0

    if args.command == "undo":
        batch_id, count, warnings = organizer.undo_batch(args.batch)
        if batch_id is None:
            print("Nothing is available to undo.")
            return 0
        print(f"Restored {count} file(s) from batch {batch_id}.")
        for warning in warnings:
            print(f"WARNING: {warning}")
        return 0 if not warnings else 1

    if args.command == "history":
        batches = organizer.history(args.limit)
        if args.json:
            print(json.dumps(batches, indent=2))
            return 0
        if not batches:
            print("No move history found.")
            return 0
        for batch in batches:
            categories = batch.get("categories", {})
            if isinstance(categories, dict):
                category_text = ", ".join(f"{name}: {count}" for name, count in sorted(categories.items()))
            else:
                category_text = ""
            status = batch_status(int(batch.get("count", 0)), int(batch.get("undone", 0)))
            print(f"{format_local_time(batch.get('timestamp'))}  {batch.get('batch_id')}  "
                  f"{batch.get('count')} file(s)  [{status}]")
            if category_text:
                print(f"  {category_text}")
        return 0

    if args.command == "stats":
        insights = summarize(organizer.records())
        if args.json:
            print(json.dumps({
                "files_moved": insights.files_moved,
                "files_undone": insights.files_undone,
                "files_kept": insights.files_kept,
                "batches": insights.batches,
                "by_category": dict(insights.by_category.most_common()),
                "by_classifier": dict(insights.by_classifier.most_common()),
                "by_month": dict(insights.by_month),
                "top_folders": dict(insights.top_folders),
            }, indent=2))
            return 0
        print(f"Files organized: {insights.files_kept}  (moved {insights.files_moved}, "
              f"undone {insights.files_undone}) in {insights.batches} batch(es)")
        for title, counter in (("By category", insights.by_category), ("Recognized by", insights.by_classifier)):
            if counter:
                print(f"\n{title}:")
                for name, count in counter.most_common():
                    print(f"  {count:>5}  {name}")
        return 0

    if args.command == "scan":
        folders = _configured_folders(settings, args.folder)
        recursive = args.recursive or (settings.recursive and not args.folder)
        files = _scan_files(
            organizer,
            folders,
            recursive=recursive,
            minimum_age=max(0, args.min_age),
            only_ext=_extension_set(args.only_ext),
            limit=args.limit,
        )
        moves = _filter_moves(organizer.plan(files), args.category)
        for path, reason in organizer.last_plan_errors:
            print(f"WARNING: left {path} alone, it couldn't be read: {reason}", file=sys.stderr)
        if args.apply:
            batch_id, results = organizer.apply(moves)
            if args.json:
                print(json.dumps({"batch_id": batch_id, "moves": _moves_payload(results, applied=True)}, indent=2))
            else:
                _display(results, applied=True)
                _summary(results, organizer)
                if args.stats:
                    _print_stats(files, results)
            _notify_moves(results, settings)
            moved = sum(1 for item in results if item.note != "duplicate skipped")
            for failed, reason in organizer.last_failures:
                print(f"WARNING: could not move {failed.source}: {reason}", file=sys.stderr)
            if args.cleanup_empty and recursive:
                removed = sum(organizer.remove_empty_folders(folder) for folder in folders)
                if removed and not args.json:
                    print(f"Removed {removed} empty folder(s).")
            if not args.json:
                print(f"\nApplied batch {batch_id}: {moved} file(s) moved. Run 'undo' to restore it.")
        else:
            if args.json:
                print(json.dumps({"moves": _moves_payload(moves, applied=False)}, indent=2))
            else:
                _display(moves)
                _summary(moves, organizer)
                if args.stats:
                    _print_stats(files, moves)
                print("\nPreview only: nothing was changed. Add --apply when the destinations look right.")
        if organizer.classifier.last_ai_error:
            print(f"WARNING: {ai_service(settings)[0]} was unavailable; local fallback used: "
                  f"{organizer.classifier.last_ai_error}")
        return 0

    seen: dict[str, tuple[int, int]] = {}
    mode = "LIVE MOVE" if args.apply else "PREVIEW"
    folders = _configured_folders(settings, args.folder)
    recursive = args.recursive or (settings.recursive and not args.folder)
    only_ext = _extension_set(args.only_ext)
    print(f"Watching {len(folders)} inbox(es) in {mode} mode. Press Ctrl+C to stop.")
    try:
        while True:
            files = _scan_files(
                organizer,
                folders,
                recursive=recursive,
                minimum_age=settings.minimum_age_seconds,
                only_ext=only_ext,
                limit=None,
            )
            fresh = _filter_moves(organizer.plan(fresh_files(files, seen)), args.category)
            if fresh:
                if args.apply:
                    _, results = organizer.apply(fresh)
                    _notify_moves(results, settings)
                    if args.json:
                        print(json.dumps({"moves": _moves_payload(results, applied=True)}))
                    else:
                        _display(results, applied=True)
                else:
                    if args.json:
                        print(json.dumps({"moves": _moves_payload(fresh, applied=False)}))
                    else:
                        _display(fresh, applied=False)
            time.sleep(settings.scan_interval_seconds)
    except KeyboardInterrupt:
        print("\nWatcher stopped.")
        return 0
