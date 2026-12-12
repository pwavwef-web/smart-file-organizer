"""A small animation engine on top of Tk's ``after`` loop.

Two kinds of motion:

* tweens — short transitions (a page sliding in, a number counting up) that
  run on one shared ~60 fps frame loop and stop when they finish;
* ambient — slow decorative loops (the drifting aurora, the floating
  mascot) that only run while the window is in front, so a minimized app
  sorting files all day costs nothing.

Everything jumps straight to its end state when animations are off (the
Windows "Show animations" setting or the app's own switch).
"""
from __future__ import annotations

import os
import re
import time
import tkinter as tk
from typing import Callable

Step = Callable[[float], None]


def linear(t: float) -> float:
    return t


def ease_out_cubic(t: float) -> float:
    return 1 - (1 - t) ** 3


def ease_out_quint(t: float) -> float:
    return 1 - (1 - t) ** 5


def ease_in_out_cubic(t: float) -> float:
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def ease_out_back(t: float) -> float:
    overshoot = 1.55
    t -= 1
    return 1 + (overshoot + 1) * t ** 3 + overshoot * t ** 2


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def system_animations() -> bool:
    """Whether Windows' "Animation effects" accessibility setting is on."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):  # SPI_GETCLIENTAREAANIMATION
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


_NUMBER = re.compile(r"^(-?[\d,]*\.?\d+)(.*)$")


def number_tween(old: str, new: str) -> Callable[[float], str] | None:
    """Text that counts from one figure to another ("12" → "48", "1.5 MB" → "3.0 MB").

    None when the two don't share a unit, so the caller just swaps the text.
    """
    first, second = _NUMBER.match(old.strip()), _NUMBER.match(new.strip())
    if not first or not second or first.group(2) != second.group(2) or old.strip() == new.strip():
        return None
    try:
        start = float(first.group(1).replace(",", ""))
        end = float(second.group(1).replace(",", ""))
    except ValueError:
        return None
    digits = second.group(1)
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    commas = "," in digits or abs(end) >= 1000
    suffix = second.group(2)

    def text(t: float) -> str:
        if t >= 1:
            return new
        value = start + (end - start) * t
        return (f"{value:,.{decimals}f}" if commas else f"{value:.{decimals}f}") + suffix

    return text


class Motion:
    FRAME_MS = 15
    AMBIENT_MS = 42  # ~24 fps is plenty for slow drifting things
    IDLE_MS = 600

    def __init__(self, root: tk.Misc, *, enabled: bool = True) -> None:
        self.root = root
        self.system_enabled = system_animations()
        self.user_enabled = enabled
        self._tweens: dict[str, list] = {}
        self._job: str | None = None
        self._ambient: dict[str, Callable[[float | None], None]] = {}
        self._ambient_job: str | None = None
        self._ambient_running = False
        self._start = time.perf_counter()
        self._alive = True

    @property
    def enabled(self) -> bool:
        return self.user_enabled and self.system_enabled

    def set_enabled(self, enabled: bool) -> None:
        self.user_enabled = enabled
        if not self.enabled:
            self.finish_all()

    # ------------------------------------------------------------- tweens
    def tween(self, key: str, duration_ms: float, step: Step, *, ease: Callable[[float], float] = ease_out_cubic,
              done: Callable[[], None] | None = None, delay_ms: float = 0) -> None:
        """Call ``step`` with an eased 0→1 value until the duration passes.

        A new tween with the same key replaces the old one mid-flight. The
        clock starts on the first frame, so work done right after starting a
        tween (laying out a page, say) doesn't eat the animation.
        """
        self._tweens.pop(key, None)
        if not self.enabled or duration_ms <= 0 or not self._alive:
            step(1.0)
            if done:
                done()
            return
        step(ease(0.0))
        self._tweens[key] = [None, duration_ms / 1000, step, ease, done, delay_ms / 1000]
        self._kick()

    def running(self, key: str) -> bool:
        return key in self._tweens

    def cancel(self, key: str, *, finish: bool = False) -> None:
        entry = self._tweens.pop(key, None)
        if entry and finish:
            self._safe(entry[2], 1.0)
            if entry[4]:
                entry[4]()

    def finish_all(self) -> None:
        for key in list(self._tweens):
            self.cancel(key, finish=True)

    def _kick(self) -> None:
        if self._job is None and self._alive:
            try:
                self._job = self.root.after(self.FRAME_MS, self._frame)
            except tk.TclError:
                self._alive = False

    @staticmethod
    def _safe(step: Step, value: float) -> bool:
        try:
            step(value)
            return True
        except tk.TclError:  # the widget went away mid-animation
            return False

    def _frame(self) -> None:
        self._job = None
        now = time.perf_counter()
        for key, entry in list(self._tweens.items()):
            start, duration, step, ease, done, delay = entry
            if start is None:
                entry[0] = start = now + delay
            if now <= start:
                continue
            t = min(1.0, (now - start) / duration)
            alive = self._safe(step, ease(t))
            if t >= 1.0 or not alive:
                if self._tweens.get(key) is entry:
                    del self._tweens[key]
                if done and alive:
                    done()
        if self._tweens:
            self._kick()

    # ------------------------------------------------------------ ambient
    def ambient(self, key: str, frame: Callable[[float | None], None]) -> None:
        """Register a decorative loop. It gets seconds since start, or None
        once when the window stops being visible (time to rest)."""
        self._ambient[key] = frame
        if self._ambient_job is None and self._alive:
            self._ambient_job = self.root.after(self.AMBIENT_MS, self._ambient_frame)

    def _window_active(self) -> bool:
        try:
            if self.root.state() in ("iconic", "withdrawn"):
                return False
        except tk.TclError:
            return False
        if os.name != "nt":
            return True
        try:
            import ctypes

            user32 = ctypes.windll.user32
            ours = user32.GetParent(self.root.winfo_id())
            front = user32.GetForegroundWindow()
            return bool(front) and (front == ours or user32.GetAncestor(front, 3) == ours)  # GA_ROOTOWNER
        except (AttributeError, OSError, tk.TclError):
            return True

    def _ambient_frame(self) -> None:
        self._ambient_job = None
        if not self._alive:
            return
        active = self.enabled and self._window_active()
        if active:
            now = time.perf_counter() - self._start
            for frame in list(self._ambient.values()):
                try:
                    frame(now)
                except tk.TclError:
                    pass
        elif self._ambient_running:
            for frame in list(self._ambient.values()):
                try:
                    frame(None)
                except tk.TclError:
                    pass
        self._ambient_running = active
        try:
            self._ambient_job = self.root.after(self.AMBIENT_MS if active else self.IDLE_MS, self._ambient_frame)
        except tk.TclError:
            self._alive = False

    def stop(self) -> None:
        self._alive = False
        for job in (self._job, self._ambient_job):
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self._job = self._ambient_job = None
        self._tweens.clear()
        self._ambient.clear()
