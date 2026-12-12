"""Explorer's right-click menu for files: choosing, sorting, the registry and the COM drop server."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import unittest
import uuid
import winreg
from pathlib import Path
from unittest.mock import patch

from smart_sorter import cli, desktop, explorer
from smart_sorter.config import load_settings
from smart_sorter.models import Classification, PlannedMove
from smart_sorter.organizer import Organizer
from smart_sorter.ui import SmartSorterApp
from smart_sorter.winshell import take_handoff, write_handoff

PROJECT = Path(__file__).resolve().parent.parent


def write_config(base: Path, **extra: object) -> Path:
    config = base / "config.json"
    config.write_text(json.dumps({
        "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "history.jsonl",
        "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
        "minimum_age_seconds": 0, "gemini": {"enabled": False}, "notifications": {"enabled": False},
        "ignored_extensions": [".lnk", ".tmp"], "rules": [], **extra,
    }), encoding="utf-8")
    return config


class _Files(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        self.config = write_config(self.base, ignore_patterns=["*secret*"])
        self.settings = load_settings(self.config)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make(self, name: str, text: str = "hello", folder: Path | None = None) -> Path:
        path = (folder or self.inbox) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class GatherTests(_Files):
    def test_picked_files_folders_and_what_is_left_out(self) -> None:
        report = self.make("report.pdf")
        hidden = self.make(".hidden notes.txt")
        lock = self.make("~$budget.xlsx")
        shortcut = self.make("App.lnk")
        secret = self.make("my secret plan.txt")
        folder = self.base / "camera"
        photo = self.make("IMG_1.jpg", folder=folder)
        self.make("deeper.txt", folder=folder / "sub")
        missing = self.inbox / "gone.txt"

        selection = explorer.gather([report, report, hidden, lock, shortcut, secret, folder, missing],
                                    self.settings)

        self.assertEqual(selection.files, [report.resolve(), hidden.resolve(), photo.resolve()])
        reasons = {path.name: why for path, why in selection.left_out}
        self.assertEqual(set(reasons), {"~$budget.xlsx", "App.lnk", "my secret plan.txt", "gone.txt"})
        self.assertIn("lock file", reasons["~$budget.xlsx"])
        self.assertIn(".lnk files are never moved", reasons["App.lnk"])
        self.assertIn("ignore patterns", reasons["my secret plan.txt"])
        self.assertIn("no longer there", reasons["gone.txt"])


class SortSelectionTests(_Files):
    def test_sort_moves_just_the_picked_files_in_one_undoable_batch(self) -> None:
        picked = [self.make("notes.txt"), self.make("photo.png", "png")]
        untouched = self.make("other.txt")

        outcome = explorer.sort_selection(self.settings, picked)

        self.assertEqual(outcome.picked, 2)
        self.assertEqual(len(outcome.moved), 2)
        self.assertTrue(outcome.batch_id)
        for move in outcome.moved:
            self.assertFalse(move.source.exists())
            self.assertTrue(move.destination.exists())
            self.assertTrue(move.destination.is_relative_to(self.base / "sorted"))
        self.assertTrue(untouched.exists())
        organizer = Organizer(self.settings)
        self.assertEqual(len(organizer.batch_records(outcome.batch_id)), 2)
        organizer.undo_batch(outcome.batch_id)
        self.assertTrue(all(path.exists() for path in picked))

    def test_files_already_in_place_are_reported_not_moved(self) -> None:
        first = explorer.sort_selection(self.settings, [self.make("notes.txt")])
        again = explorer.sort_selection(self.settings, [first.moved[0].destination])
        self.assertEqual((again.picked, again.in_place, again.batch_id, again.moves), (1, 1, "", []))
        self.assertEqual(explorer.describe(again)[0], "Already sorted")

    def test_lock_is_held_only_while_moving(self) -> None:
        events: list[str] = []

        class Lock:
            def __enter__(self) -> None:
                events.append("lock")

            def __exit__(self, *exc: object) -> None:
                events.append("unlock")

        explorer.sort_selection(self.settings, [self.make("a.txt")], lock=Lock(),  # type: ignore[arg-type]
                                on_progress=lambda done, total, path: events.append("progress"))
        self.assertIn("lock", events)
        self.assertLess(events.index("progress"), events.index("lock"))  # planning happens before
        self.assertEqual(events[-1], "unlock")


class DescribeTests(unittest.TestCase):
    def move(self, name: str, folder: str, note: str = "") -> PlannedMove:
        home = Path("C:/Users/me")
        return PlannedMove(home / "Downloads" / name, home / folder / name,
                           Classification("PDFs", "{Documents}", 0.9, "because", "rules"), note=note)

    def test_moved_files_are_listed_with_their_folders(self) -> None:
        moves = [self.move(f"f{index}.pdf", "Documents\\PDFs" if index % 2 else "Pictures") for index in range(5)]
        title, message, folder = explorer.describe(
            explorer.SortOutcome(6, "batch", moves, in_place=1), home=Path("C:/Users/me"))
        self.assertEqual(title, "Sorted 5 files into 2 folders")
        self.assertIn("f0.pdf → Pictures", message)
        self.assertIn("…and 2 more", message)
        self.assertIn("1 already in place", message)
        self.assertIn("Undo it from Activity", message)
        self.assertEqual(folder, moves[0].destination.parent)

    def test_one_file_failures_duplicates_and_left_out(self) -> None:
        one = self.move("a.pdf", "Documents")
        title, message, _ = explorer.describe(explorer.SortOutcome(
            3, "b", [one, self.move("b.pdf", "Documents", "duplicate skipped")],
            failures=[(self.move("c.pdf", "Documents"), "in use")],
            left_out=[(Path("C:/x/App.lnk"), ".lnk files are never moved")]), home=Path("C:/Users/me"))
        self.assertEqual(title, "Sorted 1 file")
        self.assertIn("1 duplicate left where it was", message)
        self.assertIn("1 stayed put", message)
        self.assertIn("App.lnk left out: .lnk files are never moved", message)

    def test_nothing_moved(self) -> None:
        failed = explorer.SortOutcome(1, failures=[(self.move("c.pdf", "Documents"), "in use")])
        self.assertEqual(explorer.describe(failed)[0], "Nothing was moved")
        self.assertEqual(explorer.describe(explorer.SortOutcome(0, left_out=[(Path("a.lnk"), "x")]))[0],
                         "Nothing to sort")


class RegistryTests(unittest.TestCase):
    ROOT = r"Software\SmartFileOrganizerTests\Classes"

    def tearDown(self) -> None:
        explorer._delete_tree(winreg, winreg.HKEY_CURRENT_USER, r"Software\SmartFileOrganizerTests")

    def read(self, key: str, name: str = "") -> str:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{self.ROOT}\{key}") as handle:
            return str(winreg.QueryValueEx(handle, name)[0])

    def command(self, *arguments: str) -> str:
        return subprocess.list2cmdline([r"C:\Program Files\App\SmartFileOrganizer.exe", *arguments])

    def test_menu_values_describe_a_drop_target_cascade_and_the_folder_verbs(self) -> None:
        values = {(item.key, item.name): item.value
                  for item in explorer.menu_values(self.command, icon="app.exe,0")}
        self.assertEqual(values[(explorer.FILES_VERB, "ExtendedSubCommandsKey")], explorer.FILES_MENU)
        self.assertEqual(values[(explorer.FILES_VERB, "MultiSelectModel")], "Player")
        sort_verb = rf"{explorer.FILES_MENU}\shell\1sort"
        self.assertEqual(values[(sort_verb, "MUIVerb")], "Sort now")
        self.assertEqual(values[(sort_verb + r"\DropTarget", "CLSID")], explorer.CLSIDS["sort"])
        self.assertEqual(values[(rf"CLSID\{explorer.CLSIDS['preview']}\LocalServer32", "")],
                         '"C:\\Program Files\\App\\SmartFileOrganizer.exe" --explorer preview')
        self.assertEqual(values[(explorer.FOLDER_VERB + r"\command", "")],
                         '"C:\\Program Files\\App\\SmartFileOrganizer.exe" --folder "%1"')
        self.assertEqual(values[(explorer.BACKGROUND_VERB + r"\command", "")],
                         '"C:\\Program Files\\App\\SmartFileOrganizer.exe" --folder "%V"')
        self.assertFalse(any("command" in key for key, _ in values if key.startswith(explorer.FILES_MENU)),
                         "file verbs must be DropTarget-only, or Explorer starts one app per file")

    def test_register_replaces_and_unregister_removes_everything(self) -> None:
        self.assertFalse(explorer.registered(root=self.ROOT))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{self.ROOT}\{explorer.FILES_MENU}\shell\old"):
            pass  # left over from an older version
        explorer.register(root=self.ROOT, command=self.command, icon="app.exe,0")
        self.assertTrue(explorer.registered(root=self.ROOT))
        self.assertEqual(self.read(rf"{explorer.FILES_MENU}\shell\2preview", "MUIVerb"), "Preview where they'd go…")
        self.assertEqual(self.read(rf"CLSID\{explorer.CLSIDS['sort']}\LocalServer32"),
                         self.command("--explorer", "sort"))
        with self.assertRaises(FileNotFoundError):
            self.read(rf"{explorer.FILES_MENU}\shell\old")
        explorer.unregister(root=self.ROOT)
        self.assertFalse(explorer.registered(root=self.ROOT))
        for key in explorer.menu_keys():
            with self.assertRaises(FileNotFoundError):
                winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{self.ROOT}\{key}")


class DropServerTests(_Files):
    def setUp(self) -> None:
        super().setUp()
        self.ole32 = explorer._com()["ole32"]
        self.initialized = self.ole32.CoInitializeEx(None, explorer.COINIT_APARTMENTTHREADED) in (0, 1)

    def tearDown(self) -> None:
        if self.initialized:
            self.ole32.CoUninitialize()
        super().tearDown()

    def test_a_shell_selection_dropped_on_the_server_gives_every_path(self) -> None:
        files = [self.make(name) for name in ("one.txt", "two words.pdf", "Ünïcödé — 名前.png")]
        data = explorer.data_object_for(files)
        try:
            server = explorer.DropServer()
            self.assertEqual(explorer.drop_on(server, data), explorer.S_OK)
        finally:
            explorer.release(data)
        self.assertEqual([Path(path) for path in server.paths or []], files)
        self.assertTrue(server.created and server.finished)
        self.assertEqual(server.target.refs, 0)

    def test_query_interface_and_cancelled_drag(self) -> None:
        import ctypes

        server = explorer.DropServer()
        out = ctypes.c_void_p()
        query = explorer._method(server.factory.pointer, 0, "qi")
        unknown = explorer._guid("{6D5140C1-7436-11CE-8034-00AA006009FA}")  # IServiceProvider: not ours
        self.assertEqual(query(server.factory.pointer, ctypes.byref(unknown), ctypes.byref(out)),
                         explorer.E_NOINTERFACE)
        self.assertIsNone(out.value)
        create = explorer._method(server.factory.pointer, 3, "create")
        self.assertEqual(create(server.factory.pointer, 1234, ctypes.byref(explorer._guid(explorer.IID_IDROPTARGET)),
                                ctypes.byref(out)), explorer.CLASS_E_NOAGGREGATION)
        self.assertEqual(create(server.factory.pointer, None, ctypes.byref(explorer._guid(explorer.IID_IDROPTARGET)),
                                ctypes.byref(out)), explorer.S_OK)
        self.assertEqual(explorer._method(out.value, 5, "leave")(out.value), explorer.S_OK)
        explorer.release(out.value)
        self.assertTrue(server.cancelled and server.finished)
        self.assertIsNone(server.paths)

    def test_explorer_style_activation_across_processes(self) -> None:
        """COM starts a server process with -Embedding and the dropped selection reaches it."""
        import ctypes

        clsid = "{" + str(uuid.uuid4()).upper() + "}"
        result = self.base / "received.json"
        script = self.base / "server.py"
        script.write_text(
            f"import json, sys\nsys.path.insert(0, {str(PROJECT)!r})\nfrom smart_sorter import explorer\n"
            f"explorer.CLSIDS['test'] = {clsid!r}\n"
            f"paths = explorer.receive_selection('test', timeout=30)\n"
            f"open({str(result)!r}, 'w', encoding='utf-8').write(json.dumps({{'argv': sys.argv, 'paths': paths}}))\n",
            encoding="utf-8")
        interpreter = Path(sys.executable).with_name("pythonw.exe")
        key = rf"Software\Classes\CLSID\{clsid}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{key}\LocalServer32") as handle:
            winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, subprocess.list2cmdline(
                [str(interpreter if interpreter.exists() else sys.executable), str(script)]))
        files = [self.make("first.txt"), self.make("second file.pdf")]
        data = explorer.data_object_for(files)
        target = ctypes.c_void_p()
        try:
            create = self.ole32.CoCreateInstance
            create.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.c_void_p)]
            create.restype = ctypes.c_long
            self.assertEqual(create(ctypes.byref(explorer._guid(clsid)), None, explorer.CLSCTX_LOCAL_SERVER,
                                    ctypes.byref(explorer._guid(explorer.IID_IDROPTARGET)), ctypes.byref(target)),
                             explorer.S_OK)
            effect = ctypes.c_ulong(explorer.DROPEFFECT_COPY)
            self.assertEqual(explorer._method(target.value, 3, "enter")(target.value, data, 1, 0, ctypes.byref(effect)),
                             explorer.S_OK)
            self.assertEqual(explorer._method(target.value, 6, "enter")(target.value, data, 1, 0, ctypes.byref(effect)),
                             explorer.S_OK)
        finally:
            if target.value:
                explorer.release(target.value)
            explorer.release(data)
            explorer._delete_tree(winreg, winreg.HKEY_CURRENT_USER, key)
        deadline = time.monotonic() + 20
        while not result.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        received = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual([Path(path) for path in received["paths"]], files)
        self.assertIn("-Embedding", received["argv"])


class DesktopEntryTests(_Files):
    def test_parse_args_for_com_activation_and_dropped_files(self) -> None:
        args = desktop.parse_args(["--explorer", "sort", "-Embedding"])
        self.assertEqual((args.explorer, args.embedding, args.paths), ("sort", True, []))
        self.assertTrue(desktop.parse_args(["--explorer", "preview", "/Embedding"]).embedding)
        folder = desktop.parse_args([str(self.inbox)])
        self.assertEqual((folder.folder, folder.explorer), (str(self.inbox), None))
        dropped = desktop.parse_args([str(self.make("a.txt")), str(self.make("b.txt"))])
        self.assertEqual((dropped.explorer, len(dropped.paths), dropped.embedding), ("preview", 2, False))
        self.assertEqual(desktop.parse_args(["--register-shell"]).register_shell, True)

    def test_an_open_window_gets_the_request(self) -> None:
        data = self.base / "data"
        with patch.object(desktop, "SingleInstance") as instance, \
                patch.object(explorer, "allow_foreground") as allow:
            instance.return_value.already_running = True
            code = desktop.run_explorer_verb("sort", [str(self.inbox / "a.txt")], embedding=False, directory=data)
        self.assertEqual(code, 0)
        allow.assert_called_once()
        self.assertEqual(take_handoff(data), {"explorer": "sort", "files": [str(self.inbox / "a.txt")]})
        self.assertTrue((data / "logs" / explorer.LOG_NAME).exists())

    def test_sort_now_without_the_app_sorts_and_notifies(self) -> None:
        picked = self.make("notes.txt")
        with patch.object(desktop, "SingleInstance") as instance, \
                patch.object(desktop, "prepare_user_config", return_value=self.config), \
                patch("smart_sorter.notifier.notify") as notify:
            instance.return_value.already_running = False
            code = desktop.run_explorer_verb("sort", [str(picked)], embedding=False, directory=self.base / "data")
        self.assertEqual(code, 0)
        instance.return_value.release.assert_called()  # the app can still open while it sorts
        self.assertFalse(picked.exists())
        title, message = notify.call_args.args
        self.assertEqual(title, "Sorted 1 file")
        self.assertIn("notes.txt", message)

    def test_empty_selection_does_nothing(self) -> None:
        with patch.object(desktop, "SingleInstance") as instance:
            self.assertEqual(desktop.run_explorer_verb("preview", [], embedding=False, directory=self.base), 0)
        instance.assert_not_called()

    def test_quick_handoffs_never_replace_each_other(self) -> None:
        state = self.base / "state"
        with patch("smart_sorter.winshell.time.time_ns", return_value=1_800_000_000_000_000_000):  # a clock that stood still
            for number in range(5):
                write_handoff(state, {"n": number})
        self.assertEqual([take_handoff(state) for _ in range(6)], [{"n": n} for n in range(5)] + [None])

    def test_handoffs_queue_up_in_order(self) -> None:
        state = self.base / "state"
        write_handoff(state, {"n": 1})
        write_handoff(state, {"n": 2})
        (state / "handoff.json").write_text(json.dumps({"n": 0}), encoding="utf-8")  # from an older app
        self.assertEqual([take_handoff(state), take_handoff(state), take_handoff(state), take_handoff(state)],
                         [{"n": 0}, {"n": 1}, {"n": 2}, None])


class CliFilesTests(_Files):
    def run_cli(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()), \
                patch("smart_sorter.cli.notifier.notify"):
            code = cli.main(["--config", str(self.config), "files", *arguments])
        return code, output.getvalue()

    def test_preview_then_apply(self) -> None:
        picked = self.make("notes.txt")
        code, output = self.run_cli(str(picked))
        self.assertEqual(code, 0)
        self.assertIn("WOULD MOVE", output)
        self.assertTrue(picked.exists())
        code, output = self.run_cli(str(picked), "--apply", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["moves"][0]["action"], "moved")
        self.assertFalse(picked.exists())

    def test_only_left_out_files_is_an_error(self) -> None:
        self.assertEqual(self.run_cli(str(self.make("App.lnk")))[0], 1)


class AppExplorerTests(_Files):
    def setUp(self) -> None:
        super().setUp()
        for name in ("a-notes.txt", "b-data.json", "c-sheet.csv"):
            self.make(name)
        self.notify = patch("smart_sorter.ui.notifier.notify")
        self.notified = self.notify.start()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config)

    def tearDown(self) -> None:
        self.notify.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        super().tearDown()

    def wait(self) -> None:
        deadline = time.monotonic() + 10
        while (self.app.busy or self.app.explorer_requests) and time.monotonic() < deadline:
            self.root.update()
            self.app._serve_explorer_requests()
            time.sleep(0.01)
        self.assertFalse(self.app.busy)
        self.root.update()

    def names(self) -> list[str]:
        return sorted(self.app.moves_by_iid[iid].source.name for iid in self.app.tree.get_children())

    def test_preview_shows_only_the_picked_files(self) -> None:
        picked = [str(self.inbox / "a-notes.txt"), str(self.inbox / "c-sheet.csv")]
        self.app.explorer_request("preview", picked)
        self.wait()
        self.assertEqual(self.names(), ["a-notes.txt", "c-sheet.csv"])
        self.assertTrue(self.app.picked_bar.winfo_ismapped() or self.app.picked_bar.grid_info())
        self.assertIn("2 items you picked in Explorer (from inbox)", self.app.picked_label.cget("text"))
        self.assertIn("you picked in Explorer", self.app.status_var.get())
        self.app.folder_var.set(str(self.inbox))  # choosing a folder leaves picked mode
        self.assertEqual(self.app.picked_files, [])
        self.app.preview()
        self.wait()
        self.assertEqual(len(self.names()), 3)

    def test_sort_now_moves_them_toasts_and_can_be_undone(self) -> None:
        picked = self.inbox / "b-data.json"
        self.app._handle_handoff({"explorer": "sort", "files": [str(picked)]})
        self.wait()
        self.assertFalse(picked.exists())
        self.assertTrue((self.inbox / "a-notes.txt").exists())
        title, message = self.notified.call_args.args
        self.assertEqual(title, "Sorted 1 file")
        self.assertIn("b-data.json", message)
        self.assertIn("from Explorer", self.app.status_var.get())
        self.assertEqual(len(self.app.history.get_children()), 1)
        self.assertIsNotNone(self.app.toast.frame)

    def test_sorting_files_in_the_open_plan_says_it_is_out_of_date(self) -> None:
        picked = [str(self.inbox / "a-notes.txt"), str(self.inbox / "c-sheet.csv")]
        self.app.explorer_request("preview", picked)
        self.wait()
        self.app.explorer_request("sort", picked[:1])
        self.wait()
        self.assertEqual(self.app.picked_files, [])
        self.assertFalse(self.app.moves_by_iid)
        self.assertIn("just sorted from Explorer", self.app.summary_var.get())

    def test_requests_wait_for_a_running_task(self) -> None:
        self.app.preview()  # busy previewing the inbox
        self.assertTrue(self.app.busy)
        self.app.explorer_request("sort", [str(self.inbox / "a-notes.txt")])
        self.assertEqual(len(self.app.explorer_requests), 1)
        self.assertIn("is next", self.app.status_var.get())
        self.wait()
        self.assertFalse((self.inbox / "a-notes.txt").exists())

    def test_settings_switch_and_health_check(self) -> None:
        with patch.object(explorer, "register") as register, patch.object(explorer, "unregister") as unregister, \
                patch.object(explorer, "registered", return_value=True):
            self.app.explorer_var.set(True)
            self.app._toggle_explorer_menu()
            register.assert_called_once_with()
            self.app.explorer_var.set(False)
            self.app._toggle_explorer_menu()
            unregister.assert_called_once_with()
            self.app._refresh_about()
            lines = [str(child.cget("text")) for child in self.app.health_frame.winfo_children()]
        self.assertIn("On Explorer's right-click menu for files and folders", lines)
        self.assertTrue(self.app.explorer_var.get())
        with patch.object(explorer, "register", side_effect=OSError("Access is denied")), \
                patch("smart_sorter.ui.messagebox.showerror") as error:
            self.app.explorer_var.set(True)
            self.app._toggle_explorer_menu()
        error.assert_called_once()
        self.assertFalse(self.app.explorer_var.get())  # the switch goes back

    def test_unknown_or_empty_requests_are_ignored(self) -> None:
        self.app._handle_handoff({"explorer": "delete", "files": [str(self.inbox / "a-notes.txt")]})
        self.app._handle_handoff({"explorer": "sort", "files": []})
        self.assertEqual(self.app.explorer_requests, [])
        self.assertTrue((self.inbox / "a-notes.txt").exists())


if __name__ == "__main__":
    unittest.main()
