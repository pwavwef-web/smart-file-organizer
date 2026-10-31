"""Modal and side windows used by the desktop app."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from .destinations import validate_template
from .formatting import format_local_time
from .ui_theme import FONT


SHORTCUTS: tuple[tuple[str, str], ...] = (
    ("F5  or  Ctrl+P", "Preview the chosen folder"),
    ("Ctrl+Enter", "Organize the selected files"),
    ("Ctrl+Z", "Undo the last batch"),
    ("Ctrl+F", "Search the plan"),
    ("Ctrl+A", "Select every visible row"),
    ("Delete", "Remove selected rows from the plan"),
    ("Ctrl+E", "Export the plan to CSV"),
    ("Ctrl+O", "Choose a folder"),
    ("Ctrl+1 … Ctrl+6", "Plan · Activity · Insights · Rules · Settings · About"),
    ("Ctrl+T", "Switch light / dark theme"),
    ("Esc", "Cancel a scan, or clear the search"),
    ("F1", "Show these shortcuts"),
)


class Dialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, title: str, colors: dict[str, str], *, modal: bool = True) -> None:
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        self.colors = colors
        self.configure(background=colors["card"])
        self.transient(parent.winfo_toplevel())
        self.resizable(True, True)
        self.result: Any = None
        self.body = ttk.Frame(self, style="Card.TFrame", padding=18)
        self.body.pack(fill="both", expand=True)
        self.bind("<Escape>", lambda event: self.cancel())
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.modal = modal
        self.scale = max(1.0, self.winfo_fpixels("1i") / 96)

    def present(self, width: int, height: int) -> None:
        scale = max(1.0, self.winfo_fpixels("1i") / 96)
        width, height = int(width * scale), int(height * scale)
        parent = self.master.winfo_toplevel()
        parent.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 3)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.deiconify()
        self.lift()
        self.focus_force()
        if self.modal:
            self.grab_set()
            self.wait_window(self)

    def cancel(self) -> None:
        self.result = None
        self.destroy()


class RuleDialog(Dialog):
    """Create or edit one custom sorting rule."""

    def __init__(self, parent: tk.Misc, colors: dict[str, str], *, rule: dict[str, Any] | None,
                 root_tokens: set[str], default_root: str, taken_names: set[str]) -> None:
        super().__init__(parent, "Edit rule" if rule else "New rule", colors)
        self.root_tokens = root_tokens
        self.default_root = default_root
        self.taken = {name.casefold() for name in taken_names}
        rule = rule or {}
        self.name_var = tk.StringVar(value=str(rule.get("name", "")))
        self.destination_var = tk.StringVar(value=str(rule.get("destination", "{Documents}\\")))
        self.keywords_var = tk.StringVar(value=", ".join(rule.get("keywords", [])))
        self.extensions_var = tk.StringVar(value=", ".join(rule.get("extensions", [])))
        self.priority_var = tk.StringVar(value=str(rule.get("priority", 50)))
        body = self.body
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text="A rule files matching files somewhere specific.", style="Section.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        rows = (
            ("Name", self.name_var, "Shown as the category, e.g. Bank statements"),
            ("Destination", self.destination_var,
             "Start with a root such as {Documents}, {Pictures}, {Library}. You can add {yyyy}, {mm}, {ext}."),
            ("Keywords", self.keywords_var, "Comma separated. Matched in the file name and the text inside."),
            ("Only file types", self.extensions_var, "Optional, e.g. pdf, docx. Leave blank for any type."),
            ("Priority", self.priority_var, "Higher numbers are checked first (0–1000)."),
        )
        first: ttk.Entry | None = None
        for index, (label, variable, hint) in enumerate(rows, start=1):
            ttk.Label(body, text=label, style="Card.TLabel").grid(row=index * 2 - 1, column=0, sticky="w", padx=(0, 12), pady=(6, 0))
            entry = ttk.Entry(body, textvariable=variable)
            entry.grid(row=index * 2 - 1, column=1, sticky="ew", pady=(6, 0))
            ttk.Label(body, text=hint, style="CardSmall.TLabel", wraplength=int(400 * self.scale)).grid(row=index * 2, column=1, sticky="w")
            first = first or entry
        roots = ", ".join("{" + name + "}" for name in sorted(root_tokens))
        ttk.Label(body, text=f"Roots you can use: {roots}", style="CardSmall.TLabel", wraplength=int(500 * self.scale)).grid(
            row=12, column=0, columnspan=2, sticky="w", pady=(10, 0))
        buttons = ttk.Frame(body, style="Card.TFrame")
        buttons.grid(row=13, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="Save rule", style="Primary.TButton", command=self.save).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda event: self.save())
        if first is not None:
            first.focus_set()
        self.present(580, 520)

    def save(self) -> None:
        name = self.name_var.get().strip()
        if not name:
            messagebox.showerror("Rule", "Give the rule a name.", parent=self)
            return
        if name.casefold() in self.taken:
            messagebox.showerror("Rule", f"A rule called {name} already exists.", parent=self)
            return
        destination = self.destination_var.get().strip()
        try:
            validate_template(destination, root_tokens=self.root_tokens, default_root=self.default_root)
            priority = int(self.priority_var.get().strip() or "50")
            if not 0 <= priority <= 1000:
                raise ValueError("Priority must be between 0 and 1000")
        except ValueError as exc:
            messagebox.showerror("Rule", str(exc), parent=self)
            return
        keywords = [item.strip() for item in self.keywords_var.get().split(",") if item.strip()]
        if not keywords:
            messagebox.showerror("Rule", "Add at least one keyword so the rule can match files.", parent=self)
            return
        extensions = [item.strip() for item in self.extensions_var.get().split(",") if item.strip()]
        self.result = {"name": name, "destination": destination, "keywords": keywords,
                       "extensions": extensions, "priority": priority}
        self.destroy()


class CategoryDialog(Dialog):
    """Pick a different category for one or more planned files."""

    def __init__(self, parent: tk.Misc, colors: dict[str, str], *, categories: list[str], current: str, count: int) -> None:
        super().__init__(parent, "Change category", colors)
        noun = "file" if count == 1 else f"{count} files"
        ttk.Label(self.body, text=f"Where should this {noun} go?", style="Section.TLabel").pack(anchor="w")
        ttk.Label(self.body, text="The destination follows that category's rule.", style="CardMuted.TLabel").pack(
            anchor="w", pady=(2, 10))
        frame = ttk.Frame(self.body, style="Card.TFrame")
        frame.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(frame, activestyle="none", borderwidth=0, highlightthickness=1, font=(FONT, 10),
                                  background=colors["field"], foreground=colors["ink"],
                                  selectbackground=colors["selected"], selectforeground=colors["selected_ink"],
                                  highlightbackground=colors["border"], highlightcolor=colors["accent"])
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.categories = categories
        for name in categories:
            self.listbox.insert(tk.END, name)
        if current in categories:
            index = categories.index(current)
            self.listbox.selection_set(index)
            self.listbox.see(index)
        self.listbox.bind("<Double-1>", lambda event: self.save())
        buttons = ttk.Frame(self.body, style="Card.TFrame")
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="Use category", style="Primary.TButton", command=self.save).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda event: self.save())
        self.listbox.focus_set()
        self.present(360, 460)

    def save(self) -> None:
        selection = self.listbox.curselection()
        if selection:
            self.result = self.categories[selection[0]]
        self.destroy()


class BatchDialog(Dialog):
    """Every file in one past batch, with shortcuts to find or restore them."""

    def __init__(self, parent: tk.Misc, colors: dict[str, str], *, batch: dict[str, Any],
                 records: list[dict[str, Any]], on_open: Callable[[Path], None],
                 on_reveal: Callable[[Path], None], on_undo: Callable[[str], None]) -> None:
        super().__init__(parent, "Batch details", colors, modal=False)
        self.records = records
        self.on_open = on_open
        self.on_reveal = on_reveal
        batch_id = str(batch.get("batch_id", ""))
        kept = sum(1 for record in records if not record.get("undone"))
        ttk.Label(self.body, text=f"{len(records)} file(s) · {format_local_time(batch.get('timestamp', ''))}",
                  style="Section.TLabel").pack(anchor="w")
        ttk.Label(self.body, text=f"Batch {batch_id}", style="CardSmall.TLabel").pack(anchor="w", pady=(2, 10))
        frame = ttk.Frame(self.body, style="Card.TFrame")
        frame.pack(fill="both", expand=True)
        columns = ("file", "category", "folder", "state")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        for column, title, width in (("file", "File", 220), ("category", "Category", 110),
                                     ("folder", "Now in", 330), ("state", "State", 80)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=int(width * self.scale), minwidth=60, stretch=column == "folder")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for index, record in enumerate(records):
            undone = bool(record.get("undone"))
            where = Path(str(record.get("source" if undone else "destination", "")))
            self.tree.insert("", tk.END, iid=str(index), values=(
                Path(str(record.get("source", ""))).name, record.get("category", ""), str(where.parent),
                "Restored" if undone else "Sorted"))
        self.tree.bind("<Double-1>", lambda event: self._reveal())
        buttons = ttk.Frame(self.body, style="Card.TFrame")
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Close", command=self.cancel).pack(side="right")
        undo = ttk.Button(buttons, text="Undo this batch", command=lambda: (self.destroy(), on_undo(batch_id)))
        undo.pack(side="right", padx=(0, 8))
        if kept == 0:
            undo.state(["disabled"])
        ttk.Button(buttons, text="Show file", command=self._reveal).pack(side="left")
        ttk.Button(buttons, text="Open folder", command=self._open).pack(side="left", padx=(8, 0))
        self.present(820, 480)

    def _current(self) -> Path | None:
        selection = self.tree.selection()
        if not selection:
            return None
        record = self.records[int(selection[0])]
        return Path(str(record.get("source" if record.get("undone") else "destination", "")))

    def _reveal(self) -> None:
        path = self._current()
        if path is not None:
            self.on_reveal(path)

    def _open(self) -> None:
        path = self._current()
        if path is not None:
            self.on_open(path.parent)


class ShortcutsDialog(Dialog):
    def __init__(self, parent: tk.Misc, colors: dict[str, str]) -> None:
        super().__init__(parent, "Keyboard shortcuts", colors, modal=False)
        ttk.Label(self.body, text="Keyboard shortcuts", style="Section.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        for index, (keys, action) in enumerate(SHORTCUTS, start=1):
            ttk.Label(self.body, text=keys, style="Card.TLabel", font=(FONT, 10, "bold")).grid(
                row=index, column=0, sticky="w", padx=(0, 24), pady=3)
            ttk.Label(self.body, text=action, style="CardMuted.TLabel").grid(row=index, column=1, sticky="w", pady=3)
        ttk.Button(self.body, text="Close", command=self.cancel).grid(
            row=len(SHORTCUTS) + 1, column=1, sticky="e", pady=(14, 0))
        self.present(520, 500)
