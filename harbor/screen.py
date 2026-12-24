"""One monitor's menu: what is on it and what each key does. Each screen runs in its own thread, so one that waits for
the hardware doesn't hold up the other.

    browse --A--> info --A--> loading --countdown--> playing --MENU--> quit --A--> browse
                                 |                      ^               |
                                 +--> error             +------B--------+

The TV shows the GameCube's channel only while the state is "playing", otherwise harbor's own picture.
"""
import queue
import threading
import time

from .hardware import HardwareError

KEYS = ("up", "down", "left", "right", "a", "b", "menu")
PER_PAGE = 6


class Screen(threading.Thread):
    def __init__(self, number, config, games, gamecube, keyserver, boot_seconds, log, changed):
        super().__init__(daemon=True, name="screen %d" % number)
        self.number, self.config, self.games = number, config, games
        self.gamecube, self.keyserver, self.boot_seconds = gamecube, keyserver, boot_seconds
        self.changed = changed              # called after every change
        self._log = log
        self.state, self.selected, self.left = "browse", 0, 0
        self.next_tick = None               # time of the next countdown step
        self.keys = queue.Queue()

    # ---- thread
    def press(self, key):
        self.keys.put(key)

    def run(self):
        self.reset()
        while True:
            try:
                key = self.keys.get(timeout=None if self.next_tick is None else
                                    max(0, self.next_tick - time.monotonic()))
            except queue.Empty:
                self.tick()
            else:
                self.key(key)

    def snapshot(self):
        return {"number": self.number, "name": self.config.name, "state": self.state, "selected": self.selected,
                "left": self.left, "boot": self.boot_seconds}

    # ---- helpers
    @property
    def game(self):
        return self.games[self.selected]

    def log(self, text):
        self._log("[%s] %s" % (self.config.name, text))

    def _show(self, state):
        self.state = state
        self.changed()

    def _tune(self, what, channel):
        if channel:
            self.keyserver.tune(self.config.terminal, channel)
        else:
            self.log("%s is not set in harbor.toml, so the channel stays as it is" % what)

    def _tune_menu(self):
        self._tune("menu_channel", self.config.menu_channel)

    def _tune_gamecube(self):
        self._tune("gamecube_channel", self.config.gamecube_channel)

    def _route(self):
        self.keyserver.route_keys(self.config.terminal, self.config.gamecube_slot)

    def _try(self, *steps):
        """Run every step, also after one has failed."""
        for step in steps:
            try:
                step()
            except HardwareError as e:
                self.log("ERROR %s" % e)

    def _stop_game(self):
        self.next_tick = None
        self._try(lambda: self.gamecube.stop(self.config.gamecube_slot),
                  lambda: self.keyserver.clear_route(self.config.terminal), self._tune_menu)

    def reset(self):
        """harbor can't know what was running before it started, so it begins with the game stopped and the menu on."""
        self._stop_game()

    # ---- starting a game
    def _start_game(self):
        self.left = self.boot_seconds
        self._show("loading")
        self.log("starting %s (bank %d)" % (self.game.title, self.game.bank))
        try:
            self.gamecube.launch(self.game.bank, self.config.gamecube_slot)
            self._route()
        except HardwareError as e:
            self._failed(e)
            return
        self.next_tick = time.monotonic() + 1

    def _failed(self, error):
        self.log("ERROR %s" % error)
        self._stop_game()
        self._show("error")

    def tick(self):
        """One second of the countdown has passed."""
        self.left -= 1
        self.next_tick += 1
        if self.left > 0:
            self.changed()
            return
        self.next_tick = None
        try:
            self._tune_gamecube()
        except HardwareError as e:
            self._failed(e)
        else:
            self._show("playing")

    # ---- keys
    def key(self, key):
        getattr(self, "_key_" + self.state)(key)

    def _key_browse(self, key):
        last, page = len(self.games) - 1, self.selected // PER_PAGE
        if key == "up":
            self.selected = max(0, self.selected - 1)
        elif key == "down":
            self.selected = min(last, self.selected + 1)
        elif key == "left":
            self.selected = max(0, (page - 1) * PER_PAGE)
        elif key == "right":
            self.selected = min(last, (page + 1) * PER_PAGE)
        elif key == "a":
            self.state = "info"
        elif key == "menu":                 # the guest was watching TV and wants the menu back
            self._try(self._tune_menu)
        self.changed()

    def _key_info(self, key):
        if key == "a":
            self._start_game()
        elif key == "b":
            self._show("browse")
        elif key == "menu":
            self._try(self._tune_menu)
            self._show("browse")
        elif key in ("left", "right"):      # "More": the previous or next game
            self.selected = min(len(self.games) - 1, max(0, self.selected + (1 if key == "right" else -1)))
            self.changed()

    def _key_loading(self, key):
        if key in ("b", "menu"):
            self.log("cancelled")
            self._stop_game()
            self._show("info")

    def _key_playing(self, key):
        if key != "menu":
            return
        # The controller must not reach the game while the question is up
        self._try(lambda: self.keyserver.clear_route(self.config.terminal), self._tune_menu)
        self._show("quit")

    def _key_quit(self, key):
        if key == "a":
            self.log("quitting %s" % self.game.title)
            self._stop_game()
            self._show("browse")
        elif key in ("b", "menu"):
            try:
                self._route()
                self._tune_gamecube()
            except HardwareError as e:
                self._failed(e)
            else:
                self._show("playing")

    def _key_error(self, key):
        if key in ("a", "b", "menu"):
            self._show("info")
