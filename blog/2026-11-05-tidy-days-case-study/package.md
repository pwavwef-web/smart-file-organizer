# Tidy Days case study: Blogger package

For The Pwavwe Papers (blogs.pwavwe.com). Paste the contents of [post.html](post.html) into Blogger's **HTML view**.

## Post fields

**Post title**
Tidy Days: Building a File Organizer That Sorted 1,332 of My Files

**SEO title** (57 characters)
Tidy Days: How I Built a Windows App That Tidies My Files

**Search description** (138 characters)
A case study of Tidy Days, a Windows app I built in 89 days that previews every move, sorted 1,332 of my files and needed only 32 put back.

**Custom permalink**
tidy-days-case-study

**Labels** (all already used on the blog)
Building in Public, Software Development, Technology, AI

**Excerpt / social preview**
My Downloads, Desktop and Screenshots folders never emptied, so I built an app that empties them for me. In 89 days it went from a script to a tray app and sorted 1,332 files. Here's what it took, and what the numbers say.

## Images

| Image | How it is included | Fallback |
| --- | --- | --- |
| Original pipeline diagram (hero) | Hosted on GitHub: `raw.githubusercontent.com/.../main/smart-file-organizer-process.png` | Already on `main`, so nothing to upload |
| "How a file moves through Tidy Days" diagram | Inline SVG in the HTML; it picks up the blog's light and dark colours | `images/tidy-days-how-it-works.png` |
| "Files moved per week" chart | Inline SVG in the HTML; it picks up the blog's light and dark colours | `images/tidy-days-files-per-week.png` |

Stay in HTML view while editing. If Compose view strips the inline SVG, delete that `<svg>…</svg>` block and insert the matching fallback PNG with Blogger's image button.

## Before you publish

- [ ] **Push 2.0.0 to GitHub.** The post links to the repository, but `main` only goes up to the August version (`5b62647`). The 1.1.0 and 2.0.0 commits are only on the local `desktop-app-1.1.0` branch.
- [ ] Optional: attach `release/SmartFileOrganizer-Setup-2.0.0.exe` to a GitHub release so readers can install the app without building it. The post doesn't promise a download, so it stays accurate either way.
- [ ] Preview the post once in Blogger's light and dark themes.

## Where the numbers come from

- Moves, undos, batches, classifiers, weekly counts and Recycle Bin totals: the app's own move log, `.smart-sorter/history.jsonl`, 8 Aug to 5 Nov 2026. Totals only; no file names.
- Release dates and features: git history and `CHANGELOG.md`.
- Line, module and test counts: `smart_sorter/*.py` and `tests/*.py` at commit `9282a98`.
- Timings (start-up, redraws, scan and hashing): measurements from the development sessions.

The same case study, as an editable doc: https://claude.ai/artifact/JZHGo1ZYyPoWVapJr8B9cF
