"""The council's front door. Run it from the project folder.

python council.py app        open the app, which keeps the council at work on paper
python council.py watch      trade on paper with live prices, without the app
python council.py status     what it believes, plans and holds right now
python council.py review     read its latest evening review
python council.py replay     how this design did on past prices, by year
python council.py apprentice how the second apprentice's idea did on them
python council.py approve    allow practice orders, asks for your own words
python council.py practice   trade the OANDA practice account

Stop it at any time with Ctrl and C. It rebuilds what it knows from prices
when it starts again. See docs/council_engine.md.
"""

import argparse
import sys
from datetime import datetime, timezone

from execution.council import month_end
from execution.council.critic import judge_edge
from execution.council.history import PriceHistory
from execution.council.journal import Journal
from execution.council.replay import by_year, figures, pack, unpack
from execution.council.settings import load_settings
from services.worker import council_wiring as wiring
from services.worker.council_month_end import past_record


def _open_journal() -> Journal:
    path = wiring.ROOT / wiring.JOURNAL_NAME
    if not path.exists():
        raise SystemExit("There is no journal yet. Run: python council.py watch")
    return Journal(path, read_only=True)


def _say(words: str) -> None:
    print(words, flush=True)


def run(mode: str) -> None:
    worker, close = wiring.build(mode, say=_say)
    where = "on paper only" if mode == "watch" else "on the PRACTICE account"
    _say(f"The council is at work {where}. Stop with Ctrl and C.")
    try:
        worker.run()
    except KeyboardInterrupt:
        held = worker.journal.open_trades(mode)
        _say(f"Stopped. Open trades: {len(held)}.")
        if held and mode == "practice":
            _say(
                "Their stops stay at the broker. Start the council again soon,"
                " or close them by hand, because nothing else will close them."
            )
    finally:
        close()


def show_status(journal: Journal, say=_say) -> None:
    beat = journal.fact("heartbeat")
    if beat:
        seconds = (
            datetime.now(timezone.utc) - datetime.fromisoformat(beat)
        ).total_seconds()
        state = "at work" if seconds < 180 else "not running"
        say(f"The council is {state} in {journal.fact('mode')} mode.")
    currency = journal.fact("currency", "")
    say(
        f"Account {journal.fact('nav', 0):,.2f} {currency},"
        f" {journal.fact('drawdown', 0):.1%} below its highest value."
    )
    brake = journal.fact("brake")
    if brake and brake["size"] < 1:
        say(f"The critic is braking: {brake['reason']}.")
    say(f"Plan for {journal.fact('mind_day')}:")
    rows = sorted(journal.plan().values(), key=lambda r: (-r["risk"], -r["believed"]))
    for row in rows:
        if row["risk"] > 0:
            say(
                f"  {row['name']:28s} trust {row['trust']:4.0%}"
                f"   risks {row['risk']:.2%} of the account per trade"
            )
    say(f"  {sum(r['risk'] <= 0 for r in rows)} other markets have not earned any money.")
    held = journal.open_trades(journal.fact("mode", "watch"))
    say(f"Open trades: {len(held)}")
    for trade in held:
        word = "bought" if trade["side"] > 0 else "sold"
        say(
            f"  {trade['pair']} {word} {trade['units']:g} at"
            f" {trade['open_price']:g}, stop {trade['stop_price']:g}"
        )


def show_review(journal: Journal, say=_say) -> None:
    reviews = journal.reviews(limit=1)
    if not reviews:
        say("No review yet. The first one is written after a full day at work.")
        return
    say(f"Review of {reviews[0]['day']}\n")
    say(reviews[0]["story"])


def show_replay(journal: Journal, say=_say) -> None:
    replay = journal.fact("replay")
    if not replay:
        say("No replay yet. Run: python council.py watch")
        return
    say("This design replayed on past prices, after costs, inside all risk limits.")
    say("Its rules were chosen after seeing these years, so expect less from the future.")
    _show_years(replay, say)
    say(f"A year on average {_in_short(replay)}")
    edge = judge_edge(unpack(replay))
    if edge:
        say(edge.words)


def _show_years(record: dict, say) -> None:
    say("year     result   worst fall")
    for row in by_year(record):
        say(f"{row['year']}   {row['result']:+7.1%}   {row['worst_fall']:9.1%}")


def _in_short(record: dict) -> str:
    total = figures(record)
    return (
        f"{total['yearly']:+.1%}, worst fall {total['worst_fall']:.1%},"
        f" Sharpe {total['sharpe']:.2f}"
    )


def show_apprentice(record: dict, say=_say) -> None:
    """The second apprentice's idea, first on the years it was chosen on."""
    say("The month end idea on past prices, after costs, at its stake on paper.")
    _show_years(record, say)
    returns, last = unpack(record), month_end.CHOSEN_UP_TO
    years = returns.index.year
    say(f"A year on average, up to {last}: {_in_short(pack(returns[years <= last]))}")
    say(f"Since then, its exam:         {_in_short(pack(returns[years > last]))}")
    say("So few years of exam prove little. What counts is its trial on paper.")


def approve(journal: Journal, settings, *, ask=input, say=_say) -> bool:
    """Record the operator's own approval for one design version."""
    say(f"This allows design {settings.design_version} to trade the OANDA PRACTICE")
    say("account by itself: stock index, commodity and currency contracts,")
    say("inside the risk rules this project already has. Real money stays blocked.")
    say(f'To approve, type exactly: {wiring.APPROVAL_WORDS}')
    if ask("> ").strip() != wiring.APPROVAL_WORDS:
        say("Not approved. Nothing was changed.")
        return False
    journal.set_fact(
        "practice_approval",
        {
            "design_version": settings.design_version,
            "moment": datetime.now(timezone.utc),
            "words": wiring.APPROVAL_WORDS,
        },
    )
    say("Approved and written down.")
    for item in wiring.missing_for_practice(journal, settings):
        say(f"Still missing: {item}")
    return True


def main(arguments=None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "what",
        choices=[
            "app", "watch", "practice", "status", "review", "replay", "apprentice",
            "approve",
        ],
    )
    parser.add_argument(
        "--no-window", action="store_true", help="only for app: do not open its window"
    )
    chosen = parser.parse_args(arguments)
    what = chosen.what
    if what == "app":
        from dashboard.live.run import run as run_app  # only the app needs this

        run_app(window=not chosen.no_window, say=_say)
        return
    if what in ("watch", "practice"):
        run(what)
        return
    if what == "apprentice":
        try:
            show_apprentice(past_record(load_settings(), PriceHistory()))
        except RuntimeError as exc:
            raise SystemExit(f"This needs stored prices and the bond yields, but {exc}.")
        return
    if what == "approve":
        journal = Journal(wiring.ROOT / wiring.JOURNAL_NAME)
        try:
            approve(journal, load_settings())
        finally:
            journal.close()
        return
    journal = _open_journal()
    try:
        {"status": show_status, "review": show_review, "replay": show_replay}[what](
            journal
        )
    finally:
        journal.close()


if __name__ == "__main__":
    sys.exit(main())
