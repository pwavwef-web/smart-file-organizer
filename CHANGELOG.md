# Changelog

## 2.4.0 — 12 Dec 2026

**Sort files straight from Explorer.** Select any files, right-click, and choose **Smart File Organizer**.

1. **Sort now** files every selected file by your rules (and Gemini or Claude, if on) in one batch. A notification lists where they went and opens the folder when clicked. Undo the batch from Activity, like any other.
2. **Preview where they'd go…** opens the Sort plan with just those files. A banner says so; review, change categories, then Organize. *Show folders instead*, a quick pick or choosing a folder goes back to folder previews.
3. Any number of files works, and the app starts **once** for the whole selection, not once per file. Each entry is a COM "DropTarget" verb: Explorer starts the app with `--explorer sort -Embedding` and drops the selection on it in one call. The app runs in its own process, never inside Explorer.
4. With the app open, the request goes to its window. A request that arrives during another task waits its turn instead of being dropped, and two quick right-clicks queue up instead of the second one replacing the first. With the app closed, *Sort now* sorts in the background and exits; *Preview* opens the app.
5. A folder in the selection stands for the files directly inside it. Shortcuts, `desktop.ini`, Office lock files and anything matching your ignore lists are left out and named. A hidden file, or one already in your library, is sorted when you pick it.
6. **Settings › App** has a switch for the right-click menu, and the About health check says whether it's there. Setup's *right-click menu* option now covers files as well as folders. The app writes the menu itself (`--register-shell` / `--unregister-shell`), Setup runs that, and uninstalling removes every key.
7. Dropping files on the app's icon previews just those files.
8. New command: `python -m smart_sorter files PATH... [--apply] [--json]`.
9. Right-click requests are logged to `logs\explorer.log`. The build's self-check now also drops a real file on the menu server, so a packaging mistake fails the build.
10. The About health check scrolls when it's longer than the window; its last lines used to be cut off.
11. `packaging\check_explorer_menu.py` lists, or runs, the right-click menu Explorer builds for some files, without clicking.

On Windows 11 the entries are under **Show more options** (Shift+right-click), like every classic menu entry.

## 2.3.0 — 23 Nov 2026

**Claude can now look inside your files, as an alternative to Gemini.**

1. **Settings › AI help** (the section that was called Gemini) has a new **AI service** box: *Gemini (Google)* or *Claude (Anthropic)*. Gemini stays the choice until you change it, so nothing is different after updating.
2. Claude does everything Gemini does here: it picks the category, names a content subfolder, reuses a look-alike folder instead of making a twin, and describes files with meaningless names. Files it sorted show **Claude** as the source in the preview and in Activity.
3. Claude needs its own key, in the `ANTHROPIC_API_KEY` environment variable. Like the Gemini key, it is never written to the settings file or the log. The section says whether the key for the service you picked was found.
4. The model is `claude-opus-5-5` unless you change **Claude model**. `claude-haiku-5-5` costs far less per file. Claude's API is paid for by use; there is no free allowance.
5. The same switches decide what may be sent to either service: images, PDF files and document text. A file over 12 MB is never sent.
6. Pictures Claude can't read as they are (BMP, TIFF and the like), and pictures over 5 MB, are sent as a smaller JPEG copy. The file on your PC is not changed.
7. If Claude can't be reached, declines a file or the key is refused, the file is sorted by your rules and its type, as with Gemini, and the Organize page says why. It's also noted in the app log and shown in the About health check until the service answers again; this now applies to Gemini too. A refused key stops further attempts for that run, so the rest of the files don't wait.
8. In the settings file it's `"ai_provider": "claude"` and `"claude": {"model": "claude-opus-5-5", "effort": "low"}`. `python -m smart_sorter check` reports the service in use.

## 2.2.2 — 22 Nov 2026

1. **Pick several files at once on Storage.** Big files, Old files and Google Drive now have a tick box beside each file. Clicking a box adds that file to the selection, or takes it out, and leaves the others ticked. *Recycle selected* and *Move to Google Drive* then act on every ticked file together.
2. The box in the heading of Big files and Old files, or Ctrl+A, ticks every file that can be cleared, and clicking it again unticks them all. On Google Drive, a group's box ticks every file in that group. Locked files (Windows, app and project files) have a grey box and are never ticked.
3. Above the list, the count and total size of what's ticked show as you pick ("3 files selected · 320.7 MB"). The right-click menu says how many files it will move.
4. Clicking a file's name still selects just that file, and Ctrl+click and Shift+click work as before. Double-clicking a box doesn't open the file. *Show file* shows the row you clicked last.

