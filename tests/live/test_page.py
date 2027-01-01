"""The page in a real browser, used like a person would use it.

The browser runs without a window. page_walk.js presses the buttons, moves
the mouse, opens every page and writes down what it saw. All data is made up
and the browser cannot reach any other computer. Without Edge or Chrome on
this computer these tests are skipped.
"""

import html
import json
import re
import shutil
import subprocess
import threading
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from dashboard.live import facts
from dashboard.live.run import find_browser
from dashboard.live.server import PAGE, AppServer, answers_from
from execution.council.replay import pack
from tests.council.helpers import known_at
from tests.live.helpers import PAID, World, month_end_at_work, serve

_DAY = timedelta(days=1)
_CHANGES = {   # file of the page: (what is there, what the copy for the visit gets)
    "index.html": [
        ('<script type="module" src="/app.js">', '<script type="module" src="/page_walk.js"></script>\n  <script type="module" src="/app.js">'),
        # The browser waits for this picture, so it stays until the walk is over.
        ("</body>", '<img src="/api/wait" alt="" hidden></body>'),
    ],
    "app.js": [("LIVE = 5000, IDLE = 10000", "LIVE = 400, IDLE = 400")],
    "map.js": [("WALK_THE_DAY = 9000", "WALK_THE_DAY = 1600")],
}


def _a_morning_at_work(world: World, plan: dict) -> None:
    """A trade yesterday, one that is open now, a diary and a track record.

    The second apprentice has worked too, so its table has something to show.
    """
    month_end_at_work(world)
    world.journal.save_plan(world.day - _DAY, plan)
    world.decide(2, "bought", support=0.6, days_ago=1)
    world.trade(
        world.mark(2) - _DAY, closed=world.mark(5) - _DAY, side=1, profit=40.0,
        price=5000.0, day=world.day - _DAY,
    )
    for slot, action, support in ((1, "waits", -0.2), (2, "waits", -0.3), (3, "sold", -0.6), (4, "holds", -0.7)):
        world.decide(slot, action, support=support)
    price = float(known_at(world.desk.candles["SPX500_USD"], world.mark(3)).close[-1])
    world.trade(world.mark(3) + timedelta(seconds=5), price=price)
    for day in ("2024-05-20", "2024-05-21"):
        world.journal.save_review(
            day, written=world.now, facts={"gaps": {}},
            story="What happened\nNothing.\n\nTomorrow\nWe will see.",
        )
    # Good years on past prices, and then two bad ones, so the council has doubts.
    days = pd.bdate_range("2018-01-01", "2024-05-21")
    returns = np.random.default_rng(3).normal(0.0004, 0.004, len(days))
    returns[days > "2022-05-21"] -= 0.0008
    world.journal.set_fact("replay", pack(pd.Series(returns, index=days)))
    world.journal.set_fact("trust_by_month", {
        "months": ["2024-03", "2024-04", "2024-05"], "trust": {PAID: [0.5, 0.5, 0.9]},
    })


@pytest.fixture(scope="module")
def visit(tmp_path_factory, learned):
    """(what the visitor saw, what the server had answered, what it complained about)"""
    browser = find_browser()
    if browser is None:
        pytest.skip("no Edge or Chrome on this computer")
    folder = tmp_path_factory.mktemp("page")
    world = World(folder, *learned)
    _a_morning_at_work(world, learned[1])
    page = Path(shutil.copytree(PAGE, folder / "page"))
    shutil.copy(Path(__file__).with_name("page_walk.js"), page)
    for name, changes in _CHANGES.items():
        text = (page / name).read_text(encoding="utf-8")
        for old, new in changes:
            assert text.count(old) == 1, f"{name} has changed, there is no {old}"
            text = text.replace(old, new)
        (page / name).write_text(text, encoding="utf-8")
    walked = threading.Event()
    answers = answers_from(world.sources())
    answers["/api/wait"] = lambda query: walked.wait(45)
    answers["/api/walked"] = lambda query: walked.set()
    complaints = []
    server = AppServer(answers, port=0, page=page, say=complaints.append)
    serve(server)
    try:
        done = subprocess.run(
            [
                str(browser), "--headless=new", "--dump-dom",
                f"--user-data-dir={folder / 'browser'}", "--no-first-run",
                "--disable-sync",  # or its first question hides the page after a while
                "--disable-extensions", "--window-size=1280,720",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", server.address,
            ],
            capture_output=True, timeout=90, encoding="utf-8", errors="replace",
        )
        answer = facts.today(world.sources())
    finally:
        server.shutdown()
        server.server_close()
        world.journal.close()
    notes = re.search(r'<pre id="notes">(.*?)</pre>', done.stdout, re.DOTALL)
    assert notes, f"The visitor left no notes. {done.stdout[-500:]} {done.stderr[-500:]}"
    return json.loads(html.unescape(notes[1])), answer, complaints


@pytest.fixture(scope="module")
def saw(visit):
    return visit[0]


