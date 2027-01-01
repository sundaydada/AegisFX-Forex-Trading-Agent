"""The server hands out the page and answers, and nothing else at all."""

import http.client
import json
import re
import socket
import sqlite3
from contextlib import closing

import pytest

from dashboard.live import server
from dashboard.live.server import AppServer, BadQuestion
from tests.live.helpers import PAID, serve


@pytest.fixture
def app(tmp_path):
    """A running server with made up answers. Yields (its port, what it said)."""
    page = tmp_path / "page"
    page.mkdir()
    (page / "index.html").write_text("<!doctype html>hello", encoding="utf-8")
    (page / "map.js").write_text("let x = 1;", encoding="utf-8")
    (page / "notes.txt").write_text("not for the browser", encoding="utf-8")
    (tmp_path / "secret.js").write_text("outside", encoding="utf-8")
    said = []

    def broken(query):
        raise RuntimeError("key 12345 is wrong")

    def picky(query):
        raise BadQuestion("unknown market")

    answers = {"/api/echo": lambda query: query, "/api/broken": broken, "/api/picky": picky}
    running = AppServer(answers, port=0, page=page, say=said.append)
    serve(running)
    yield running.server_address[1], said
    running.shutdown()
    running.server_close()


def ask(port, path, *, method="GET", host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
    reply = connection.getresponse()
    body = reply.read()
    connection.close()
    return reply, body


def test_many_windows_can_knock_while_the_server_is_busy():
    busy = AppServer({}, port=0)  # it does not answer anybody yet
    guests = [socket.create_connection(busy.server_address, timeout=5) for _ in range(40)]
    for guest in guests:
        guest.close()
    busy.server_close()


def test_it_serves_the_page_with_strict_rules_for_the_browser(app):
    reply, body = ask(app[0], "/")
    assert reply.status == 200 and body == b"<!doctype html>hello"
    rules = reply.getheader("Content-Security-Policy")
    assert "default-src 'none'" in rules and "script-src 'self'" in rules
    assert "unsafe" not in rules and "http" not in rules
    assert reply.getheader("Cache-Control") == "no-store"
    assert ask(app[0], "/map.js")[0].getheader("Content-Type").startswith("text/javascript")


@pytest.mark.parametrize(
    "path",
    ["/notes.txt", "/../secret.js", "/%2e%2e/secret.js", "/..%5csecret.js", "//secret.js",
     "/secret.js", "/.env", "/api", "/api/today/", "/C:/Windows/win.ini"],
)
def test_only_known_files_can_be_asked_for(app, path):
    assert ask(app[0], path)[0].status == 404


def test_answers_are_json_and_get_the_query(app):
    reply, body = ask(app[0], "/api/echo?market=SPX500_USD%3AUS&day=2024-05-22")
    assert reply.getheader("Content-Type") == "application/json"
    assert json.loads(body) == {"market": "SPX500_USD:US", "day": "2024-05-22"}


def test_another_web_site_cannot_ask_through_the_browser(app):
    """A page elsewhere can point its own name at this computer."""
    for host in ("evil.example", f"evil.example:{app[0]}", "127.0.0.1", ""):
        connection = http.client.HTTPConnection("127.0.0.1", app[0], timeout=5)
        connection.putrequest("GET", "/api/echo", skip_host=True)
        if host:
            connection.putheader("Host", host)
        connection.endheaders()
        assert connection.getresponse().status == 403
        connection.close()
    assert ask(app[0], "/", host=f"localhost:{app[0]}")[0].status == 200


def test_nothing_can_be_sent_to_it(app):
    for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
        assert ask(app[0], "/api/echo", method=method)[0].status == 501


def test_head_answers_without_a_body(app):
    reply, body = ask(app[0], "/", method="HEAD")
    assert reply.status == 200 and body == b"" and int(reply.getheader("Content-Length")) > 0


def test_a_problem_goes_to_the_log_and_not_to_the_page(app):
    port, said = app
    reply, body = ask(port, "/api/broken")
    assert reply.status == 500 and b"12345" not in body
    assert "key 12345 is wrong" in said[0]
    assert ask(port, "/api/picky") [0].status == 400
    assert len(said) == 1  # a wrong address is no problem of the app


def test_only_this_computer_can_reach_it(app):
    assert server.HOST == "127.0.0.1"


def test_a_second_app_cannot_share_the_port(app):
    with pytest.raises(OSError):
        AppServer({}, port=app[0])


def test_the_real_questions(world):
    answers = server.answers_from(world.sources())
    assert answers["/api/hello"]({}) == {"app": "AegisFX"}
    assert answers["/api/today"]({"market": PAID, "day": "2024-05-22"})["map"]["key"] == PAID
    assert answers["/api/trades"]({})["rows"] == []
    assert "entries" in answers["/api/diary"]({}) and "ready" in answers["/api/record"]({})
    for wrong in ({"market": "NOPE"}, {"day": "yesterday"}, {"day": "2024-13-01"}):
        with pytest.raises(BadQuestion):
            answers["/api/today"](wrong)


def _everything_in(journal) -> list:
    with closing(sqlite3.connect(journal)) as database:
        return list(database.iterdump())


def test_looking_changes_nothing(world):
    """The app only reads, whatever the page asks."""
    world.decide(2, "sold", support=-0.6)
    world.trade(world.mark(2))
    before = _everything_in(world.path)
    for answer in server.answers_from(world.sources()).values():
        answer({})
    assert _everything_in(world.path) == before


def test_the_page_brings_everything_it_needs():
    """No outside addresses, no code or style inside the page, no way in for text."""
    files = {file.name: file.read_text(encoding="utf-8") for file in server.PAGE.iterdir()}
    for name in re.findall(r'(?:src|href)="/([^"]+)"', files["index.html"]):
        assert name in files
    for name, text in files.items():
        outside = set(re.findall(r"https?://[^\s\"')]+", text)) - {"http://www.w3.org/2000/svg"}
        assert not outside, name
        for imported in re.findall(r'from "\./([^"]+)"', text):
            assert imported in files
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert risky not in text, name
    assert "<style" not in files["index.html"] and " style=" not in files["index.html"]
    assert re.findall(r"<script(?![^>]*src=)", files["index.html"]) == []