## 2.2.1 — 18 Nov 2026

1. **The tray icon no longer goes missing after a restart.** When the app opens at sign-in before the taskbar is ready, Windows can turn the icon away. 2.2.0 then gave up for the whole session, so closing the window offered to quit and stop auto-tidy. Now the icon keeps trying (after 1 s, 2 s, 4 s and so on, then every 30 s) and shows up as soon as the taskbar is ready.
2. Until the icon shows, closing the window minimizes it to the taskbar so auto-tidy keeps sorting. A window that opened at sign-in, or that you closed in the meantime, moves into the notification area once the icon appears. A window you opened again in the meantime stays open.
3. The About health check says when the app is still waiting for the taskbar, and the app log notes when the icon was turned away and when it was added.

## 2.2.0 — 9 Nov 2026

**Scheduled tidy.** Your inbox folders can now be sorted at set times, so files stay where they are while you're using them.

1. Turn it on under **Settings › Scheduled tidy**: pick the days and one or more times (`18:00`, or `9 am, 6:30 pm`). It's off until you turn it on, and it asks first because it also sorts files that are already there.
2. It follows auto-tidy's rules: files still being written are left alone, so are files open in another program (tried again at the next tidy), and files you put back with undo stay put. Every batch shows up in Activity with **Undo**, and you get the usual notification.
3. **Missed a time?** If the PC was off or asleep, or the app was closed, it tidies once when it's next able, however many times were missed. Turn *tidy when it's next on* off to skip missed times instead. After signing in it waits a minute, so sign-in stays quick.
4. **With auto-tidy on**, a schedule has little left to do, so saving one offers to turn auto-tidy off and sort only at your times. You can keep both.
5. A tidy that comes due during another task, or while auto-tidy is paused, waits until that's over. Changing the schedule starts it from now, so it never counts as a missed tidy.
6. **Tidy now** beside the schedule sorts your inbox folders once. The section says when the next tidy is and what the last one did, and warns you if the app won't be running at those times.
7. The tray menu has **Scheduled tidy…**, and *Tidy inboxes now* runs one straight away. The tray's tooltip, the sidebar (while auto-tidy is off) and the About health check show the next tidy.
8. In the settings file it's `"schedule": {"enabled": true, "days": ["mon", "fri"], "times": ["18:00"], "catch_up": true}`.

## 2.1.1 — 8 Nov 2026

1. **Batch details** (double-click a batch in Activity) has a **Copy** button beside each path. It copies the file's full path, name included, and says *Copied* for a moment. For a file that has gone to the Recycle Bin or Google Drive, it copies where the file was on this PC.

## 2.1.0 — 7 Nov 2026

A much bigger Storage page: deep clean, smarter duplicates, space alerts and suggestions, and Google Drive. It's no longer marked beta.

### Suggestions
1. A new first tab, **Suggestions**, lists what would free the most space, biggest win first, each with one button: empty the Recycle Bin, clear junk, review duplicate copies, copied folders or similar photos, clear old downloads, move big files to Google Drive, open Windows' own clean-up for `Windows.old`, or turn on Storage Sense. It works before any drive scan.
2. A drive that is low on space, or filling up fast, is shown at the top in amber, and the sidebar shows a badge on Storage.
3. The Overview shows how fast free space is changing, from a daily sample kept for six months: "1.2 GB less free each day lately — full in about 40 days".

### Deep clean
4. A new **Clean up** tab measures, in a few seconds, temporary files, Windows' temporary folder, crash reports and error reports, the caches of Chrome, Edge, Firefox, Brave, Vivaldi and Opera, the caches of Discord, Slack, Teams and VS Code, developer package caches (pip, npm, Yarn, NuGet, Go), unfinished downloads, old installers in Downloads, empty folders in your library and Downloads, and the Recycle Bin. Tick what to clear and press *Clean*.
5. Temporary files and caches are deleted, since apps make them again; unfinished downloads and old installers go to the Recycle Bin; the Recycle Bin is only emptied when you tick it, and it is never pre-ticked. Empty folders free no space, so they aren't pre-ticked either; when you clear them, the confirmation names them and Activity lists each one.
6. Left alone, always: anything touched in the last 3 days, read-only and system files, a temporary folder any program still has a file open in (the whole folder, not just that file), anything reached through a link, and a browser's or app's cache while it is running ("Close Edge first"). Junk folders that hold, or sit inside, your own folders are refused.
7. Each clean-up is one entry in Activity ("Cleaned up · 1.2 GB"). Ctrl+Z after one explains that caches can't be put back, instead of undoing an older sort.