def test_nothing_goes_wrong_on_the_way(visit):
    saw, _, complaints = visit
    assert complaints == []
    assert saw["problems"] == []
    assert "stuck" not in saw, saw.get("stuck")


def test_the_first_page_shows_what_the_server_said(visit):
    saw, answer, _ = visit
    first, picture = saw["first"], answer["map"]
    assert first["headline"] == list(answer["headline"])
    assert first["headline"][0] == "The council expects the S&P 500 to fall today."
    assert first["status"] == "At work on paper"
    assert first["account"].endswith(answer["money"]["words"])
    assert first["tabs"] == ["S&P 500"] and first["others"] == ["1 more", "Euro against US dollar"]
    assert first["notices"] == 0 and first["waiting"] == ""
    assert first["contours"] == 2 * len(picture["seats"])
    assert first["votes"] == len(picture["votes"]) == 5
    assert first["stops"] and first["stops"][0].startswith("stop ")
    (card,) = first["cards"]
    assert card[0] == "S&P 500" and card[2:] == answer["trades"][0]["lines"]
    assert len(first["log"]) == len(answer["log"])
    assert first["markets"] == ["S&P 500", "Euro against US dollar"]


def test_the_countdown_follows_the_clock_of_the_server(saw):
    """The made up morning lies years back, and still the next vote is in 20 minutes."""
    assert saw["first"]["vote"]["did"].startswith("Next vote in 20 minutes. At 12:00 pm it ")


def test_every_point_is_drawn_at_its_price_and_time(visit):
    saw, answer, _ = visit
    drawn, picture = saw["drawn"], answer["map"]
    (one, high), (other, low) = drawn["ticks"][-1], drawn["ticks"][0]

    def price_at(y):
        return one + (y - high) / (low - high) * (other - one)

    pixel = abs((one - other) / (low - high))
    assert price_at(drawn["here"][1]) == pytest.approx(picture["track"][-1][1], abs=pixel)
    left, _, width, _ = drawn["frame"]
    for vote, (x, y) in zip(picture["votes"], drawn["marks"], strict=True):
        assert price_at(y) == pytest.approx(vote["price"], abs=pixel)
        assert x == pytest.approx(left + width * vote["slot"] / picture["slots"], abs=1)
    assert drawn["flag"] == f"{picture['track'][-1][1]:,.1f}"
    assert len(drawn["gate"]) == len(picture["next"]["ranges"]) - 1
    for price, y in drawn["gate"]:   # where the next vote changes its mind
        assert price_at(y) == pytest.approx(price, abs=0.5 + pixel)
    assert sum(drawn["gateAt"]) / 2 == pytest.approx(left + width * 5 / picture["slots"], abs=1)


def test_the_chamber_seats_every_vote_on_its_side(visit):
    saw, answer, _ = visit
    vote, live = saw["first"]["vote"], answer["map"]["live"]
    assert vote["title"] == "If it voted now"
    for word, letter in (("sell", "s"), ("buy", "b"), ("none", ".")):
        assert vote[word] == live["holds"].count(letter)
    assert vote["share"] == f"{int(100 * max(live['selling'], live['buying']) + 1e-6)}%"
    sellers, others = saw["sides"]
    assert sellers < others  # those who vote to sell sit on the left


def test_mouse_and_keys_look_back_at_earlier_votes(visit):
    saw, answer, _ = visit
    assert saw["hover"]["title"] == "The vote at 10:30 am"
    assert saw["hover"]["did"] == "It waits."
    assert saw["hover"]["sell"] == answer["map"]["votes"][2]["holds"].count("s")
    assert saw["keys"]["title"] == "The vote at 11:00 am"
    assert saw["keys"]["did"].startswith("Sold at ")
    assert saw["left"] == saw["escape"] == saw["first"]["vote"]


def test_pointing_at_a_member_shows_its_two_lines(visit):
    saw, answer, _ = visit
    assert saw["seat"] == {"words": answer["map"]["seats"][1]["words"], "chosen": ["1", "1"]}
    assert saw["seatLeft"] == {"words": answer["map"]["rules"], "chosen": 0}


def test_the_day_can_be_played_and_stopped(saw):
    assert saw["earlyPlay"] == "Stop"
    assert saw["stopped"] == ["Play the day", "If it voted now"]
    assert saw["play"]["button"] == "Stop"
    hours = ["10:00 am", "10:30 am", "11:00 am", "11:30 am"]
    assert [t for t in saw["play"]["titles"] if t != "If it voted now"] == [
        "The open", *(f"The vote at {hour}" for hour in hours),
    ]
    assert saw["play"]["middle"].startswith("The vote at ")  # then another market was chosen
    assert saw["other"]["play"] == "Play the day"


def test_the_map_can_be_changed_to_night_and_back(saw):
    assert sorted(saw["light"]) == [["day", "Night"], ["night", "Day"]]


def test_another_market_can_be_chosen(saw):
    assert saw["other"]["asking"] == "asking"  # the click shows at once
    assert saw["other"]["address"] == "#/today/EUR_USD%3ALON"
    assert saw["other"]["vote"]["did"] == "This day is over."
    assert saw["other"]["gate"] == [] and saw["other"]["contours"] > 0


