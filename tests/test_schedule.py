"""The scheduled tidy: when it's due, what it does, and the Settings section that sets it up."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import tkinter as tk
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from smart_sorter import config_store, schedule
from smart_sorter.config import load_settings
from smart_sorter.organizer import Organizer
from smart_sorter.schedule import (
    RUN,
    SKIP,
    WAIT,
    TidySchedule,
    decide,
    describe_moment,
    last_slot,
    next_slot,
    parse_days,
    parse_moment,
    parse_time,
    parse_times,
)
from smart_sorter.ui import SmartSorterApp
from smart_sorter.ui_state import load_state, state_path
from smart_sorter.watcher import tidy_once

# 9 Nov 2026 is a Monday.
MONDAY = datetime(2026, 11, 9)


def at(day: int, clock: str = "00:00") -> datetime:
    """A moment ``day`` days after Monday 9 Nov 2026."""
    hours, minutes = clock.split(":")
    return MONDAY + timedelta(days=day, hours=int(hours), minutes=int(minutes))


def plan(*times: str, days: tuple[int, ...] = schedule.EVERY_DAY, catch_up: bool = True) -> TidySchedule:
    return TidySchedule(enabled=True, days=days, times=times or ("18:00",), catch_up=catch_up)


class ParsingTests(unittest.TestCase):
    def test_times_people_type(self) -> None:
        for typed, expected in (("18:00", "18:00"), ("18.30", "18:30"), ("9", "09:00"), ("6pm", "18:00"),
                                ("6:30 PM", "18:30"), ("9 am", "09:00"), ("12am", "00:00"), ("12 pm", "12:00"),
                                ("7 p.m.", "19:00"), (" 07:05 ", "07:05"), ("0:00", "00:00")):
            self.assertEqual(parse_time(typed), expected, typed)

    def test_things_that_are_not_times(self) -> None:
        for typed in ("", "soon", "25:00", "12:60", "13pm", "0 am", "18:0", "6:30:15", "-1"):
            with self.assertRaises(ValueError, msg=typed):
                parse_time(typed)

    def test_a_list_of_times_is_sorted_without_repeats(self) -> None:
        self.assertEqual(parse_times("18:00, 9 am; 6pm"), ("09:00", "18:00"))
        self.assertEqual(parse_times(["18:00", "09:00"]), ("09:00", "18:00"))
        with self.assertRaises(ValueError):
            parse_times(" , ")

    def test_days(self) -> None:
        self.assertEqual(parse_days(["fri", "Monday", "MON"]), (0, 4))
        with self.assertRaises(ValueError):
            parse_days([])
        with self.assertRaises(ValueError):
            parse_days(["someday"])

    def test_settings_round_trip(self) -> None:
        original = TidySchedule(enabled=True, days=(0, 2, 4), times=("09:00", "18:00"), catch_up=False)
        self.assertEqual(TidySchedule.from_raw(original.to_raw()), original)
        self.assertEqual(TidySchedule.from_raw(None), TidySchedule())
        self.assertFalse(TidySchedule().enabled)

    def test_a_damaged_schedule_is_a_settings_problem(self) -> None:
        for raw in ("daily", {"days": "mon"}, {"times": 1800}, {"times": ["later"]}, {"days": []}):
            with self.assertRaises(ValueError, msg=str(raw)):
                TidySchedule.from_raw(raw)

    def test_a_moment_that_cannot_be_read_is_none(self) -> None:
        self.assertIsNone(parse_moment(""))
        self.assertIsNone(parse_moment("yesterday"))
        self.assertEqual(parse_moment("2026-11-09T18:00:00"), at(0, "18:00"))


class WordingTests(unittest.TestCase):
    def test_the_schedule_in_words(self) -> None:
        self.assertEqual(plan().describe(), "every day at 18:00")
        self.assertEqual(plan("09:00", "18:00", days=schedule.WEEKDAYS).describe(), "on weekdays at 09:00 and 18:00")
        self.assertEqual(plan(days=schedule.WEEKEND).describe(), "at weekends at 18:00")
        self.assertEqual(plan("08:00", "12:00", "18:00", days=(0, 2, 4)).describe(),
                         "on Mon, Wed and Fri at 08:00, 12:00 and 18:00")

    def test_a_moment_in_words(self) -> None:
        now = at(0, "12:00")
        self.assertEqual(describe_moment(at(0, "18:00"), now), "today at 18:00")
        self.assertEqual(describe_moment(at(1, "09:00"), now), "tomorrow at 09:00")
        self.assertEqual(describe_moment(at(-1, "18:00"), now), "yesterday at 18:00")
        self.assertEqual(describe_moment(at(4, "18:00"), now), "Friday at 18:00")
        self.assertEqual(describe_moment(at(7, "18:00"), now), "16 Nov at 18:00")


class SlotTests(unittest.TestCase):
    def test_next_is_later_today_or_tomorrow(self) -> None:
        self.assertEqual(next_slot(plan(), at(0, "12:00")), at(0, "18:00"))
        self.assertEqual(next_slot(plan(), at(0, "18:00")), at(1, "18:00"))  # strictly later
        self.assertEqual(next_slot(plan("09:00", "18:00"), at(0, "12:00")), at(0, "18:00"))

    def test_next_skips_days_that_are_not_chosen(self) -> None:
        friday_only = plan(days=(4,))
        self.assertEqual(next_slot(friday_only, at(0, "12:00")), at(4, "18:00"))
        self.assertEqual(next_slot(friday_only, at(4, "19:00")), at(11, "18:00"))  # a week on

    def test_last_counts_the_moment_itself(self) -> None:
        self.assertEqual(last_slot(plan(), at(0, "18:00")), at(0, "18:00"))
        self.assertEqual(last_slot(plan(), at(0, "17:59")), at(-1, "18:00"))
        self.assertEqual(last_slot(plan("09:00", "18:00"), at(0, "12:00")), at(0, "09:00"))
        self.assertEqual(last_slot(plan(days=(4,)), at(3, "12:00")), at(-3, "18:00"))


class DecideTests(unittest.TestCase):
    def test_runs_when_the_time_comes(self) -> None:
        self.assertEqual(decide(plan(), at(0, "12:00"), at(0, "17:59")), WAIT)
        self.assertEqual(decide(plan(), at(0, "12:00"), at(0, "18:00")), RUN)

    def test_runs_once(self) -> None:
        handled = at(0, "18:00")
        self.assertEqual(decide(plan(), handled, at(0, "18:00")), WAIT)
        self.assertEqual(decide(plan(), handled, at(0, "23:00")), WAIT)
        self.assertEqual(decide(plan(), handled, at(1, "18:00")), RUN)

    def test_off_never_runs(self) -> None:
        off = TidySchedule(enabled=False, times=("18:00",))
        self.assertEqual(decide(off, at(0, "12:00"), at(0, "18:00")), WAIT)

    def test_a_day_that_is_not_chosen_never_runs(self) -> None:
        self.assertEqual(decide(plan(days=(4,)), at(0, "12:00"), at(0, "18:00")), WAIT)

    def test_missed_times_are_caught_up_once(self) -> None:
        self.assertEqual(decide(plan(), at(-21, "18:00"), at(0, "08:00")), RUN)

    def test_catch_up_off_only_allows_being_a_little_late(self) -> None:
        strict = plan(catch_up=False)
        self.assertEqual(decide(strict, at(0, "12:00"), at(0, "18:05")), RUN)
        self.assertEqual(decide(strict, at(0, "12:00"), at(0, "18:06")), SKIP)

    def test_a_time_that_comes_round_twice_when_the_clocks_go_back_runs_once(self) -> None:
        handled = at(0, "01:30")  # the first 01:30
        self.assertEqual(decide(plan("01:30"), handled, at(0, "01:30")), WAIT)

    def test_a_time_skipped_when_the_clocks_go_forward_still_runs(self) -> None:
        self.assertEqual(decide(plan("02:30"), at(0, "01:59"), at(0, "03:00")), RUN)


class TidyOnceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.inbox = base / "inbox"
        self.inbox.mkdir()
        self.config = base / "config.json"
        self.config.write_text(json.dumps({
            "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "history.jsonl",
            "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
            "minimum_age_seconds": 0, "gemini": {"enabled": False}, "rules": [],
        }), encoding="utf-8")

    def test_it_sorts_what_is_already_there(self) -> None:
        (self.inbox / "notes.txt").write_text("n", encoding="utf-8")
        result = tidy_once(load_settings(self.config))
        self.assertTrue(result.scheduled)
        self.assertEqual([move.source.name for move in result.moves], ["notes.txt"])
        self.assertFalse((self.inbox / "notes.txt").exists())

    def test_it_leaves_files_put_back_with_undo(self) -> None:
        (self.inbox / "notes.txt").write_text("n", encoding="utf-8")
        settings = load_settings(self.config)
        first = tidy_once(settings)
        Organizer(settings).undo_batch(first.batch_id)
        self.assertTrue((self.inbox / "notes.txt").exists())
        second = tidy_once(settings)
        self.assertIsNone(second.batch_id)
        self.assertTrue((self.inbox / "notes.txt").exists())

    def test_it_respects_the_wait_for_settling(self) -> None:
        raw = config_store.read_raw(self.config)
        raw["minimum_age_seconds"] = 3600
        self.config.write_text(json.dumps(raw), encoding="utf-8")
        (self.inbox / "new.txt").write_text("n", encoding="utf-8")
        self.assertIsNone(tidy_once(load_settings(self.config)).batch_id)
        self.assertTrue((self.inbox / "new.txt").exists())

    def test_a_failure_is_reported_not_raised(self) -> None:
        with patch("smart_sorter.watcher.AutoTidy.run_once", side_effect=OSError("disk gone")):
            result = tidy_once(load_settings(self.config))
        self.assertEqual(result.error, "disk gone")
        self.assertTrue(result.scheduled)


class AppCase(unittest.TestCase):
    extra_config: dict = {}

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps({
            "inbox_folders": ["inbox"], "library_root": "sorted", "log_file": "history.jsonl",
            "locations": {name: f"sorted/{name}" for name in ("Documents", "Pictures", "Videos", "Music")},
            "minimum_age_seconds": 0, "scan_interval_seconds": 60,
            "gemini": {"enabled": False}, "notifications": {"enabled": False}, "rules": [],
            **self.extra_config,
        }), encoding="utf-8")
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config)

    def tearDown(self) -> None:
        try:
            self.app._cancel_timers()
            self.root.destroy()
        except tk.TclError:
            pass
        self.temp.cleanup()

    def form(self, *, on: bool = True, times: str = "18:00") -> None:
        self.app.s_vars["sch_on"].set(on)
        self.app.s_vars["sch_times"].set(times)

    def save(self, *, answer: object = True) -> None:
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=answer), \
                patch("smart_sorter.ui.messagebox.askyesnocancel", return_value=answer):
            self.app.save_settings()

    def turn_on(self, handled: datetime = at(0, "12:00")) -> None:
        self.form()
        self.save()
        self.app.ui_state.schedule_handled = handled.isoformat()

    def settle(self) -> None:
        deadline = time.monotonic() + 10
        while self.app._schedule_running() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.app._schedule_running())
        self.app._tick_work()
        self.root.update()

    def add_file(self, name: str = "notes.txt") -> Path:
        path = self.inbox / name
        path.write_text("n", encoding="utf-8")
        return path


class ScheduledAppTests(AppCase):
    # ------------------------------------------------------------- the form
    def test_the_form_starts_off_with_sensible_values(self) -> None:
        self.assertFalse(self.app.s_vars["sch_on"].get())
        self.assertEqual(self.app.s_vars["sch_times"].get(), "18:00")
        self.assertTrue(self.app.s_vars["sch_catch"].get())
        self.assertTrue(all(self.app.s_vars[f"sch_day{index}"].get() for index in range(7)))
        self.assertIn("Off for now", self.app.schedule_status_var.get())

    def test_saving_keeps_the_schedule(self) -> None:
        self.form(times="6pm, 9 am")
        self.app.s_vars["sch_day5"].set(False)
        self.app.s_vars["sch_day6"].set(False)
        self.app.s_vars["sch_catch"].set(False)
        self.save()
        saved = load_settings(self.config).schedule
        self.assertEqual(saved, TidySchedule(enabled=True, days=schedule.WEEKDAYS, times=("09:00", "18:00"),
                                             catch_up=False))
        self.assertEqual(self.app.s_vars["sch_times"].get(), "09:00, 18:00")  # shown as it will be used
        self.assertFalse(self.app.settings_dirty)

    def test_a_bad_time_or_no_days_is_refused_and_nothing_is_saved(self) -> None:
        self.form(times="teatime")
        with patch("smart_sorter.ui.messagebox.showerror") as error:
            self.save()
        self.assertIn("teatime", error.call_args.args[1])
        self.assertFalse(load_settings(self.config).schedule.enabled)
        self.form()
        for index in range(7):
            self.app.s_vars[f"sch_day{index}"].set(False)
        with patch("smart_sorter.ui.messagebox.showerror") as error:
            self.save()
        self.assertIn("at least one day", error.call_args.args[1])
        self.assertFalse(load_settings(self.config).schedule.enabled)

    def test_turning_it_on_asks_first_and_no_means_not_saved(self) -> None:
        self.form()
        self.save(answer=False)
        self.assertFalse(load_settings(self.config).schedule.enabled)
        self.assertTrue(self.app.settings_dirty)

    def test_changing_a_schedule_that_is_on_does_not_ask_again(self) -> None:
        self.turn_on()
        self.form(times="09:00")
        with patch("smart_sorter.ui.messagebox.askyesno", side_effect=AssertionError("asked")):
            self.app.save_settings()
        self.assertEqual(load_settings(self.config).schedule.times, ("09:00",))

    def test_with_auto_tidy_on_yes_means_schedule_only(self) -> None:
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._set_auto_tidy(True)
        self.form()
        self.save(answer=True)
        self.assertTrue(load_settings(self.config).schedule.enabled)
        self.assertIsNone(self.app.auto_tidy)
        self.assertFalse(load_state(state_path(self.config)).auto_tidy)

    def test_with_auto_tidy_on_no_keeps_both(self) -> None:
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._set_auto_tidy(True)
        self.form()
        self.save(answer=False)
        self.assertTrue(load_settings(self.config).schedule.enabled)
        self.assertTrue(self.app.auto_tidy.running)
        self.app._refresh_schedule_status()
        self.assertIn("Auto-tidy is on too", self.app.schedule_status_var.get())

    def test_with_auto_tidy_on_cancel_changes_nothing(self) -> None:
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._set_auto_tidy(True)
        self.form()
        self.save(answer=None)
        self.assertFalse(load_settings(self.config).schedule.enabled)
        self.assertTrue(self.app.auto_tidy.running)

    # ---------------------------------------------------------- when it runs
    def test_a_due_time_sorts_the_inbox_and_says_so(self) -> None:
        path = self.add_file()
        self.turn_on()
        self.app._schedule_tick(at(0, "18:00"))
        self.settle()
        self.assertFalse(path.exists())
        self.assertEqual(self.app.status_var.get(), "Scheduled tidy sorted 1 file(s)")
        state = load_state(state_path(self.config))
        self.assertEqual(state.schedule_handled, at(0, "18:00").isoformat(timespec="seconds"))
        self.assertEqual(state.schedule_last_note, "sorted 1 file")
        self.assertIn("sorted 1 file", self.app.schedule_status_var.get())
        moves = [record for record in Organizer(self.app.settings).records() if record.get("event") == "move"]
        self.assertEqual(len(moves), 1)

    def test_it_runs_once_for_each_time(self) -> None:
        self.turn_on()
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "18:00"))
            self.app._schedule_tick(at(0, "18:00") + timedelta(seconds=1))
            self.app._schedule_tick(at(0, "23:00"))
        run.assert_called_once()

    def test_before_the_time_nothing_happens(self) -> None:
        path = self.add_file()
        self.turn_on()
        self.app._schedule_tick(at(0, "17:59"))
        self.assertIsNone(self.app.schedule_worker)
        self.assertTrue(path.exists())

    def test_nothing_runs_while_it_is_off(self) -> None:
        self.add_file()
        self.app.ui_state.schedule_handled = at(-1).isoformat()
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "18:00"))
        run.assert_not_called()

    def test_turning_it_on_after_todays_time_waits_for_the_next_one(self) -> None:
        self.add_file()
        self.form(times="00:00")  # already passed today, whenever this test runs
        self.save()
        self.app.ui_state.schedule_handled = ""
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick()  # the first look only notes the moment
            self.app._schedule_tick()
        run.assert_not_called()
        self.assertTrue(self.app.ui_state.schedule_handled)

    def test_changing_the_time_does_not_count_as_a_missed_tidy(self) -> None:
        self.turn_on(handled=datetime.now() - timedelta(days=2))
        self.form(times="00:00")
        self.save()
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick()
        run.assert_not_called()

    def test_missed_while_off_runs_after_the_app_restarts(self) -> None:
        self.turn_on(handled=at(-3, "18:00"))
        self.app._save_ui_state()
        self.app._cancel_timers()
        self.root.destroy()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = SmartSorterApp(self.root, self.config)
        self.assertEqual(self.app.ui_state.schedule_handled, at(-3, "18:00").isoformat())  # a restart isn't a change
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "08:00"))
        run.assert_called_once()

    def test_catch_up_off_lets_a_missed_time_go(self) -> None:
        self.form()
        self.app.s_vars["sch_catch"].set(False)
        self.save()
        self.app.ui_state.schedule_handled = at(-1, "19:00").isoformat()
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "20:00"))
        run.assert_not_called()
        self.assertEqual(self.app.ui_state.schedule_handled, at(0, "20:00").isoformat(timespec="seconds"))

    def test_it_waits_for_a_task_that_is_running(self) -> None:
        self.turn_on()
        self.app.busy = True
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "18:00"))
            run.assert_not_called()
            self.app.busy = False
            self.app._schedule_tick(at(0, "18:30"))
            run.assert_called_once()

    def test_it_waits_while_auto_tidy_is_paused(self) -> None:
        self.turn_on()
        self.app.paused_until = time.time() + 3600
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "18:00"))
        run.assert_not_called()
        self.app.paused_until = 0.0

    def test_with_auto_tidy_on_it_only_nudges_auto_tidy(self) -> None:
        self.turn_on()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._set_auto_tidy(True)
        with patch.object(self.app.auto_tidy, "poke") as poke:
            self.app._schedule_tick(at(0, "18:00"))
        poke.assert_called_once()
        self.assertIsNone(self.app.schedule_worker)  # never two sorters on the same files

    def test_a_clock_wound_back_does_not_stop_the_schedule(self) -> None:
        self.turn_on(handled=at(30, "18:00"))
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._schedule_tick(at(0, "12:00"))
            self.app._schedule_tick(at(0, "18:00"))
        run.assert_called_once()

    def test_it_holds_off_just_after_the_app_starts(self) -> None:
        self.turn_on(handled=datetime.now() - timedelta(days=2))
        self.app.tick_count = 1  # the next tick is an even one
        self.assertGreater(self.app.schedule_ready_at, time.monotonic())
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._tick()
            run.assert_not_called()
            self.app.schedule_ready_at = 0.0
            self.app.tick_count = 1
            self.app._tick()
            run.assert_called_once()

    # ------------------------------------------------------------ what it says
    def test_nothing_to_sort_is_recorded_quietly(self) -> None:
        self.turn_on()
        with patch.object(self.app.toast, "show") as toast:
            self.app._schedule_tick(at(0, "18:00"))
            self.settle()
        toast.assert_not_called()
        self.assertEqual(self.app.status_var.get(), "Scheduled tidy found nothing new to sort")
        self.assertEqual(self.app.ui_state.schedule_last_note, "nothing new to sort")

    def test_moved_files_get_a_toast_with_undo(self) -> None:
        self.add_file()
        self.turn_on()
        with patch.object(self.app.toast, "show") as toast:
            self.app._schedule_tick(at(0, "18:00"))
            self.settle()
        text, actions = toast.call_args.args
        self.assertIn("Scheduled tidy sorted notes.txt", text)
        self.assertEqual([label for label, _ in actions], ["Undo", "Open folder"])

    def test_a_busy_file_waits_for_the_next_tidy(self) -> None:
        path = self.add_file()
        self.turn_on()
        with patch("smart_sorter.organizer.fileops.in_use", return_value=True):
            self.app._schedule_tick(at(0, "18:00"))
            self.settle()
        self.assertTrue(path.exists())
        self.assertIn("again at the next scheduled tidy", self.app.status_var.get())
        self.assertEqual(self.app.ui_state.schedule_last_note, "1 busy file left for next time")

    def test_a_failed_tidy_says_so(self) -> None:
        self.turn_on()
        with patch("smart_sorter.watcher.AutoTidy.run_once", side_effect=OSError("disk gone")):
            self.app._schedule_tick(at(0, "18:00"))
            self.settle()
        self.assertIn("disk gone", self.app.status_var.get())
        self.assertIn("hit a problem", self.app.ui_state.schedule_last_note)

    def test_the_sidebar_shows_the_next_tidy_only_when_auto_tidy_is_off(self) -> None:
        self.turn_on()
        self.app._refresh_schedule_status()
        self.app._refresh_auto_pill()
        self.assertEqual(self.app.sidebar.auto_title, "Auto-tidy is off")
        self.assertIn("Next tidy", self.app.sidebar.auto_detail)

    def test_the_status_line_warns_when_the_app_will_not_be_running(self) -> None:
        self.turn_on()
        self.app.startup_var.set(False)
        self.app._refresh_schedule_status()
        self.assertIn("doesn't open at sign-in", self.app.schedule_status_var.get())
        self.app.startup_var.set(True)
        self.app._refresh_schedule_status()
        self.assertNotIn("sign-in", self.app.schedule_status_var.get())

    def test_the_health_check_reports_it(self) -> None:
        def health() -> str:
            self.app._refresh_about()
            return " | ".join(str(child.cget("text")) for child in self.app.health_frame.winfo_children())

        self.assertIn("Scheduled tidy is off", health())
        self.turn_on()
        with patch("smart_sorter.ui.winshell.startup_enabled", return_value=True):
            self.assertIn("Scheduled tidy is on — next", health())
        with patch("smart_sorter.ui.winshell.startup_enabled", return_value=False):
            self.assertIn("only runs while the app is open", health())

    # ------------------------------------------------------------- by hand
    def test_tidy_now_asks_then_sorts(self) -> None:
        path = self.add_file()
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=False):
            self.app._tidy_now()
        self.assertTrue(path.exists())
        with patch("smart_sorter.ui.messagebox.askyesno", return_value=True):
            self.app._tidy_now()
        self.settle()
        self.assertFalse(path.exists())
        self.assertEqual(self.app.ui_state.schedule_handled, "")  # a tidy by hand doesn't use up a scheduled one

    def test_tidy_now_is_refused_during_another_task(self) -> None:
        self.app.busy = True
        self.assertFalse(self.app.run_scheduled_tidy())
        self.app.busy = False

    def test_a_second_tidy_does_not_start_while_one_is_running(self) -> None:
        release = threading.Event()
        with patch("smart_sorter.ui.tidy_once", side_effect=lambda *a, **k: release.wait(5) and None):
            self.assertTrue(self.app.run_scheduled_tidy())
            self.assertFalse(self.app.run_scheduled_tidy())
            self.assertEqual(self.app.schedule_status_var.get(), "Tidying your inbox folders now…")
            release.set()
            self.app.schedule_worker.join(5)
        self.app.auto_queue.get_nowait()

    # ------------------------------------------------------------- the tray
    def test_the_tray_runs_it_and_opens_its_settings(self) -> None:
        self.turn_on()
        with patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._tray_command("tidy")
        run.assert_called_once()
        self.root.deiconify()
        self.app._tray_command("schedule")
        self.assertEqual(self.app.current_page, "settings")

    def test_the_tray_previews_when_there_is_no_schedule(self) -> None:
        with patch.object(self.app, "preview") as preview, patch.object(self.app, "run_scheduled_tidy") as run:
            self.app._tray_command("tidy")
        preview.assert_called_once()
        run.assert_not_called()

    def test_quitting_waits_for_moves_under_way(self) -> None:
        self.app.schedule_worker = threading.Thread(target=time.sleep, args=(1,), daemon=True)
        self.app.schedule_worker.start()
        with patch.object(self.app, "fs_lock") as lock:
            self.app.quit_app(confirm=False)
        lock.acquire.assert_called_once()


class ExistingSettingsTests(AppCase):
    """A settings file written by an older version, or by hand."""

    extra_config = {"schedule": {"enabled": True, "days": ["sat"], "times": ["10:00"], "catch_up": False}}

    def test_a_hand_written_schedule_loads_into_the_form(self) -> None:
        self.assertTrue(self.app.s_vars["sch_on"].get())
        self.assertEqual(self.app.s_vars["sch_times"].get(), "10:00")
        self.assertFalse(self.app.s_vars["sch_catch"].get())
        self.assertEqual([index for index in range(7) if self.app.s_vars[f"sch_day{index}"].get()], [5])


if __name__ == "__main__":
    unittest.main()