### Smarter duplicates
8. **Copied folders**: whole folders that hold exactly the same files (a photo folder copied to the Desktop, an archive unpacked twice) are found and cleared as one. Only the top folder is offered, and its files aren't listed a second time. Before a folder goes, every file in it is compared with the copy that stays.
9. **Similar photos**: pictures that look the same but aren't identical (resized, re-saved, WhatsApp copies, bursts) are grouped, and the biggest, sharpest one is kept. A preview shows the kept photo beside the one selected, with their sizes in pixels. Before one goes, both are looked at again.
10. The Duplicates tab switches between *Exact copies*, *Copied folders* and *Similar photos*, each with its count.
11. Scans remember what they worked out (file fingerprints and photo hashes, in `storage-cache.sqlite3` beside the history log), so the next scan only reads files that changed. The copied-folder check takes the biggest savings first and stops after 45 seconds; the next scan carries on.
12. The smallest file compared for duplicates is now a setting (1 MB by default).

### Alerts and the weekly check
13. A Windows notification says when a drive is running low (under 10 % free by default, between 5 and 25 GB whatever the percentage), at most once a day, or every few hours when it is almost full. With the window open it's a toast with *Free up space*.
14. Once a week the app measures junk in the background and says when there's more than 1 GB to clear. Nothing is cleared without you.
15. Optional, off by default: **clear temporary files and crash reports by itself once a week** (only those two kinds, by the same rules).
16. The tray menu has **Free up space…**, and its tooltip says when a drive is running low.

### Google Drive
17. Move big files you rarely use to **Google Drive** from the new *Google Drive* tab, or with *Move to Google Drive* on Big files and Old files. Each file is uploaded (resumably, so a dropped connection carries on), Google's checksum is checked against it, and only then does the copy on this PC go to the Recycle Bin. A file that changed while uploading, is open elsewhere or doesn't fit in your Drive stays.
18. The tab suggests big files you haven't changed for six months, lists everything already moved, and has *Open in Drive* and **Bring back**, which downloads a file to where it was (beside it if that name is taken), checking it again.
19. Two ways to connect: **Google Drive for desktop** in Stream mode (nothing to set up), or **directly** with your own free Google Cloud OAuth client (README › Google Drive setup). Only the `drive.file` permission is asked for, so the app sees just the files it puts there. The sign-in is encrypted for your Windows account, never stored in the settings file. *Disconnect* revokes it.
20. Files go into a *Smart File Organizer* folder in My Drive, in the same folders they came from. Find (`Ctrl+K`) knows which files are in Google Drive and opens them there; Activity lists each move ("In Google Drive · 2.3 GB").

### Also
21. **Exclude folders**: right-click a folder on the Overview, or any file's row, to never offer files from that folder for clearing or moving. Manage the list under Settings › Storage.
22. A new Settings › Storage section: alerts and their threshold, the weekly check and clean, similar photos, copied folders, the smallest duplicate size, excluded folders and Google Drive.
23. `storage` on the command line reports free space, junk and suggestions read-only; `storage --scan` adds duplicates, copied folders, similar photos and big files.
24. The About health check reports low-space warnings, alerts, the weekly check and Google Drive.
25. Google Drive for desktop's virtual drive is never scanned as a drive (reading it would download every file).
26. Fixed: the remembered list of drives to scan, like every other saved list but recent folders, was cut to 8 entries.

## 2.0.1 — 5 Nov 2026

Production hardening. Where files are sorted to doesn't change; what happens when something is in the way does.

