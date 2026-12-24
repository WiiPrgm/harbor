"""What was played: one line per game in history.db, written while the game runs, so a power cut loses at most a minute."""
import csv
import io
import sqlite3
import threading
import time

from .config import ROOT

FILE = ROOT / "history.db"
TABLE = """CREATE TABLE IF NOT EXISTS plays (id INTEGER PRIMARY KEY, started INTEGER, ended INTEGER, screen TEXT, bank INTEGER,
           title TEXT, seconds INTEGER, orders INTEGER, reason TEXT)"""
RUNNING = "running"
COLUMNS = ("Start", "End", "Screen", "Bank", "Game", "Minutes played", "Play times ordered", "How it ended")


def _clock(seconds):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def _since(days):
    """The start of the day `days` - 1 days ago. 0 = from the beginning."""
    if not days:
        return 0
    now = time.localtime()
    return time.mktime((now.tm_year, now.tm_mon, now.tm_mday - days + 1, 0, 0, 0, 0, 0, -1))


class History:
    """A full or broken disk must not stop a guest's game, so a failed write is only logged. While a game runs, `ended` is the
    last time it was seen running."""

    def __init__(self, log, path=FILE):
        self.log, self.lock, self.version, self.failed = log, threading.Lock(), 0, False
        try:
            self._open(path)
        except sqlite3.Error as e:
            log("ERROR the play history isn't kept: %s: %s" % (path, e))
            self._open(":memory:")

    def _open(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute(TABLE)
        self.db.execute("UPDATE plays SET reason = 'harbor was stopped' WHERE reason = ?", (RUNNING,))

    def _write(self, sql, *values):
        try:
            with self.lock:
                row = self.db.execute(sql, values).lastrowid
            self.failed = False
            return row
        except sqlite3.Error as e:
            if not self.failed:
                self.log("ERROR the play history can't be written: %s" % e)
            self.failed = True

    def _read(self, sql, *values):
        with self.lock:
            return self.db.execute(sql, values).fetchall()

    # ---- one game
    def start(self, screen, game):
        now = int(time.time())
        row = self._write("INSERT INTO plays (started, ended, screen, bank, title, seconds, orders, reason) VALUES (?,?,?,?,?,0,1,?)",
                          now, now, screen, game.bank, game.title, RUNNING)
        self.version += 1
        return row

    def update(self, row, seconds, orders, reason=RUNNING):
        self._write("UPDATE plays SET ended = ?, seconds = ?, orders = ?, reason = ? WHERE id = ?",
                    int(time.time()), round(seconds), orders, reason, row)
        self.version += 1

    # ---- the control page
    def summary(self, days=0):
        since = _since(days)
        plays, seconds, orders = self._read(
            "SELECT COUNT(*), COALESCE(SUM(seconds), 0), COALESCE(SUM(orders), 0) FROM plays WHERE started >= ?", since)[0]
        groups = {what: [{"name": n, "plays": p, "seconds": s} for n, p, s in self._read(
            "SELECT %s, COUNT(*), SUM(seconds) FROM plays WHERE started >= ? GROUP BY 1 ORDER BY 2 DESC, 3 DESC, 1" % what, since)]
            for what in ("title", "screen")}
        last = [{"time": _clock(t), "screen": s, "title": g, "seconds": n, "reason": r} for t, s, g, n, r in self._read(
            "SELECT started, screen, title, seconds, reason FROM plays WHERE started >= ? ORDER BY id DESC LIMIT 10", since)]
        return {"plays": plays, "seconds": seconds, "orders": orders, "games": groups["title"], "screens": groups["screen"], "last": last}

    def spreadsheet(self):
        """Everything as CSV. The mark at the start makes Excel read it as UTF-8."""
        out = io.StringIO()
        table = csv.writer(out)
        table.writerow(COLUMNS)
        for started, ended, screen, bank, title, seconds, orders, reason in self._read(
                "SELECT started, ended, screen, bank, title, seconds, orders, reason FROM plays ORDER BY id"):
            table.writerow((_clock(started), "" if reason == RUNNING else _clock(ended), screen, bank, title, round(seconds / 60, 1),
                            orders, reason))
        return ("\ufeff" + out.getvalue()).encode("utf-8")
