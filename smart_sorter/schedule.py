"""When the scheduled tidy runs: date arithmetic only, no clock or files of its own.

A schedule is a set of weekdays and times of day. The app remembers the moment
up to which scheduled times have been dealt with ("handled until"), which is how
a tidy missed while the PC was off or asleep is noticed when it's next on.
All moments are local wall-clock time, because that is what "18:00" means.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EVERY_DAY = (0, 1, 2, 3, 4, 5, 6)
WEEKDAYS = (0, 1, 2, 3, 4)
WEEKEND = (5, 6)

RUN, SKIP, WAIT = "run", "skip", "wait"
ON_TIME = timedelta(minutes=5)      # any later than this and the time counts as missed
CLOCK_SLIP = timedelta(hours=2)     # "handled until" further ahead than this: the clock was wound back

TIME_HELP = "Use a time like 18:00 or 6:30 pm, with commas between times."
_TIME = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?(?:m\.?)?$|^(\d{1,2})(?:[:.](\d{2}))?$", re.IGNORECASE)


def parse_time(text: str) -> str:
    """Tidy up one time of day to 24-hour "HH:MM": 18:00, 18.00, 6pm, 6:30 pm, 9."""
    match = _TIME.match(text.strip())
    if match is None:
        raise ValueError(f"\"{text.strip()}\" isn't a time. {TIME_HELP}")
    if match[3]:
        hour, minute = int(match[1]), int(match[2] or 0)
        if not 1 <= hour <= 12:
            raise ValueError(f"\"{text.strip()}\" isn't a time. {TIME_HELP}")
        hour = hour % 12 + (12 if match[3].casefold() == "p" else 0)
    else:
        hour, minute = int(match[4]), int(match[5] or 0)
    if hour > 23 or minute > 59:
        raise ValueError(f"\"{text.strip()}\" isn't a time. {TIME_HELP}")
    return f"{hour:02d}:{minute:02d}"


def parse_times(value: str | Iterable[Any]) -> tuple[str, ...]:
    """Times of day from "9 am, 18:00" or a list, sorted, without repeats."""
    items = re.split(r"[,;]", value) if isinstance(value, str) else [str(item) for item in value]
    times = sorted({parse_time(item) for item in items if item.strip()})
    if not times:
        raise ValueError(f"Enter at least one time for the scheduled tidy. {TIME_HELP}")
    return tuple(times)


def parse_days(value: Iterable[Any]) -> tuple[int, ...]:
    """Weekday numbers (Monday is 0) from names such as "mon" or "Friday"."""
    days: set[int] = set()
    for item in value:
        name = str(item).strip().casefold()[:3]
        if name not in DAY_NAMES:
            raise ValueError(f"\"{item}\" isn't a day of the week")
        days.add(DAY_NAMES.index(name))
    if not days:
        raise ValueError("Pick at least one day for the scheduled tidy")
    return tuple(sorted(days))


def _listed(items: Iterable[str]) -> str:
    names = list(items)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


@dataclass(frozen=True)
class TidySchedule:
    """``"schedule"`` in the settings file."""

    enabled: bool = False
    days: tuple[int, ...] = EVERY_DAY       # Monday is 0
    times: tuple[str, ...] = ("18:00",)     # "HH:MM", sorted
    catch_up: bool = True                   # tidy when the PC is next on after a missed time

    @classmethod
    def from_raw(cls, raw: Any) -> "TidySchedule":
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise ValueError("schedule must be an object")
        days = raw.get("days", list(DAY_NAMES))
        times = raw.get("times", ["18:00"])
        if not isinstance(days, list):
            raise ValueError("schedule.days must be a list of days, like [\"mon\", \"fri\"]")
        if not isinstance(times, (list, str)):
            raise ValueError("schedule.times must be a list of times, like [\"09:00\", \"18:00\"]")
        return cls(enabled=bool(raw.get("enabled", False)), days=parse_days(days), times=parse_times(times),
                   catch_up=bool(raw.get("catch_up", True)))

    def to_raw(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "days": [DAY_NAMES[day] for day in self.days], "times": list(self.times),
                "catch_up": self.catch_up}

    def describe(self) -> str:
        """In words, to follow "sorted": "every day at 18:00"."""
        if self.days == EVERY_DAY:
            days = "every day"
        elif self.days == WEEKDAYS:
            days = "on weekdays"
        elif self.days == WEEKEND:
            days = "at weekends"
        else:
            days = "on " + _listed(DAY_NAMES[day].title() for day in self.days)
        return f"{days} at {_listed(self.times)}"


def _slots_on(schedule: TidySchedule, day: date) -> list[datetime]:
    if day.weekday() not in schedule.days:
        return []
    return [datetime.combine(day, time(int(item[:2]), int(item[3:]))) for item in schedule.times]


def next_slot(schedule: TidySchedule, after: datetime) -> datetime | None:
    """The first scheduled moment later than ``after``."""
    for offset in range(8):  # eight, so a single weekday finds itself next week
        for slot in _slots_on(schedule, after.date() + timedelta(days=offset)):
            if slot > after:
                return slot
    return None


def last_slot(schedule: TidySchedule, before: datetime) -> datetime | None:
    """The latest scheduled moment not later than ``before``."""
    for offset in range(8):
        for slot in reversed(_slots_on(schedule, before.date() - timedelta(days=offset))):
            if slot <= before:
                return slot
    return None


def decide(schedule: TidySchedule, handled_until: datetime, now: datetime) -> str:
    """RUN a tidy that's due, SKIP one missed with catch-up off, or WAIT.

    However many times were missed, there's only ever one tidy to do.
    """
    slot = last_slot(schedule, now)
    if not schedule.enabled or slot is None or slot <= handled_until:
        return WAIT
    return RUN if schedule.catch_up or now - slot <= ON_TIME else SKIP


def parse_moment(text: str) -> datetime | None:
    """A moment saved with ``isoformat``, or None if there's no usable one."""
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def describe_moment(when: datetime, now: datetime) -> str:
    """Near ``now`` in words: "today at 18:00", "Friday at 09:00", "16 Nov at 18:00"."""
    days = (when.date() - now.date()).days
    if days == 0:
        day = "today"
    elif days == 1:
        day = "tomorrow"
    elif days == -1:
        day = "yesterday"
    elif abs(days) < 7:
        day = f"{when:%A}"
    else:
        day = f"{when.day} {when:%b}"
    return f"{day} at {when:%H:%M}"