### Safer moves and undo
1. A file **open in another program** (Word, Excel, Acrobat) is left where it is until it's closed, and nothing else moves because of it: a newer version that's open no longer shuffles the older one aside and back. Auto-tidy tries it again on the next round, then after longer and longer waits (up to 30 minutes) instead of every 15 seconds.
2. **Undo carries on** when one file is open elsewhere: the rest go back, that one is named, and undoing the batch again later puts it back. It no longer leaves a stray copy in the inbox or stops half-way.
3. **Undo never brings back the wrong file.** If a newer file has taken a sorted file's place since (the first was cleared on the Storage page or deleted), undoing the old batch leaves the newer one alone and says so. An undo that fails half-way can no longer swap a file with its older version.
4. **Files you put back stay put.** Auto-tidy leaves a file you put back with undo alone, after the app restarts too, until the file changes.
5. **Read-only files** moved to another drive no longer leave a copy behind on every try. They are moved once and stay read-only.
6. **One odd file no longer stops auto-tidy.** A photo with a damaged header, or a file dated before 1970, used to make every round fail, so nothing in any inbox was sorted. Now that file stays where it is, the status line and the app log name it, and everything else is sorted. Previews say how many files were left out.
7. File names that Windows allows but UTF-8 can't hold keep their undo record.
8. **Merging look-alike folders** never follows a folder junction or link inside them, so files kept elsewhere on disk are never pulled into your library. Recursive scans skip links too. OneDrive folders are walked as before.
9. The app and the command line can write the history at the same moment without losing a record.
10. If the history can't be written right after an older version stepped aside, both files go back where they were instead of leaving the plain name empty.
11. Find keeps track of a file that took the place of one that went missing.

### When something goes wrong
12. An **app log** records start-up, every auto-tidy batch, files that were busy and will be retried, and any unexpected error with its details: `%LOCALAPPDATA%\Smart File Organizer\logs\app.log`. It rolls over at 1 MB and keeps three older logs. *About › App log* opens the folder.
13. Errors that used to vanish silently, because the windowed app has no console, are now written there: a button or timer that fails, a background thread that crashes, and hard crashes (`crash.log`, beside it).
14. A button or timer that fails no longer stops the app's background loop. Auto-tidy results, the tray menu and *Tidy with Smart File Organizer* from Explorer keep working, and the status line says once where the details are.

### Damaged files
15. A settings file saved by Notepad or PowerShell with a byte-order mark at the start is read normally instead of being treated as damaged.
16. A **settings file that can't be read** no longer stops the app from opening. The last good copy (`config.json.bak`) is put back, or the defaults if there isn't one, keeping your history file. The damaged file is kept as `config.broken-<time>.json`, and the app tells you what happened.
17. A **half-written line** at the end of the history log, left by a crash or power cut, no longer swallows the next record. A damaged line is skipped instead of hiding the whole history.

### Releases
18. The build runs the full test suite first and refuses to build a release when a test fails.
19. Before packaging, the build starts the finished app in a self-check mode that loads every module, the bundled assets and Tcl/Tk, so a packaging mistake fails the build instead of your first launch.
20. Each installer comes with a `.sha256` checksum file.
21. The installer names its publisher, links to the project's home, issues and releases pages, requires Windows 10 or later, and writes a setup log to `%TEMP%`.
22. Tests run on GitHub Actions (Windows, Python 3.12 and 3.14) for every push to `main` and every pull request.

## 2.0.0 — 5 Nov 2026

Five big upgrades.

### 1. Versions, not copies
1. Download or save a document again and the new one **takes the name**; the older one moves into an **Older versions** folder beside it, stamped with when it last changed (`Report (2026-09-30 13.08).docx`). No more `Report (1)`, `(2)`, `(3)`… An older file arriving after a newer one goes straight to Older versions.
2. One undo puts both back: the new file returns to the inbox and the old one gets its name back.
3. Applies to documents, PDFs, spreadsheets, slides, code and data. Photos, music, videos and generic names (`download.jpg`, `IMG_1234`) still get a number, because the same name there usually means a different picture.
4. The **Folders** page now also lists old **copy pile-ups** (`Menu.docx`, `Menu (1).docx`, `Menu (2).docx`…) and stacks them: the newest keeps the plain name, the rest go to Older versions, as one undoable batch. *Merge* is now *Tidy selected* / *Tidy all* and covers both.
5. Undoing an older batch follows a file to wherever it went since (Older versions, a merged folder) instead of moving whatever now has its old name.
6. Switch: Settings › Sorting (`on_name_clash`: `versions` or `number`). `copies` and `copies --stack` do the same from the command line.

