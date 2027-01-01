"""Keeps one council at work on paper while the app is open.

The council runs as its own program, so a problem in the app cannot stop a
trade from being looked after. The keeper only ever starts watch mode. It
leaves a council alone that somebody else started.
"""

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

WAITS = (5, 30, 120, 600)   # seconds to wait after the first, second, ... crash
GOOD_RUN = 1800             # a run this long makes earlier crashes forgotten
LOG = Path("logs") / "council_watch.log"
_ONE_THREAD = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")
_SYSTEM_REQUIRED = 1        # ES_SYSTEM_REQUIRED: starts the time to sleep again


def start_council(root) -> subprocess.Popen:
    """Start the council on paper. What it says goes into a log file."""
    log = Path(root) / LOG
    log.parent.mkdir(exist_ok=True)
    with open(log, "a", encoding="utf-8") as output:
        return subprocess.Popen(
            [sys.executable, "-u", "council.py", "watch"],
            cwd=root,
            env={**os.environ, **{name: "1" for name in _ONE_THREAD}},
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        )


def last_words(root) -> str:
    """The last line in the council's log."""
    try:
        lines = (Path(root) / LOG).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [line.strip() for line in lines.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _is_plugged_in() -> bool:
    status = (ctypes.c_ubyte * 12)()  # SYSTEM_POWER_STATUS, its first byte is the plug
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(status)) and status[0] == 1


def keep_computer_awake() -> None:
    """Ask Windows not to fall asleep now, while the computer is plugged in.

    A sleeping computer cannot look after a trade. The request holds for a
    moment only, so it has to be repeated, and it ends with the app. The
    screen may still go dark. On battery the computer may sleep as usual.
    """
    if hasattr(ctypes, "windll") and _is_plugged_in():
        ctypes.windll.kernel32.SetThreadExecutionState(_SYSTEM_REQUIRED)


class CouncilKeeper:
    def __init__(self, *, start, is_running, last_words, clock=time.monotonic, say=print):
        self._start = start              # () -> a started process
        self._is_running = is_running    # () -> does any council hold the lock?
        self._last_words = last_words    # () -> the last line of its log
        self._clock, self._say = clock, say
        self._child = None
        self._began = self._next_start = 0.0
        self._crashes = 0

    def look(self) -> None:
        """Start the council if none is at work. Call this every second."""
        now = self._clock()
        if self._child is not None:
            if self._child.poll() is None:
                return
            self._note_the_end(now)
        if now < self._next_start or self._is_running():
            return
        self._child, self._began = self._start(), now
        self._say("The council starts on paper.")

    def _note_the_end(self, now: float) -> None:
        self._child = None
        self._crashes = 1 if now - self._began >= GOOD_RUN else self._crashes + 1
        wait = WAITS[min(self._crashes, len(WAITS)) - 1]
        self._next_start = now + wait
        self._say(f"The council stopped: {self._last_words()} Next try in {wait} s.")

    def words(self) -> str:
        """What is being done to get the council to work, for the page."""
        if self._child is not None and self._child.poll() is None:
            return "The app has just started it."
        wait = self._next_start - self._clock()
        if self._crashes and wait > 0:
            minutes = round(wait / 60)
            when = f"{minutes} minutes" if minutes > 1 else "a minute"
            return (
                f"It stopped with the words: {self._last_words()}"
                f" The app tries again in less than {when}."
            )
        return "The app starts it in a moment."

    def stop(self, patience: float = 10.0) -> None:
        """End the council this keeper started, and no other one."""
        if self._child is None or self._child.poll() is not None:
            return
        try:
            self._child.wait(patience)  # Ctrl and C has reached it as well
        except subprocess.TimeoutExpired:
            self._child.terminate()
            self._child.wait(patience)
