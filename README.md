# Smart File Organizer

A Windows-friendly Python organizer that previews every decision before moving anything. It uses explicit local rules first, optionally asks Gemini about ambiguous files, routes each file to the **real Windows system folder** it belongs in (Videos, Music, Pictures, Documents) or a catch-all Library, avoids overwriting duplicates, records every move, and can undo the latest batch.

## Requirements

- **Windows 10 or 11** — the organizer resolves destinations through the Win32 Known Folder API.
- **Python 3.9+** — check with `python --version`. Get it from [python.org](https://www.python.org/downloads/) and tick *Add Python to PATH* during install.
- No third-party packages are required; the core runs on the Python standard library.
- Optional: [`pypdf`](https://pypi.org/project/pypdf/) for local PDF text matching, and a [Gemini API key](#gemini-setup-optional) for content-aware sorting of ambiguous files.

## Installation

### Windows desktop app

Run `release/SmartFileOrganizer-Setup-2.0.0.exe` to install the standalone app for your Windows account. Python is bundled. Setup adds Start menu and desktop shortcuts, an optional **Tidy with Smart File Organizer** entry on the folder right-click menu, and an entry in Windows Installed Apps for uninstalling. Installing over an older version keeps your settings and history.

New in 2.0:

- **Versions, not copies**: a re-downloaded document takes its name and the older one moves into an *Older versions* folder beside it, instead of piling up as `Report (1)`, `(2)`, `(3)`.
- **Find anything** (`Ctrl+K`): search every file the app has moved, by any name it has had, see where it is now, open it or put it back.
- **Teach it once**: *Always sort files like this here* turns a category correction into a rule.
- **Tray icon**: closing the window keeps auto-tidy running in the notification area; right-click the icon to pause it for an hour, tidy now, find a file or quit.
- **Smart names**: with Gemini on, `Screenshot 2026-11-04 191104.png` becomes `Screenshot 2026-11-04 191104 - API usage quotas.png`.

The desktop app has eight pages, reachable from the sidebar or `Ctrl+1`…`Ctrl+8`:

- **Sort plan**: pick a folder (or a quick pick), preview, then search, filter, sort and review the plan before organizing. Rows that would create a folder are marked `(new)`. Right-click a row to open it, show it in Explorer, change its category, drop it from the plan or tell the sorter to leave that kind of file alone. Moved rows stay visible with a ✓, and a banner offers **Undo** straight away.
- **Activity**: every batch with local times, status (kept, undone, partly undone, in the Recycle Bin), search, CSV export, a per-batch file list, and undo for *any* sort batch, not just the last.
- **Folders**: look-alike folders such as `Action Plan` / `Action Plans` or `Academic` / `Academics`, grouped with the fullest one marked *keep*, and pile-ups of numbered copies (`Menu.docx`, `Menu (1).docx`, `Menu (2).docx`). Pick a different name to keep, then tidy one group or all of them: folders are merged and the newest copy keeps the plain name while the rest move to *Older versions*. Each run is one undoable batch in Activity; clashing file names get a number and nothing is deleted except folders left empty. The sidebar shows how many are waiting.
- **Insights**: all-time totals, top categories, the last six months, how files were recognized and the busiest folders.
- **Storage** *(beta)*: scan whole drives to see what takes the space — a usage meter per drive and a folder tree you can open level by level — plus the **biggest files**, **duplicate copies** (one copy of each is always kept) and **old downloads** you haven't touched for months. Files you choose go to the **Windows Recycle Bin** after a confirmation, so they can be restored from there, and each clean-up is listed in Activity. Windows, program and app files, anything inside a project (`.git`, `node_modules` and the like), hidden files and online-only OneDrive files are never offered. Scans are read-only and run in the background; nothing is scanned until you press *Scan drives*.
- **Rules**: add, edit and delete custom rules with validation, try a file to see where it would go, and browse the destination roots.
- **Settings**: inbox folders, duplicate policy, review threshold, timing, ignore lists, notifications, Gemini, light/dark theme, auto-tidy and opening at sign-in. Saving validates first and keeps `config.json.bak`.
- **About**: where everything is stored and a health check.

The app has a glassy light and dark look with gentle motion — pages slide in, numbers count up — that follows Windows' *Animation effects* setting and can be switched off under Settings › App.

Preview never moves files. **Auto-tidy** (sidebar pill or Settings) sorts new files in your inbox folders while the app is open. Press `F1` for every keyboard shortcut. See [CHANGELOG.md](CHANGELOG.md) for the full list of changes.

Settings live in `%LOCALAPPDATA%\Smart File Organizer\config.json` and survive app upgrades and uninstall. Fresh installations use local classification; Gemini is disabled until configured. To import an existing checkout's settings once before launching the installed app:

```powershell
python -c "from pathlib import Path; from smart_sorter.desktop import prepare_user_config; prepare_user_config(Path('config.json').resolve())"
```

Import preserves absolute destination paths and the original history file, so desktop and CLI share undo history. Existing desktop settings are never overwritten.

To rebuild on Windows, create `.venv`, install `requirements-build.txt`, install [Inno Setup](https://jrsoftware.org/isdl.php), then run the script below. It finds `ISCC.exe` in `.tools\InnoSetup` or the usual install folders; pass `-InnoCompiler 'C:\path\to\ISCC.exe'` otherwise. The version comes from `smart_sorter/__init__.py`.

```powershell
.\packaging\build.ps1
```

Packaging follows the [PyInstaller windowed app options](https://pyinstaller.org/en/stable/usage.html). The installer output is under `release/`. The original command-line workflow remains available below.

### From source

Open PowerShell and clone the repository:

```powershell
git clone https://github.com/pwavwef-web/smart-file-organizer.git
cd smart-file-organizer
```

(Optional) install `pypdf` for local PDF keyword matching:

```powershell
python -m pip install pypdf
```

That's it — there is nothing to build. Verify it runs and see where each destination root resolves on your machine:

```powershell
python -m smart_sorter check
```

## Quick start

Open the desktop UI:

```powershell
.\ui.ps1
```

or:

```powershell
python -m smart_sorter ui
```

Preview sorting the bundled `sample_inbox` into `sample_sorted` without touching any of your real folders:

```powershell
python -m smart_sorter --config config.sample.json scan
```

`scan` is preview-only — nothing moves until you add `--apply`. When the suggestions look right, run one deliberate batch against your own `config.json`:

```powershell
python -m smart_sorter scan --apply
```

Undo the most recent batch at any time:

```powershell
python -m smart_sorter undo
```

Need a tighter preview? The scanner can now slice and report the plan before you move anything:

```powershell
python -m smart_sorter --config config.sample.json scan --only-ext pdf,jpg --limit 25 --stats
python -m smart_sorter --config config.sample.json scan --json
python -m smart_sorter history --limit 5
```

Find where a file went (by any name it has had), or stack old `(1)`/`(2)` pile-ups:

```powershell
python -m smart_sorter find luban workshop
python -m smart_sorter copies
python -m smart_sorter copies --stack
```

See [First run](#first-run) below for a fuller walkthrough, and [Always-on auto-sort](#always-on-auto-sort) to keep it running in the background.

## Safety model

- `scan` and `watch` are preview-only by default.
- Moving files requires the explicit `--apply` flag.
- Existing files are never overwritten. A document arriving with the same name as a different one takes the name, and the older one moves into an `Older versions` folder beside it (one undo restores both). Photos, music, videos and generic names such as `download.jpg` become `name (1).ext` instead. Set `on_name_clash` to `number` to always number.
- Byte-identical duplicates are detected by SHA-256 and handled by the `on_duplicate` policy instead of cluttering your folders.
- Files already sitting in their correct destination are skipped, so the watcher never re-moves or churns sorted files.
- Nothing is deleted outright. The only clean-up is on the Storage page, which sends files you pick to the Windows Recycle Bin after a confirmation, re-checks each file first, and never offers the last copy of a duplicate.
- `undo` restores the most recent move batch.
- Shortcuts and system files (`.lnk`, `.url`, `.ini`) are ignored.
- Dotfiles are skipped by default, and `ignore_patterns` can exclude glob-style names such as `*.bak`.
- Optional confidence review can route weak classifications to `{Library}\Review\<Category>`.
- Gemini sees a file only when no local keyword rule matches. The controls are in `config.json`.

## Where files go: destination roots

Destinations are written as templates that begin with a **root token** in braces, followed by an optional subpath:

| Token | Resolves to (via the Win32 Known Folder API) |
|-------|----------------------------------------------|
| `{Videos}` | Your real Videos folder — even if you relocated it to another drive |
| `{Music}` | Your real Music folder |
| `{Pictures}` | Your real Pictures folder |
| `{Documents}` | Your real Documents folder |
| `{Downloads}`, `{Desktop}`, `{Home}` | The corresponding known folders |
| `{Library}` | The catch-all in `library_root` (default `%USERPROFILE%\Sorted Files`) |

Because roots are resolved through the Windows Known Folder API, the organizer honours folders you have moved to another drive instead of guessing `%USERPROFILE%\Videos`. Run `python -m smart_sorter check` to see exactly where every root resolves on your machine. You can override or add roots with a `locations` block in `config.json`.

A destination with no leading `{Root}` (e.g. `"Documents\\Career\\CVs"`) is treated as a path under `{Library}` for backward compatibility.

### Date and format tokens

Subpaths may contain tokens that are filled in per file, so media groups itself by date:

- `{yyyy}` / `{year}`, `{mm}` / `{month}`, `{dd}` / `{day}`, `{yyyy-mm}`
- `{ext}`, `{category}`

For example, photos default to `{Pictures}\Photos\{yyyy}\{yyyy-mm}`, and for JPEG/TIFF the date comes from the **EXIF capture time** (falling back to the file's modified time). Unknown tokens are rejected when the config loads, so typos fail fast.

### Duplicate policy

`on_duplicate` controls what happens when an identical file already occupies the target path:

- `separate` (default) — route the duplicate to `{Library}\Duplicates\<Category>` so your main folders stay clean.
- `skip` — leave the duplicate in place; nothing is moved.
- `version` — keep both as `name (1).ext`.

Duplicate detection compares the incoming file against the file it would collide with at the destination (same name, same folder) — the usual "downloaded it twice" case.

## First run

Open PowerShell in this folder and run:

```powershell
python -m smart_sorter check
python -m smart_sorter --config config.sample.json scan
```

The sample config sorts `sample_inbox` into `sample_sorted` (with its roots redirected there) so you can see multi-folder routing without touching your real folders. Nothing moves in preview.

When the suggestions look right, run one deliberate batch against your real config:

```powershell
python -m smart_sorter scan --apply
```

To continuously sort new files, run `watch-live.ps1`; it asks you to type `LIVE` first. `watch-preview.ps1` continuously reports decisions without moving files.

To restore the latest batch:

```powershell
python -m smart_sorter undo
```

## Always-on auto-sort

Use the desktop app: in **Settings**, turn on **Auto-tidy** and **Open Smart File Organizer when I sign in to Windows**. The app starts minimized at sign-in and sorts new inbox files in the background, with no console window.

Don't also run the CLI watcher (`watch --apply`) on the same inboxes, because both would try to move the same files. If you set up the older `SmartFileOrganizer-AutoSort` logon task, turn it off:

```powershell
Disable-ScheduledTask -TaskName SmartFileOrganizer-AutoSort
```

For a CLI-only setup without the app, register the task with `pythonw.exe` instead of `python.exe` so no console window opens:

```powershell
$py = Join-Path (Split-Path (python -c "import sys; print(sys.executable)")) "pythonw.exe"
$action = New-ScheduledTaskAction -Execute $py -Argument "-m smart_sorter watch --apply" -WorkingDirectory (Get-Location).Path
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
Register-ScheduledTask -TaskName "SmartFileOrganizer-AutoSort" -Action $action -Trigger $trigger -Force
```

## Gemini setup (optional)

The organizer works without Gemini using local keywords and extensions. To enable content-aware classification for ambiguous files, create a Gemini API key in Google AI Studio and set it for the current PowerShell session:

```powershell
$env:GEMINI_API_KEY = "your-key-here"
python -m smart_sorter check
```

To save the key for future Windows sessions:

```powershell
[Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "your-key-here", "User")
```

Do not paste the key into `config.json`. Restart PowerShell after saving it.

Gemini is currently configured as `gemini-3.6-flash`. Images or PDFs up to 12 MB and up to 8,000 characters of locally extracted document text may be sent only when local rules are inconclusive. Set `enabled`, `send_images`, `send_pdf_files`, or `send_document_text` to `false` in `config.json` for stricter privacy.

### Gemini content subfolders

With `gemini.suggest_subfolder` set to `true`, Gemini names a short content subfolder for the file. This is most useful for screenshots: a terminal capture is filed under `Pictures\Screenshots\{yyyy}\Terminal`, a chat under `…\Chat`, a code capture under `…\Code`, and so on. Screenshots always stay in the Screenshots bucket — Gemini only names the subfolder, never re-buckets them. The label is sanitized to a single safe folder name (letters, numbers, spaces).

Before a new subfolder is created, the sorter looks for one that already means the same thing (`gemini.reuse_similar_folders`, on by default):

- Gemini is shown the subfolders that already exist in each category and asked to reuse an exact name when one fits.
- Its answer is then matched against the folders on disk. Singular/plural (`Action Plan` / `Action Plans`, `Policy` / `Policies`), case and punctuation, spacing (`Course Work` / `Coursework`), filler words (`Academic Documents` / `Academic`) and a one-letter typo in longer names (`Organisation` / `Organization`) all count as the same folder. Different topics such as `Contract` / `Contact` or `Project Plan` / `Project Proposal` stay apart.
- When several twins already exist, the file goes to the one holding the most files, so a split topic drifts back together.
- Names chosen earlier in the same preview count too, so one preview never plans both `Action Plan` and `Action Plans`.

The plan's *Why* column says which happened, e.g. `(existing folder: Action Plan, not a new 'Action Plans')`. Twins made before this existed can be merged on the **Folders** page or with `folders --merge`.

## Desktop notifications

When files are moved in `--apply`/live mode, a Windows toast summarizes the batch and the folder each file landed in (e.g. `Moved Screenshot… -> Pictures\Screenshots\2026\Terminal`). One toast is shown per batch, listing up to `notifications.max_files` files. Turn it off with `notifications.enabled: false`. Notifications are best-effort and never block or crash sorting. Click the toast or its **Open folder** button to open the destination in File Explorer. For a batch containing multiple destination folders, the toast opens the first listed file's folder.

## Customize destinations

Edit `config.json`:

- `locations` — add or override named roots, e.g. `{ "Library": "D:\\Archive" }`.
- `default_location` — the root used for destinations without a `{Root}` token (default `Library`).
- `on_duplicate` — `separate`, `skip`, or `version`.
- `rules` — high-priority keyword rules; destinations use the token syntax above. Add project rules above general ones.

Additional config knobs:

- `minimum_confidence` routes classifications below this score to `review_location`.
- `review_location` is the destination template for low-confidence files, e.g. `{Library}\\Review\\{category}`.
- `ignore_patterns` adds glob-style file/path filters such as `*.bak` or `*\\Temp\\*`.
- `include_hidden` can be set to `true` to include dotfiles such as `.env`.

## New CLI controls

- `ui` opens the desktop interface for previewing, moving selected files, undoing the latest batch, and reading recent history.
- `scan --min-age N` includes only files older than N seconds.
- `scan --limit N` plans at most N discovered files.
- `scan --only-ext pdf,jpg` restricts by extension; repeat the flag if useful.
- `scan --category Receipts` shows or applies only one planned category; repeat for several.
- `scan --json` emits machine-readable planned/applied actions.
- `scan --stats` shows considered-file and extension counts.
- `watch --folder PATH` watches one folder instead of every configured inbox.
- `watch --recursive` includes subfolders for a watch run.
- `watch --only-ext` / `watch --category` / `watch --json` use the same filters/output mode continuously.
- `history --limit N --json` inspects recent move batches, with local times and kept/undone status.
- `undo --batch ID` restores one specific batch instead of the latest.
- `stats` (or `stats --json`) prints all-time totals by category and by how files were recognized.
- `scan --apply --cleanup-empty` removes empty subfolders left behind by a recursive scan.
- `folders` lists look-alike folders in your sorted locations; `folders --merge` folds each group into its fullest folder as one batch you can undo with `undo --batch ID`.
- `--version` prints the installed version.

PDF text extraction is optional. Install `pypdf` if you want local PDF keyword matching before Gemini:

```powershell
python -m pip install pypdf
```

Without it, PDFs still sort by filename, Gemini (if enabled), or extension.

## License

Smart File Organizer is open-source software licensed under the [MIT License](LICENSE). You may use, copy, modify, and redistribute it under the licence's terms.