### 2. Find anything (`Ctrl+K`)
7. A **Find** window searches every file the app has ever moved, by any name it has had, its category or folder, and shows where it is **now** — following it through later moves, merges, Older versions and undos.
8. Show it in its folder (`Enter`), open it (`Ctrl+Enter`) or **Put back** that one file where it was before the move.
9. Files that were moved or deleted outside the app, and files cleared to the Recycle Bin, are marked as such.
10. Open it from the *Find a file* capsule at the top of the sidebar, `Ctrl+K`, or the tray menu. `find <words>` does the same from the command line.

### 3. Teach it once
11. *Change category* has **Always sort files like this here**: the distinctive part of the name (`google services`, `luban workshop restaurant` — numbers, dates and `v2 final` left out) is saved as a rule for that category, optionally for that file type only. Next time it's sorted there without asking.
12. Right-click a row › **Always sort files like this…** opens the same choice straight away. Learned rules show up on the Rules page like any other.

### 4. Lives in the notification area
13. A **tray icon**: click it to open the app; right-click to find a file, tidy the inboxes now, switch auto-tidy, **pause auto-tidy for an hour** or quit. The tooltip says what auto-tidy last did.
14. Closing the window keeps the app — and auto-tidy — running in the notification area (switch under Settings › App). *Close app* in the sidebar and *Quit* in the tray close it for real.
15. Started at sign-in, the app now waits in the notification area instead of the taskbar.
16. A paused auto-tidy comes back on by itself; clicking the sidebar pill resumes it straight away.

### 5. Smart names
17. With Gemini on, files whose names say nothing — screenshots, `IMG_1234`, `download (3).jpg`, `Document1.docx`, number-only names — get a short description of what they show: `Screenshot 2026-11-04 191104 - API usage quotas.png`, `Red sports car.jpg`. Names with a date or counter keep it in front. Undo restores the original name, and Find knows both.
18. Switch: Settings › Gemini (`gemini.describe_generic_names`).

### Also
19. Notifications no longer pause the window while Windows shows them.
20. The sidebar keeps the find capsule on windows down to about 580 px tall, using shorter rows first.
21. Insights don't count an older version stepping aside as a newly organized file.
22. The About health check reports versions, copy pile-ups, smart names and the tray.

## 1.4.0 — 4 Nov 2026

### Storage manager (beta)
1. A new **Storage** page, marked *beta* in the sidebar, shows where your disk space goes. Press *Scan drives* (or `F5` on the page); *Drives…* picks which fixed drives to read, and the choice is remembered.
2. **Overview**: a usage meter for each drive, with how much the Recycle Bin and Windows itself take, beside a folder tree sorted by size that opens level by level.
3. **Biggest files**: the largest files on the scanned drives, with when they last changed and where they are.
4. **Duplicates**: files with identical content, grouped. The copy in your sorted library (or the plainest, oldest one) is marked *keep*; *Keep this* picks another. *Recycle extras* and *Recycle all* clear the other copies and never the last one.
5. **Old downloads**: files in your inbox folders, including Downloads' subfolders, that haven't been touched for 3, 6, 12 or 24 months.
6. Number tiles show free space, the space duplicate copies take, big files and old downloads.

### Safe clean-up
7. Cleared files go to the **Windows Recycle Bin**, never straight to deletion, after a confirmation that lists them, their total size and anything that syncs to OneDrive. If the bin is off for a drive or a file is too big for it, that file stays put.
8. Each file is checked again just before it goes: unchanged since the scan, and for duplicates the kept copy is still there and still identical.
9. Windows, program and app folders, everything inside a project (`.git`, `node_modules`, virtual environments and similar), hidden and system files, links and online-only OneDrive files are shown but never offered.
10. Each clean-up is logged and listed in **Activity** as *In Recycle Bin*. Its undo explains how to restore from the Recycle Bin and opens it; `Ctrl+Z` does the same instead of quietly undoing an older sort.
11. Scans are read-only and run in the background, so sorting, auto-tidy and the rest of the app keep working; `Esc` or *Stop* ends a scan.

### Also
12. Sizes go up to TB.
13. The sidebar fits eight pages and switches to shorter rows on short windows; `Ctrl+1`–`Ctrl+8` reach them.

## 1.3.0 — 4 Nov 2026

