---
title: "Smart File Organizer Gets a Desktop UI"
date: 2026-08-28
description: "A safer, more approachable way to preview, move, review, and undo file organization on Windows."
tags:
  - python
  - windows
  - productivity
  - desktop-app
---

# Smart File Organizer Gets a Desktop UI

Smart File Organizer began with a simple promise: your files should be easier to manage without giving up control of where they go. Today, the project takes a big step toward making that promise accessible to more people with a new Windows desktop interface and notifications that can take you straight to your sorted files.

![The Smart File Organizer process](../smart-file-organizer-process.png)

The command line is still there for repeatable scans and always-on automation. The new interface sits on top of the same organizer, classification rules, duplicate handling, history, and undo system. That means there is one sorting engine and two ways to use it—not a simplified desktop version with different behavior.

## Preview first, move second

The most important part of the new interface is not that it has buttons. It is that the safety model is visible.

Choose a configured inbox or browse to a folder, then select **Preview**. The app scans the files and shows a table containing the proposed action, category, confidence, destination, classifier, reason, and any special note. Nothing moves during this step.

From there, you can review the plan, select only the rows you want, and choose **Move selected**. The app asks for confirmation before applying the batch. This keeps the project’s original preview-first approach intact while making every decision easier to inspect.

The interface also exposes useful filters for larger folders:

- Limit a scan to selected extensions, such as `pdf, jpg`.
- Focus on one or more categories.
- Ignore very recent files by setting a minimum age.
- Cap the number of files included in a preview.
- Include subfolders with the recursive option.

These controls are especially useful when trying the organizer on a real Downloads folder for the first time. You can start with a small, narrow preview instead of asking the app to process everything at once.

## History and undo are part of the main workflow

Automation is only useful when it is reversible.

The desktop interface includes recent batch history alongside the preview. Each entry shows when a batch ran, how many files it handled, and the categories involved. If a batch does not look right after it has been applied, **Undo last batch** restores its files.

The underlying organizer still avoids destructive shortcuts: it does not delete files, it never overwrites an existing file, and it records applied moves. Identical files follow the configured duplicate policy, while files already in the correct destination are skipped to prevent churn.

## Notifications now lead somewhere useful

Windows notifications already summarized completed sorting batches. Today’s update makes them interactive.

After files move, you can click the notification—or its **Open folder** button—to open the destination in File Explorer. For batches that span several destinations, the notification opens the folder used by the first listed file.

There is also a compatibility fallback. If Windows cannot show the modern interactive notification, Smart File Organizer attempts to display the older informational version instead. Notifications remain best-effort, so a notification problem never blocks sorting.

## One engine, local rules first

The desktop experience does not change how classification works. Smart File Organizer still starts with explicit local rules and familiar file information. Optional Gemini support is consulted only when local matching is inconclusive and only according to the privacy controls in the configuration.

Destinations resolve through Windows known folders, so `{Pictures}`, `{Videos}`, `{Music}`, and `{Documents}` point to their real system locations even when those folders have been moved to another drive. Date and format tokens can then build useful subfolders—for example, placing photos under a year and month based on EXIF capture time when available.

That combination is the heart of the project: predictable rules for common files, optional content-aware help for ambiguous ones, and a review step before anything changes.

## Try the desktop interface

From PowerShell in the project folder, open the app with:

```powershell
.\ui.ps1
```

You can also launch it through the Python module:

```powershell
python -m smart_sorter ui
```

For a safe first run, use the bundled sample configuration and sample inbox. Preview the plan, inspect the destinations, and apply only the rows you want. If you prefer the command line, the existing preview, apply, watch, history, and undo commands continue to work as before.

## Why this update matters

A file organizer should reduce mental overhead, not replace it with uncertainty. The new desktop interface makes Smart File Organizer’s decisions easier to see, easier to narrow, and easier to reverse. Clickable notifications then close the loop by taking you directly to the result.

There is plenty left to refine, but today’s update turns the project into something you can comfortably leave open beside File Explorer: preview a folder, approve a batch, confirm where it landed, and get back to work.
