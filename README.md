# Smart File Organizer

A Windows-friendly Python organizer that previews every decision before moving anything. It uses explicit local rules first, optionally asks Gemini or Claude about ambiguous files, routes each file to the **real Windows system folder** it belongs in (Videos, Music, Pictures, Documents) or a catch-all Library, avoids overwriting duplicates, records every move, and can undo the latest batch.

## Requirements

- **Windows 10 or 11** — the organizer resolves destinations through the Win32 Known Folder API.
- **Python 3.9+** — check with `python --version`. Get it from [python.org](https://www.python.org/downloads/) and tick *Add Python to PATH* during install.
- No third-party packages are required; the core runs on the Python standard library.
- Optional: [`pypdf`](https://pypi.org/project/pypdf/) for local PDF text matching, and a [Gemini API key](#gemini-setup-optional) or a [Claude API key](#claude-setup-optional) for content-aware sorting of ambiguous files. Claude also needs the `anthropic` package.

## Installation

### Windows desktop app

Run `release/SmartFileOrganizer-Setup-2.4.0.exe` to install the standalone app for your Windows account. Python is bundled. Setup adds Start menu and desktop shortcuts, optional Explorer right-click entries (see below), and an entry in Windows Installed Apps for uninstalling. Installing over an older version keeps your settings and history.

New in 2.4 — **sort straight from Explorer**: select any files, right-click, and pick **Smart File Organizer › Sort now** to file them all in one undoable batch, or **Preview where they'd go…** to check first in the app. Folders keep **Tidy with Smart File Organizer**. See [Explorer right-click menu](#explorer-right-click-menu).

New in 2.1 — a much bigger **Storage** page:

- **Suggestions**: what would free the most space, biggest win first, each with one button that does it. A free-space trend says how fast a drive is filling up.
- **Deep clean**: temporary files, browser and app caches, crash reports, unfinished downloads, old installers, empty folders and the Recycle Bin, measured in seconds.
- **Smarter duplicates**: whole **copied folders**, and **photos that look the same** (resized, re-saved, bursts) with a side-by-side preview. A cache makes the next scan fast.
- **Low-space alerts and a weekly check**: a notification when a drive runs low, and (optionally) a weekly clean of temporary files.
- **Google Drive**: move big files you rarely use to Google Drive — uploaded, checked, then the copy here goes to the Recycle Bin — and bring them back any time.

New in 2.0:

- **Versions, not copies**: a re-downloaded document takes its name and the older one moves into an *Older versions* folder beside it, instead of piling up as `Report (1)`, `(2)`, `(3)`.
- **Find anything** (`Ctrl+K`): search every file the app has moved, by any name it has had, see where it is now, open it or put it back.
- **Teach it once**: *Always sort files like this here* turns a category correction into a rule.
- **Tray icon**: closing the window keeps auto-tidy running in the notification area; right-click the icon to pause it for an hour, tidy now, find a file or quit.
- **Smart names**: with Gemini or Claude on, `Screenshot 2026-11-04 191104.png` becomes `Screenshot 2026-11-04 191104 - API usage quotas.png`.

The desktop app has eight pages, reachable from the sidebar or `Ctrl+1`…`Ctrl+8`:

- **Sort plan**: pick a folder (or a quick pick), preview, then search, filter, sort and review the plan before organizing. Rows that would create a folder are marked `(new)`. Right-click a row to open it, show it in Explorer, change its category, drop it from the plan or tell the sorter to leave that kind of file alone. Moved rows stay visible with a ✓, and a banner offers **Undo** straight away.
- **Activity**: every batch with local times, status (kept, undone, partly undone, in the Recycle Bin), search, CSV export, a per-batch file list with a **Copy** button beside each path, and undo for *any* sort batch, not just the last.
- **Folders**: look-alike folders such as `Action Plan` / `Action Plans` or `Academic` / `Academics`, grouped with the fullest one marked *keep*, and pile-ups of numbered copies (`Menu.docx`, `Menu (1).docx`, `Menu (2).docx`). Pick a different name to keep, then tidy one group or all of them: folders are merged and the newest copy keeps the plain name while the rest move to *Older versions*. Each run is one undoable batch in Activity; clashing file names get a number and nothing is deleted except folders left empty. The sidebar shows how many are waiting.
- **Insights**: all-time totals, top categories, the last six months, how files were recognized and the busiest folders.
- **Storage**: seven tabs.
  - **Suggestions**: low-space warnings and what would free the most, each with one button: empty the Recycle Bin, clear junk, review duplicates, copied folders or similar photos, clear old downloads, move big files to Google Drive, or open Windows' own clean-up for `Windows.old`.
  - **Overview**: a usage meter per drive, how fast free space is changing ("1.2 GB less free each day lately — full in about 40 days"), and a folder tree you can open level by level. Right-click a folder to never offer files from it.
  - **Clean up**: temporary files, browser caches (Chrome, Edge, Firefox, Brave, Vivaldi, Opera), app caches (Discord, Slack, Teams, VS Code), crash reports, developer package caches, unfinished downloads, old installers, empty folders and the Recycle Bin. Tick what to clear. Caches and temporary files are *deleted* (apps make them again); leftovers in Downloads go to the Recycle Bin; the Recycle Bin is only emptied when you tick it. Files used in the last 3 days, read-only or system files, a temporary folder any app still has open, and a browser's cache while it's running are always left alone.
  - **Duplicates**: exact copies, **copied folders** (every file compared) and **similar photos**, with a preview of the photo kept beside the one selected. One copy always stays.
  - **Big files** and **Old files**: the largest files and inbox files untouched for months, to recycle or move to Google Drive. Tick the box beside each file you want (or the box in the heading, or Ctrl+A, for all of them), then act on them together.
  - **Google Drive**: big files you haven't changed for months, and everything already moved there, with *Open in Drive* and *Bring back*.

  Your own files only ever go to the **Windows Recycle Bin**, after a confirmation and a fresh re-check of each one. Every clean-up and move is listed in Activity. Windows, program and app files, anything inside a project (`.git`, `node_modules` and the like), hidden files, online-only OneDrive files and folders you excluded are never offered. Scans are read-only and run in the background.
- **Rules**: add, edit and delete custom rules with validation, try a file to see where it would go, and browse the destination roots.
- **Settings**: inbox folders, scheduled tidy, duplicate policy, review threshold, timing, ignore lists, notifications, AI help (Gemini or Claude), Storage (low-space alerts, the weekly check and clean, similar photos, copied folders, excluded folders, Google Drive), light/dark theme, auto-tidy, opening at sign-in and the Explorer right-click menu. Saving validates first and keeps `config.json.bak`.
- **About**: where everything is stored, including the app log, and a health check.

The app has a glassy light and dark look with gentle motion — pages slide in, numbers count up — that follows Windows' *Animation effects* setting and can be switched off under Settings › App.

Preview never moves files. **Auto-tidy** (sidebar pill or Settings) sorts new files in your inbox folders while the app is open. **Scheduled tidy** (Settings) sorts them at the days and times you pick instead. Press `F1` for every keyboard shortcut. See [CHANGELOG.md](CHANGELOG.md) for the full list of changes.

Settings live in `%LOCALAPPDATA%\Smart File Organizer\config.json` and survive app upgrades and uninstall. Fresh installations use local classification; Gemini and Claude are disabled until configured. To import an existing checkout's settings once before launching the installed app:

```powershell
python -c "from pathlib import Path; from smart_sorter.desktop import prepare_user_config; prepare_user_config(Path('config.json').resolve())"
```

Import preserves absolute destination paths and the original history file, so desktop and CLI share undo history. Existing desktop settings are never overwritten.

Each installer has a `.sha256` file beside it. To check a download is intact, compare it with:

```powershell
(Get-FileHash .\release\SmartFileOrganizer-Setup-2.4.0.exe -Algorithm SHA256).Hash
```

To rebuild on Windows, create `.venv`, install `requirements-build.txt`, install [Inno Setup](https://jrsoftware.org/isdl.php), then run the script below. It finds `ISCC.exe` in `.tools\InnoSetup` or the usual install folders; pass `-InnoCompiler 'C:\path\to\ISCC.exe'` otherwise. The version comes from `smart_sorter/__init__.py`.

```powershell
.\packaging\build.ps1
```

The build runs the whole test suite first and stops if a test fails (`-SkipTests` skips them for a local experiment, never for a release). After PyInstaller it runs the finished app with `--self-check`, which loads every module, the bundled assets and Tcl/Tk without opening a window, so a packaging mistake fails the build. Packaging follows the [PyInstaller windowed app options](https://pyinstaller.org/en/stable/usage.html). The installer and its checksum are written to `release/`. After installing, `python packaging\check_explorer_menu.py - FILE...` prints the right-click menu Explorer builds for those files, without clicking; give an entry's text instead of `-` to run it. The original command-line workflow remains available below.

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

## Explorer right-click menu

Select one file or a few hundred in File Explorer, right-click, and choose **Smart File Organizer**:

| Entry | What happens |
|-------|--------------|
| **Sort now** | Every selected file is filed by your rules (and Gemini or Claude, if on) as **one batch**. A notification says where they went; click it to open the folder. Undo the batch from Activity, like any other. |
| **Preview where they'd go…** | The app opens on the Sort plan with *just those files*. Change a category, drop a row, then **Organize**. *Show folders instead* goes back to folder previews. |

A folder in the selection stands for the files directly inside it. Shortcuts, `desktop.ini`, Office lock files (`~$…`) and anything matching your ignore lists are left out and named in the notification. A file you pick is sorted even if it is hidden or already in your library, so a misfiled file can be put right. With the app open, the request goes to its window and waits its turn behind any task that's already running; with the app closed, *Sort now* sorts in the background and exits, and *Preview* opens the app.

Right-click a folder for **Tidy with Smart File Organizer**, or the empty space inside one for **Tidy this folder…**, to preview a whole folder. You can also drop files on the app's desktop icon to preview just those.

On Windows 11 the entries are under **Show more options** (or Shift+right-click), like every classic menu entry; only Store-packaged apps can add to the short menu.

Setup adds the entries when *Add Smart File Organizer to the right-click menu* is ticked. Turn them on or off any time under **Settings › App**; the About health check says whether they're there. Uninstalling removes them. From the command line, `python -m smart_sorter files PATH... [--apply]` does what *Sort now* does.

How it works: each menu entry is a per-user COM **DropTarget** verb (`HKCU\Software\Classes`, no admin rights). Explorer starts `SmartFileOrganizer.exe --explorer sort -Embedding` once and drops the whole selection on it in one call. A plain command-line entry would start one copy of the app per selected file. The server runs in its own process, never inside Explorer, so it can't slow Explorer down or crash it. The app writes these keys itself (`SmartFileOrganizer.exe --register-shell` / `--unregister-shell`, which Setup runs), so Setup and Settings always agree.

## Safety model

- `scan` and `watch` are preview-only by default.
- Moving files requires the explicit `--apply` flag.
- Existing files are never overwritten. A document arriving with the same name as a different one takes the name, and the older one moves into an `Older versions` folder beside it (one undo restores both). Photos, music, videos and generic names such as `download.jpg` become `name (1).ext` instead. Set `on_name_clash` to `number` to always number.
- Byte-identical duplicates are detected by SHA-256 and handled by the `on_duplicate` policy instead of cluttering your folders.
- Files already sitting in their correct destination are skipped, so the watcher never re-moves or churns sorted files.
- Your own files are never deleted outright. Clearing them happens only on the Storage page, which sends files you pick to the Windows Recycle Bin after a confirmation, re-checks each file first (copies hashed again in full, folders compared file by file, photos looked at again), and never offers the last copy of a duplicate.
- The only things deleted outright are temporary files and caches on the Storage page's *Clean up* tab, which apps make again, and the Recycle Bin when you tick it. They are deleted only inside the known temporary and cache folders, never through a link, never in or around your own folders, and never while in use. The optional weekly clean only clears temporary files and crash reports.
- Moving a file to Google Drive uploads it and checks Google's checksum (or the copy, for Google Drive for desktop) before the copy here goes to the Recycle Bin.
- `undo` restores the most recent move batch. If one file is open in another program, the rest go back and undoing again later finishes the job. A file whose sorted spot has since been taken by a different file is left alone rather than brought back by mistake.
- A file open in another program is never moved. Auto-tidy tries it again later, waiting longer each time (up to 30 minutes), and leaves files you put back with undo where you put them.
- One file that can't be read (a damaged photo, an impossible date) is left where it is and named in the app log. It never stops everything else being sorted.
- Folder junctions and symbolic links are never followed when merging folders or scanning subfolders.
- Shortcuts and system files (`.lnk`, `.url`, `.ini`) are ignored.
- Dotfiles are skipped by default, and `ignore_patterns` can exclude glob-style names such as `*.bak`.
- Optional confidence review can route weak classifications to `{Library}\Review\<Category>`.
- Gemini or Claude sees a file only when no local keyword rule matches. The controls are in `config.json`.

## Google Drive setup (optional)

The Storage page can move big files you rarely use to Google Drive to free space, and bring them back.

- **Google Drive for desktop** (easiest): if it's installed in *Stream* mode, Connect… offers its `My Drive` folder. Files are copied there, checked, and Drive uploads them. *Mirror* mode keeps a full copy on this PC, so it isn't offered for files on the same disk.
- **Directly**: Google requires each app to have its own sign-in client. Create one once (about five minutes):
  1. Open the [Google Cloud console](https://console.cloud.google.com/apis/credentials) and create a project (any name).
  2. *APIs & Services › Library*: enable the **Google Drive API**.
  3. *OAuth consent screen*: choose *External*, add an app name and your e-mail, then **Publish** the app. The only permission asked for is `drive.file` (the app sees only the files it creates), which doesn't need Google's review. Left in *Testing*, Google expires the sign-in after 7 days.
  4. *Credentials › Create credentials › OAuth client ID › Desktop app*.
  5. In the app: Storage › Google Drive › *Connect…*, paste the Client ID and Client secret, and approve in the browser.

The sign-in is kept encrypted for your Windows account (`google-drive.bin` beside the settings, protected with DPAPI), never in `config.json`. Files go into a `Smart File Organizer` folder in My Drive, in the same folders they came from (`Videos\Trips\…`). *Disconnect* revokes access; files already in Drive stay there.

## Storage from the command line

`storage` is read-only: it reports, and the app's Storage page clears.

```powershell
python -m smart_sorter storage            # free space, junk and suggestions (a few seconds)
python -m smart_sorter storage --scan     # also duplicates, copied folders, similar photos, big files
python -m smart_sorter storage --scan --drive D: --json
```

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

To sort at set times instead of as files arrive, use **Settings › Scheduled tidy**: choose the days and times, such as `18:00` or `9 am, 6:30 pm`. The app does the tidying, so leave it running in the notification area and keep *Open Smart File Organizer when I sign in* on. If the PC was off or asleep at that time, it tidies once when it's next on, unless you turn that off. In the settings file:

```json
"schedule": {"enabled": true, "days": ["mon", "tue", "wed", "thu", "fri"], "times": ["09:00", "18:00"], "catch_up": true}
```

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

## Claude setup (optional)

Claude can do the same job as Gemini: pick the category, name a content subfolder and describe files with meaningless names. Only one of the two is used at a time. Create an API key in the [Claude Console](https://platform.claude.com/) and save it for your Windows account:

```powershell
[Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", "your-key-here", "User")
```

Do not paste the key into `config.json`. Restart the app (or PowerShell) after saving it. Then pick **Claude (Anthropic)** under Settings › AI help, or set it in `config.json`:

```json
"ai_provider": "claude",
"claude": {"model": "claude-opus-5-5", "effort": "low"}
```

From source, install the SDK first with `python -m pip install anthropic`; the desktop app bundles it. `python -m smart_sorter check` shows which service is in use and whether its key was found.

- `model` is any current Claude model. `claude-opus-5-5` is the default; `claude-haiku-5-5` costs far less per file. Claude's API is billed by use.
- `effort` is how hard Claude thinks about each file: `low` (the default), `medium`, `high`, `xhigh` or `max`.
- The switches under `"gemini"` apply to both services: `enabled`, `send_images`, `send_pdf_files`, `send_document_text`, `suggest_subfolder`, `reuse_similar_folders`, `describe_generic_names` and `max_file_bytes`.
- Claude reads JPEG, PNG, GIF and WebP as they are. Other pictures, and pictures over 5 MB, are sent as a smaller JPEG copy; the file itself is not changed.
- If Claude can't be reached or declines a file, the file is sorted by your rules and its type.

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
- `files PATH...` previews sorting just the files you name (a folder stands for the files directly inside it); add `--apply` to move them as one batch, `--json` for machine-readable output. It's what Explorer's *Sort now* does.
- `--version` prints the installed version.

PDF text extraction is optional. Install `pypdf` if you want local PDF keyword matching before Gemini:

```powershell
python -m pip install pypdf
```

Without it, PDFs still sort by filename, Gemini (if enabled), or extension.

## Troubleshooting

The desktop app keeps its own files in `%LOCALAPPDATA%\Smart File Organizer`. *About › App log* opens the log folder.

| File | What it holds |
|------|---------------|
| `logs\app.log` | Start-up, each auto-tidy and scheduled tidy batch, files that were busy and will be retried, and any unexpected error with its details. It rolls over at 1 MB and keeps three older logs (`app.log.1`…`.3`). |
| `logs\explorer.log` | Each right-click request from Explorer: how many files, what was sorted and what was left out, and any error. |
| `logs\crash.log` | Low-level details if the app ever crashes outright. Usually empty. |
| `desktop-error.log` | Why the app couldn't start, when it says so on screen. |
| `config.json`, `config.json.bak` | Your settings and the copy from before the last save. |
| `config.broken-<time>.json` | A settings file that couldn't be read. The app put back `config.json.bak` (or the defaults, keeping your history) and kept the damaged file here so nothing is lost. |

Setup writes its own log to `%TEMP%\Setup Log <date> #<n>.txt`. When reporting a problem, attach `app.log` and say which version *About* shows. The log holds file paths but never file contents or your Gemini key.

Tests run on GitHub Actions for every push to `main` and every pull request. Locally:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

## License

Smart File Organizer is open-source software licensed under the [MIT License](LICENSE). You may use, copy, modify, and redistribute it under the licence's terms.