### A new look
1. A fresh palette in light and dark: cool lavender-white or deep indigo, with violet as the one accent colour and teal for *Organize*.
2. The sidebar is frosted glass over a soft colour wash. The selected page sits on a glass pill, and the wash drifts slowly while the window is in front.
3. Panels have rounded corners, a soft shadow and a bright top edge; buttons are pills, fields are rounded and light up when you type in them.
4. On/off settings are switches, check boxes and radio buttons are redrawn, and scroll bars are slim capsules.
5. Number tiles with a coloured icon and glow replace the flat stat strips on Sort plan, Folders and Insights.
6. New type: Segoe UI Variable for text and headings, Bahnschrift for numbers and small labels, Cascadia Mono for file paths. Icons come from Segoe Fluent Icons, with the older symbols as a fallback.
7. The Windows title bar takes the theme's colours, and so do the dialogs' title bars.
8. A redrawn folder mascot and a new app icon.

### Motion
9. Pages slide in, the sidebar pill glides to the page you pick, and hovered pages nudge.
10. Tile numbers count up to their new value; chart bars grow in.
11. Messages float up from the bottom of the window and fade away; tooltips fade in with rounded corners.
12. Files you just organized glow green in the plan, then settle.
13. The progress bar sweeps while a scan runs and fills smoothly once the total is known.
14. The auto-tidy dot pulses while auto-tidy is on; switching theme fades between the two.
15. Animations follow Windows' *Animation effects* setting and can be switched off under Settings › App. Background motion pauses whenever the window is minimized or another window is in front, so a minimized app sorting files all day uses no extra power.

### Fixes
16. Empty tables explain themselves with an icon, a short title and a hint.
17. Leftover timers no longer fire after the window closes.
18. Signing out of Windows or installing an update no longer stalls on the *Close and stop auto-tidy?* question: the app saves its state, keeps auto-tidy on for next time, and closes.

## 1.2.0 — 3 Nov 2026

### One folder per topic
1. Before Gemini's subfolder becomes a new folder, the sorter looks for an existing folder that means the same thing and files it there instead. Singular/plural, case, punctuation, spacing, filler words and one-letter typos in longer names count as the same folder; different topics (`Contract` / `Contact`) stay apart.
2. When several twins already exist, new files go to the fullest one, so split topics drift back together.
3. Gemini is shown the subfolders that already exist in each category and asked to reuse a fitting name.
4. One preview never plans two twins side by side.
5. The *Why* text says whether a file goes to an existing folder or a new one.
6. On by default; switch it off in Settings › Gemini (`gemini.reuse_similar_folders`).

### Folders page
7. A new **Folders** page lists look-alike folders in your sorted locations, grouped with the fullest one marked *keep*.
8. **Keep this name** picks a different survivor; the choice is remembered across rescans.
9. **Merge selected** / **Merge all** fold the twins into the kept folder as one batch you can undo from Activity. Inner folders are kept, clashing names get a number and only folders left empty are removed.
10. A count on the sidebar shows how many groups are waiting.
11. `folders` and `folders --merge` do the same from the command line.

### Look and feel
12. Sort plan rows that would create a folder show `(new)` next to the destination, and the status line counts new folders.
13. The auto-tidy pill turns green while auto-tidy is on.
14. The About health check reports folder reuse and any look-alike folders.
15. `Ctrl+1`–`Ctrl+7` reach the seven pages.

## 1.1.0 — 31 Oct 2026

### Look and feel
1. Sidebar navigation with six pages: Sort plan, Activity, Insights, Rules, Settings and About.
2. Light and dark themes (sidebar button, Settings or `Ctrl+T`), remembered between runs.
3. Crisp text on high-DPI screens: the app is DPI aware and scales its layout to match.
4. The window fits the usable screen area (above the taskbar) and remembers its size, position and maximized state.
5. Reopens on the page you last used.
6. Tooltips on buttons and fields.
7. Keyboard shortcuts: `F5`/`Ctrl+P` preview, `Ctrl+Enter` organize, `Ctrl+Z` undo, `Ctrl+F` search, `Ctrl+E` export, `Ctrl+O` choose folder, `Ctrl+1`–`Ctrl+6` pages, `Delete`, `Esc`.
8. A keyboard shortcuts window (`F1`).
9. In-window banners with **Undo**, **Open folder** and **Show file** actions.
10. First-run welcome tips, dismissible and available again from About.
11. Check boxes and radio buttons drawn for both themes.
12. Version shown in the sidebar and on About.
13. Faster start-up (about 4.4 s → 1.5 s on this PC) by avoiding slow symbol-font lookups.

