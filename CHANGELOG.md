# Changelog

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
