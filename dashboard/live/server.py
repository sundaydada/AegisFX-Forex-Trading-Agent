"""A small web server that hands the app to a browser on this computer.

It answers questions and does nothing else: there is no address that would
change, start or stop anything. It listens on 127.0.0.1, which no other
computer can reach, and it turns away requests that a web page from
somewhere else tries to send through the browser.
"""

import json
import socket
import socketserver
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from dashboard.live import facts, past

HOST = "127.0.0.1"
PORT = 8600
PAGE = Path(__file__).parent / "page"
APP_NAME = "AegisFX"
_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
_HEADERS = {
    # Nothing may be loaded from another place, and no other site may show us.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
        " connect-src 'self'; base-uri 'none'; form-action 'none';"
        " frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class BadQuestion(ValueError):
    """The address asks for something that does not exist."""


def answers_from(sources) -> dict:
    """Every question the page may ask, as {path: function of the query}."""

    def today(query):
        return facts.today(sources, *_market_and_day(query, sources.settings))

    return {
        "/api/hello": lambda query: {"app": APP_NAME},
        "/api/today": today,
        "/api/trades": lambda query: past.trades(sources),
        "/api/diary": lambda query: past.diary(sources),
        "/api/record": lambda query: past.record(sources),
    }


def _market_and_day(query: dict, settings) -> tuple:
    key, day = query.get("market") or None, query.get("day") or None
    if key and all(market.key != key for market in settings.markets):
        raise BadQuestion("unknown market")
    if day:
        try:
            day = str(date.fromisoformat(day))
        except ValueError as exc:
            raise BadQuestion("unknown day") from exc
    return key, day


class _Handler(BaseHTTPRequestHandler):
    server_version, sys_version = APP_NAME, ""
    protocol_version = "HTTP/1.1"
    timeout = 60  # seconds until an idle connection is closed

    def do_GET(self):
        self._answer()

    def do_HEAD(self):
        self._answer()

    def _answer(self) -> None:
        if self.headers.get("Host") not in self.server.names:
            self._send(HTTPStatus.FORBIDDEN, b"This address is not ours.")
            return
        address = urlsplit(self.path)
        ask = self.server.answers.get(address.path)
        if ask is None:
            self._send_file(address.path)
            return
        try:
            answer = ask(dict(parse_qsl(address.query)))
            body = json.dumps(answer, allow_nan=False).encode("utf-8")
        except BadQuestion as exc:
            self._send(HTTPStatus.BAD_REQUEST, str(exc).encode("utf-8"))
        except Exception as exc:
            # The page shows a plain message. The details are for the log.
            self.server.say(f"Could not answer {address.path}: {exc!r}")
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, b"The app has a problem.")
        else:
            self._send(HTTPStatus.OK, body, "application/json")

    def _send_file(self, path: str) -> None:
        file = self.server.files.get("/index.html" if path == "/" else path)
        if file is None:
            self._send(HTTPStatus.NOT_FOUND, b"There is nothing here.")
        else:
            self._send(HTTPStatus.OK, file.read_bytes(), _TYPES[file.suffix])

    def _send(self, status, body: bytes, kind: str = "text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in _HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, *ignored) -> None:
        """Not every request is worth a line."""


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128     # with the usual 5, a busy moment would turn windows away
    allow_reuse_address = False  # on Windows two programs could share the port

    def __init__(self, answers: dict, *, port: int = PORT, page=PAGE, say=print):
        self.answers, self.say = answers, say
        # Only files that are there now can be asked for, whatever the address.
        self.files = {
            f"/{file.name}": file for file in Path(page).iterdir() if file.suffix in _TYPES
        }
        super().__init__((HOST, port), _Handler)
        port = self.server_address[1]
        self.names = {f"{HOST}:{port}", f"localhost:{port}"}
        self.address = f"http://{HOST}:{port}/"

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer would look up a name for the address, which can take seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def handle_error(self, request, client_address) -> None:
        """A page that was closed in the middle of an answer is no problem."""