### Sort plan
14. Quick-pick buttons for all inboxes, each inbox folder and recent folders.
15. Recently previewed folders are remembered in the folder box.
16. A typed folder is checked before scanning.
17. A collapsible Filters panel that shows how many filters are active, with Reset.
18. The "Older than" filter takes seconds, minutes, hours or days.
19. Real progress while scanning and moving ("Looking at report.pdf (12 of 40)").
20. Cancel a scan with the Cancel button or `Esc`.
21. Live search across file name, category, destination and reason.
22. Category filter.
23. View filter: still to organize, needs a look (low confidence), duplicates, large files.
24. Sort by any column (▲/▼), remembered.
25. Size and Modified columns.
26. A shorter "Goes to" column, shown relative to your user folder.
27. Row colours for low confidence, duplicates, moved and failed rows.
28. A details strip with the full paths, reason, recognizer and confidence (totals for several rows).
29. A Select menu: all, none, invert, high confidence only, same category.
30. A right-click menu: open file, show in Explorer, open destination, change category, select the category, remove from plan, copy paths, never sort this type or name.
31. Change the category of one or many rows before organizing.
32. Remove rows from the plan (`Delete`); those files stay put.
33. "Never sort .xyz files" and "Never sort this file name" update the ignore lists safely.
34. A **Size selected** card, and the Organize button shows how many files it will move.
35. The confirmation lists the file count, total size, categories and number of folders.
36. Organizing keeps the rest of the plan: moved rows get a ✓ and you can carry on.
37. Files that can't be moved (open in another app) are flagged on their row; the rest of the batch still moves.
38. Export the plan to CSV.
39. Clear empty states for "no plan yet", "nothing to move" and "no rows match".

### Activity
40. Local times with "5 h ago".
41. A status for every batch: Kept, Undone or Partly undone.
42. Undo any batch, not just the latest.
43. A batch window listing every file, with Show file, Open folder and Undo.
44. Search the history.
45. Export the complete move history to CSV.
46. Every batch is listed (previously the latest 12).

### Insights
47. All-time totals: files organized, batches, files put back, favourite category.
48. A top-categories chart.
49. A last-six-months chart.
50. A "how files were recognized" chart (rules, Gemini, file type).
51. The busiest destination folders, each one click away.

### Rules
52. A table of your custom rules.
53. Add, edit and delete rules, with checks on the destination, keywords and priority.
54. Try a file: see where it would go and why without moving it, then preview its folder.
55. A destination-roots table showing which folders exist; double-click to open.

### Settings
56. Add and remove inbox folders.
57. Choose the library folder.
58. The duplicate policy in plain words.
59. A review threshold slider and the review folder.
60. Defaults for subfolders, hidden files and removing empty folders after organizing.
61. Timing: how long to wait before sorting new files, and the auto-tidy interval.
62. Edit the ignored file types and name patterns.
63. Notification on/off and the number of files listed.
64. Gemini options, plus whether an API key is present.
65. Validated saving with a `config.json.bak` backup, an unsaved-changes indicator and Revert.
66. **Auto-tidy**: sorts new inbox files while the app is open, with a sidebar status and countdown.
67. **Open at sign-in** (minimized), for all-day auto-tidy.

### About
68. Where your settings, history, app data and error log live, each with an Open button.
69. A health check for settings, inbox folders, Gemini, notifications, auto-tidy and sign-in.

### Windows integration
70. Single instance: launching again brings the open window forward.
71. **Tidy with Smart File Organizer** on the right-click menu of folders and folder backgrounds.
72. `--folder PATH` and `--background` launch options.
73. Installer 1.1.0: version details on the exe, stale files cleared on upgrade, and the sign-in entry removed on uninstall.

### Engine and command line
74. A failed move no longer stops the batch, and a half-finished cross-drive copy is cleaned up.
75. Progress and cancellation hooks for planning and moving.
76. Undo by batch id, per-batch file records and undone counts in history.
77. Optional clean-up of empty folders after a recursive organize.
78. New commands and flags: `stats`, `undo --batch`, `scan --cleanup-empty`, `--version`, plus local times and status in `history`.
79. Fixed: adding an ignored type no longer drops the built-in partial-download ignores.
80. Fixed: auto-tidy retries files that were put back after a failed round.