def test_without_a_map_nothing_of_the_map_before_stays(saw):
    assert saw["noMap"] == {
        "words": "There is no plan for that day.", "date": "",
        "map": False, "chamber": False, "votes": False, "cards": True,
    }


def test_the_map_is_explained_on_the_page(saw):
    assert saw["help"] == {"open": True, "points": 6}


def test_the_list_of_trades_leads_to_the_map_of_that_day(saw):
    trades = saw["trades"]
    assert trades["title"] == "One finished trade. It gained 40 CAD. One more is open."
    assert trades["hidden"] and trades["current"] == ["Trades"]
    assert [row[2] for row in trades["rows"][:2]] == ["sold 2", "bought 2"]
    assert trades["rows"][1][5] == "+40.00"
    assert trades["parts"] == ["The second apprentice, month by month"]
    assert trades["rows"][2:] == [
        ["May 2024", "bought one stock index", "On average they were 2.1% behind a ten year bond.", "0.00 so far"],
        ["April 2024", "sold two stock indices and bought one",
         "On average they were 1.0% ahead of a ten year bond.", "+90.00"],
    ]
    before = saw["dayBefore"]
    assert before["address"] == "#/today/SPX500_USD%3AUS/2024-05-21"
    assert before["vote"]["did"] == "This day is over."
    assert before["gate"] == [] and before["fog"] == 0


def test_the_diary_opens_at_the_latest_evening(saw):
    assert saw["diary"]["title"] == "Tuesday, May 21, 2024"
    assert saw["diary"]["parts"] == ["What happened", "Tomorrow"]
    assert saw["diary"]["current"] == ["Tuesday, May 21, 2024"]
    assert len(saw["diary"]["evenings"]) == 2


def test_the_record_draws_its_three_figures(saw):
    record = saw["record"]
    assert record["title"].startswith("Two days on paper so far, since May 21, 2024.")
    fan, history, heat = record["readings"]
    assert "nine of ten stretches" in fan and "The account: +0.04%." in fan
    assert history.startswith("May 2024: 100 at the start had become ")
    assert heat == "May 2024: S&P 500 90%."
    assert record["years"] == ["2018", "2019", "2020", "2021", "2022", "2023", "2024"]
    assert record["trust"] == 2 and record["names"] == ["S&P 500"]  # two equal months are one block
    assert record["missing"] == 3


def test_the_doubt_on_the_first_page_leads_to_the_whole_story(visit):
    saw, answer, _ = visit
    assert "lost money in the last two years" in answer["doubt"]
    assert saw["first"]["doubt"] == f"{answer['doubt']} See the track record"
    # The walk opened the track record by pressing this link.
    assert saw["record"]["address"] == "#/record" and saw["record"]["notices"] == 1


def test_a_bad_address_and_a_missing_app_are_no_dead_ends(saw):
    assert saw["badAddress"] == {"lost": False, "body": ""}
    assert saw["gone"]["words"].startswith("The app is not running any more. Start AegisFX again")
    assert saw["gone"]["headline"] == saw["first"]["headline"][0]  # the last news stay
    assert saw["failed"]["words"].startswith("The app could not answer just now.")


# The small helpers for drawing


def test_steps_are_round_and_cover_the_range(saw):
    ten, prices, shares = saw["numbers"]["steps"]
    assert ten == {"size": 2, "found": [0, 2, 4, 6, 8, 10]}
    assert prices["size"] == 100 and prices["found"] == [7100, 7200, 7300]
    assert shares["size"] == pytest.approx(0.02)
    assert shares["found"] == pytest.approx([-0.02, 0, 0.02, 0.04])


def test_smooth_lines_never_leave_the_points_they_connect(saw):
    assert saw["numbers"]["height"] == [5, 20, 40]
    assert saw["numbers"]["smooth"]["low"] >= -0.01 and saw["numbers"]["smooth"]["high"] <= 40.01


def test_results_have_a_sign_and_zero_has_none(saw):
    assert saw["numbers"]["signed"] == ["+12.3", "\u221212.35%", "0.00", "0"]


def test_every_member_gets_a_place_of_its_own(saw):
    for count, places in zip((1, 20, 96, 97), saw["numbers"]["places"], strict=True):
        assert len(places) == count
        assert all(0 < x < 320 and 0 < y < 178 for x, y in places)
        apart = [
            np.hypot(a[0] - b[0], a[1] - b[1])
            for i, a in enumerate(places) for b in places[:i]
        ]
        assert min(apart, default=99) > 9


# What the files may not contain


@pytest.mark.parametrize("file", sorted(PAGE.iterdir()), ids=lambda file: file.name)
def test_the_page_loads_nothing_from_outside_and_never_runs_text_as_code(file):
    text = file.read_text(encoding="utf-8").replace("http://www.w3.org/2000/svg", "")
    for forbidden in ("http:", "https:", "innerHTML", "insertAdjacentHTML", "eval(", " style="):
        assert forbidden not in text
