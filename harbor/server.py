"""The web server: the two menu pages, the control page, and the way keys come in from outside.

GET  /1, /2 ...      the menu of a screen, for the monitors
GET  /               the control page
GET  /api/history    what was played. ?days=7 for the last seven days
GET  /history.csv    all of it, as a spreadsheet
GET  /settings       the settings page
GET  /api/settings   what is in harbor.toml; POST changes some of it: {"menu": {"price": "$5"}, "screens": {"1": {"address": 1001}}}
GET  /events         server-sent events: the whole state after every change
POST /api/key        {"screen": 1, "key": "up"}  or  {"terminal": 1, "key": "up"}
GET  /keyserver      the key server test page; /keyserver-report.txt is its report
GET  /api/keyserver  what that page shows; POST carries out what its buttons ask for
POST /api/check      {}: compare the menu with the drive again
"""
import json
import mimetypes
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .catalog import COVERS, Catalog
from .config import ROOT
from .kstest import KeyServerTest
from .screen import GAMES_CHANGED, KEYS, LOST

WEB = ROOT / "harbor" / "web"
PING_SECONDS = 15
mimetypes.add_type("font/woff2", ".woff2")          # not in every system's list


class Hub:
    """The state the pages show. changed() wakes every connected page."""

    def __init__(self, config, games):
        self.config = config
        self.condition = threading.Condition()
        self.version, self.lines = 0, []
        self.catalog = Catalog(games, config.menu["hide_empty"], log=self.log)
        self.catalog.changed = self.games_changed
        self.screens, self.gamecube, self.keyserver, self.history = [], None, None, None      # these are filled in by app.py
        self.settings, self.kiosk = None, None          # no kiosk: the menus aren't opened on the monitors
        self.tester = KeyServerTest(self)
        self.run = uuid.uuid4().hex         # a new one per start, so pages know when to reload

    def changed(self):
        with self.condition:
            self.version += 1
            self.condition.notify_all()

    def log(self, text):
        line = time.strftime("%H:%M:%S  ") + text
        with self.condition:
            print(line, flush=True)
            self.lines = self.lines[-199:] + [line]
        self.changed()

    def snapshot(self):
        return {"run": self.run, "screens": [s.snapshot() for s in self.screens], "log": self.lines[-60:],
                "gamecube": self.gamecube.status, "keyserver": self.keyserver.status, "games": self.catalog.snapshot(),
                "history": self.history.version, "settings": self.settings.status()}

    def games_changed(self):
        for s in self.screens:
            s.press(GAMES_CHANGED)
        self.changed()

    def watch_files(self):
        while True:
            time.sleep(2)
            self.catalog.reload()
            self.settings.check()

    def lost(self, slot):
        """The game on a GameCube is gone."""
        for s in self.screens:
            if s.config.gamecube_slot == slot:
                s.press(LOST)

    def press(self, message):
        """Handle a key message. Returns an error text, or None."""
        key, number, terminal = (message.get(k) for k in ("key", "screen", "terminal"))
        if key not in KEYS:
            return "key has to be one of: " + ", ".join(KEYS)
        if self.tester.on:
            return "the key server is being tested"
        for s in self.screens:
            if number == s.number or (number is None and terminal == s.config.terminal):
                s.press(key)
                return None
        return "there is no such screen or terminal"

    def menu(self):
        m = self.config.menu
        return {"play_time": m["play_time"].replace("{minutes}", str(m["play_minutes"])),
                "price": m["price"], "stretch": m["stretch"],
                **self.catalog.describe([s.game for s in self.screens if s.game])}


class Handler(BaseHTTPRequestHandler):
    hub = None                              # set by make_server()

    def log_message(self, *_):
        pass

    def _send(self, status, body, kind, save_as=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        if save_as:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % save_as)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, value):
        self._send(status, value, "application/json")

    def _file(self, path):
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self._send(200, path.read_bytes(), kind + ("; charset=utf-8" if kind.startswith("text/") else ""))

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/":
            return self._file(WEB / "control.html")
        if re.fullmatch(r"/\d+", path) and 1 <= int(path[1:]) <= len(self.hub.screens):
            return self._file(WEB / "screen.html")
        if path == "/events":
            return self._events()
        if path == "/api/menu":
            return self._json(200, self.hub.menu())
        if path == "/settings":
            return self._file(WEB / "settings.html")
        if path == "/api/settings":
            return self._json(200, self.hub.settings.state())
        if path == "/keyserver":
            return self._file(WEB / "keyserver.html")
        if path == "/api/keyserver":
            return self._json(200, self.hub.tester.state())
        if path == "/keyserver-report.txt":
            return self._send(200, self.hub.tester.report().encode(), "text/plain; charset=utf-8",
                              time.strftime("harbor-keyserver-%Y-%m-%d-%H%M.txt"))
        if path == "/api/history":
            days = re.fullmatch(r"days=(\d{1,4})", query)
            return self._json(200, self.hub.history.summary(int(days[1]) if days else 0))
        if path == "/history.csv":
            return self._send(200, self.hub.history.spreadsheet(), "text/csv; charset=utf-8",
                              time.strftime("harbor-history-%Y-%m-%d.csv"))
        for prefix, folder in (("/web/", WEB), ("/covers/", COVERS)):
            if path.startswith(prefix):
                file = (folder / path[len(prefix):]).resolve()
                if file.is_relative_to(folder.resolve()) and file.is_file():
                    return self._file(file)
        self._json(404, {"error": "not found"})

    def do_POST(self):
        handle = {"/api/key": self.hub.press, "/api/keyserver": self.hub.tester.do, "/api/settings": self.hub.settings.save,
                  "/api/check": lambda _: self.hub.gamecube.check_drive()}.get(self.path)
        if not handle:
            return self._json(404, {"error": "not found"})
        # A web page elsewhere can't send this content type without permission, so it can't press keys here
        if self.headers.get_content_type() != "application/json":
            return self._json(415, {"error": "send application/json"})
        try:
            message = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 20000)))
        except ValueError:
            message = None
        error = handle(message) if isinstance(message, dict) else "not a JSON object"
        self._json(400 if error else 200, {"error": error} if error else {"ok": True})

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        hub, seen = self.hub, None
        try:
            while True:
                with hub.condition:
                    if hub.version == seen:
                        hub.condition.wait(PING_SECONDS)
                    new, seen = hub.version != seen, hub.version
                self.wfile.write(b"data: " + json.dumps(hub.snapshot()).encode() + b"\n\n" if new else b": ping\n\n")
                self.wfile.flush()
        except OSError:                     # the page was closed
            pass


def make_server(hub):
    class BoundHandler(Handler):
        pass
    BoundHandler.hub = hub
    server = ThreadingHTTPServer((hub.config.server["listen"], hub.config.server["port"]), BoundHandler)
    server.daemon_threads = True
    return server
