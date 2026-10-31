# Changelog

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
