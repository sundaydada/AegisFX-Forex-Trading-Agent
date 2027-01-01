"""One double click: the council starts, stays, and is never started twice."""

import ctypes
import http.client
import subprocess
from types import SimpleNamespace

import pytest

import council
from dashboard.live import run, server
from dashboard.live.server import AppServer
from services.worker import council_keeper
from services.worker.council_keeper import GOOD_RUN, WAITS, CouncilKeeper
from tests.live.helpers import serve


class Process:
    """A council that runs until told otherwise."""

    def __init__(self):
        self.code, self.ended = None, False

    def poll(self):
        return self.code

    def wait(self, patience=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("council", patience)
        return self.code

    def terminate(self):
        self.ended, self.code = True, 1


class Bench:
    def __init__(self):
        self.now, self.foreign, self.started, self.said = 1000.0, False, [], []
        self.keeper = CouncilKeeper(
            start=self.start, is_running=lambda: self.foreign, last_words=lambda: "a last word",
            clock=lambda: self.now, say=self.said.append,
        )

    def start(self):
        self.started.append(Process())
        return self.started[-1]

    def look_after(self, seconds):
        self.now += seconds
        self.keeper.look()
        return len(self.started)


@pytest.fixture
def bench():
    return Bench()


def test_it_starts_one_council_and_leaves_it_alone(bench):
    assert bench.look_after(0) == 1
    assert bench.look_after(1) == 1 and bench.look_after(3600) == 1


def test_a_council_that_somebody_else_started_is_left_alone(bench):
    bench.foreign = True
    assert bench.look_after(0) == 0
    bench.keeper.stop(patience=0)  # must not fail and must not end anything
    bench.foreign = False
    assert bench.look_after(1) == 1


def test_after_crashes_it_waits_longer_each_time(bench):
    bench.look_after(0)
    for wait in (*WAITS, WAITS[-1]):
        begun = len(bench.started)
        bench.started[-1].code = 1
        assert bench.look_after(1) == begun            # it notices the crash
        assert "a last word" in bench.keeper.words()
        assert bench.look_after(wait - 1) == begun     # and waits
        assert bench.look_after(1) == begun + 1        # then tries again
    assert "a last word" in bench.said[1]


def test_a_long_good_run_forgets_earlier_crashes(bench):
    bench.look_after(0)
    for _ in range(3):
        bench.started[-1].code = 1
        bench.look_after(1)
        bench.look_after(WAITS[-1])
    begun = len(bench.started)
    bench.now += GOOD_RUN
    bench.started[-1].code = 1
    bench.look_after(0)
    assert bench.look_after(WAITS[0]) == begun + 1


def test_it_ends_only_what_it_started(bench):
    bench.look_after(0)
    bench.keeper.stop(patience=0)
    assert bench.started[0].ended
    already_gone = Bench()
    already_gone.look_after(0)
    already_gone.started[0].code = 0
    already_gone.keeper.stop(patience=0)
    assert not already_gone.started[0].ended


def test_the_app_can_only_start_paper_trading(monkeypatch, tmp_path):
    asked = {}

    def popen(command, **options):
        asked.update(command=command, **options)

    monkeypatch.setattr(council_keeper.subprocess, "Popen", popen)
    council_keeper.start_council(tmp_path)
    assert asked["command"][-2:] == ["council.py", "watch"] and asked["cwd"] == tmp_path
    assert (tmp_path / "logs" / "council_watch.log").exists()


def test_the_last_words_come_from_the_log(tmp_path):
    assert council_keeper.last_words(tmp_path) == ""
    (tmp_path / "logs").mkdir()
    (tmp_path / council_keeper.LOG).write_text("one\n  two  \n\n", encoding="utf-8")
    assert council_keeper.last_words(tmp_path) == "two"


@pytest.mark.parametrize("plug, asked", [(1, ["stay awake"]), (0, []), (255, [])])
def test_the_computer_stays_awake_on_the_plug_but_not_on_battery(monkeypatch, plug, asked):
    """Windows says 1 for the plug, 0 for battery and 255 when it does not know."""
    calls = []

    class Kernel:
        def GetSystemPowerStatus(self, status):
            status[0] = plug
            return 1

        def SetThreadExecutionState(self, what):
            assert what == 1  # this once, and never for the screen
            calls.append("stay awake")

    windows = SimpleNamespace(c_ubyte=ctypes.c_ubyte, windll=SimpleNamespace(kernel32=Kernel()))
    monkeypatch.setattr(council_keeper, "ctypes", windows)
    council_keeper.keep_computer_awake()
    assert calls == asked


def test_on_other_systems_nothing_is_asked(monkeypatch):
    monkeypatch.setattr(council_keeper, "ctypes", SimpleNamespace())
    council_keeper.keep_computer_awake()


# Starting the app


class Asked(Exception):
    """Stands for something the test must not really do."""


@pytest.fixture
def app():
    running = AppServer({"/api/hello": lambda query: {"app": "AegisFX"}}, port=0)
    serve(running)
    yield running.server_address[1]
    running.shutdown()
    running.server_close()


def test_a_second_start_only_opens_the_window(app, monkeypatch):
    opened, said = [], []
    monkeypatch.setattr(run, "open_window", opened.append)
    monkeypatch.setattr(run, "build_answers", lambda keeper: pytest.fail("built twice"))
    run.run(port=app, say=said.append)
    assert opened == [f"http://127.0.0.1:{app}/"] and said == ["The app is already running."]
    run.run(port=app, window=False, say=said.append)
    assert len(opened) == 1


def test_another_program_on_the_port_is_not_mistaken_for_the_app(tmp_path, monkeypatch):
    other = AppServer({"/api/hello": lambda query: {"app": "something else"}}, port=0)
    serve(other)
    port = other.server_address[1]
    monkeypatch.setattr(run, "build_answers", lambda keeper: {})
    try:
        assert not run.is_app_there(port)
        with pytest.raises(SystemExit, match=f"Another program uses port {port}"):
            run.run(port=port, window=False, say=lambda words: None)
    finally:
        other.shutdown()
        other.server_close()
    assert not run.is_app_there(port)  # nobody answers any more


def test_a_run_serves_the_page_keeps_the_council_and_cleans_up(monkeypatch):
    """One whole run, with the council and the window replaced by notes."""
    seen = []

    class Keeper:
        def __init__(self, **parts):
            self.looks = 0

        def look(self):
            self.looks += 1
            if self.looks == 3:
                raise KeyboardInterrupt  # somebody presses Ctrl and C

        def words(self):
            return ""

        def stop(self):
            seen.append("council stopped")

    def open_window(address):
        port = int(address.rstrip("/").rsplit(":", 1)[1])
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/")
        seen.append(b"<title>AegisFX</title>" in connection.getresponse().read())
        connection.close()

    def today(query):
        seen.append("asked before the window opened")
        raise RuntimeError("no prices")  # must not keep the window from opening

    monkeypatch.setattr(council_keeper, "CouncilKeeper", Keeper)
    monkeypatch.setattr(run, "build_answers", lambda keeper: {"/api/today": today})
    monkeypatch.setattr(run, "open_window", open_window)
    monkeypatch.setattr(run, "is_app_there", lambda port: False)
    monkeypatch.setattr(run.time, "sleep", lambda seconds: None)
    run.run(port=0, say=lambda words: None)
    assert seen == ["asked before the window opened", True, "council stopped"]


@pytest.mark.parametrize("arguments, window", [(["app"], True), (["app", "--no-window"], False)])
def test_the_front_door_knows_the_app(monkeypatch, arguments, window):
    asked = {}
    monkeypatch.setattr(run, "run", lambda **options: asked.update(options))
    council.main(arguments)
    assert asked["window"] is window


def test_the_double_click_file_starts_the_app():
    text = (server.PAGE.parents[2] / "AegisFX.cmd").read_text(encoding="utf-8")
    lines = [line.strip() for line in text.splitlines() if not line.startswith("rem")]
    assert 'cd /d "%~dp0"' in lines and "python council.py app" in lines
    assert not any("practice" in line for line in lines)
