"""Starts the app: the page, its window, and the council that works on paper.

python council.py app               open the window and keep the council at work
python council.py app --no-window   the same without a window

It runs until Ctrl and C, or until its black window is closed. The council
it started then stops too.
"""

import http.client
import json
import os
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

from brokers.oanda_market_data import OandaMarketData
from dashboard.live.facts import Sources
from dashboard.live.prices import PriceDesk
from dashboard.live.server import APP_NAME, HOST, PORT, AppServer, answers_from
from execution.council.history import PriceHistory
from execution.council.settings import load_settings
from services.worker import council_keeper, council_wiring

_BROWSERS = (  # these can show a page in a window of its own
    r"Microsoft\Edge\Application\msedge.exe",
    r"Google\Chrome\Application\chrome.exe",
)
_PROGRAM_FOLDERS = ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")
_WARM_UP_SECONDS = 4


def is_app_there(port: int = PORT) -> bool:
    """Does this app already answer on this computer?"""
    connection = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        connection.request("GET", "/api/hello")
        return json.load(connection.getresponse()).get("app") == APP_NAME
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def find_browser():
    """Edge or Chrome on this computer, or None."""
    for folder in _PROGRAM_FOLDERS:
        for browser in _BROWSERS:
            program = Path(os.environ.get(folder, "")) / browser
            if program.is_file():
                return program
    return None


def open_window(address: str) -> None:
    """The page in a window of its own, or else in the usual browser."""
    browser = find_browser()
    if browser:
        subprocess.Popen([str(browser), f"--app={address}"])
    else:
        webbrowser.open(address)


def build_answers(keeper) -> dict:
    """Everything the page may ask, from the real journal and live prices.

    The price reader has no way to place an order.
    """
    settings = load_settings()
    market_data = OandaMarketData(**council_wiring.read_credentials(), timeout=8)
    desk = PriceDesk(
        PriceHistory(), market_data, [market.instrument for market in settings.markets]
    )
    return answers_from(Sources(
        journal=council_wiring.ROOT / council_wiring.JOURNAL_NAME,
        settings=settings,
        prices=desk,
        is_running=council_wiring.is_council_running,
        help=keeper.words,
    ))


def _warm_up(answers: dict) -> None:
    """Ask for the first page before the window opens, so it opens complete."""

    def ask():
        try:
            answers["/api/today"]({})
        except Exception:
            pass  # the page asks again and shows what is wrong

    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    thread.join(_WARM_UP_SECONDS)


def run(*, window: bool = True, port: int = PORT, say=print) -> None:
    if is_app_there(port):
        say("The app is already running.")
        if window:
            open_window(f"http://{HOST}:{port}/")
        return

    root = council_wiring.ROOT
    keeper = council_keeper.CouncilKeeper(
        start=lambda: council_keeper.start_council(root),
        is_running=council_wiring.is_council_running,
        last_words=lambda: council_keeper.last_words(root),
        say=say,
    )
    answers = build_answers(keeper)
    try:
        server = AppServer(answers, port=port, say=say)
    except OSError as exc:
        raise SystemExit(f"Another program uses port {port}: {exc}") from exc
    threading.Thread(target=server.serve_forever, daemon=True).start()
    say(f"AegisFX is running at {server.address}")
    say("Keep this window open. Closing it stops the app and its council.")
    keeper.look()
    _warm_up(answers)
    if window:
        open_window(server.address)
    try:
        while True:
            keeper.look()
            council_keeper.keep_computer_awake()
            time.sleep(1)
    except KeyboardInterrupt:
        say("The app stops.")
    finally:
        server.shutdown()
        server.server_close()
        keeper.stop()
