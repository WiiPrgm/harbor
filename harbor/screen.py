"""One monitor's menu: what is on it and what each key does. Each screen runs in its own thread, so one that waits for
the hardware doesn't hold up the other.

    browse --A--> info --A--> loading --countdown--> playing --MENU--> quit --A--> browse
                                 |                    ^ ^ |             |
                                 +--> error           | | +--time up--> timeup --B--> browse
                                                      | +------B--------|--------+
                                                      +--------A--------+

"error" also follows when the GameCube unit was restarted while a game was started. "attract" follows when nobody has pressed a key
in browse, info or error for a while: it shows one game after the other. A key ends it.

The TV shows the GameCube's channel only while the state is "playing", otherwise harbor's own picture. Outside "playing" a
started game is paused and its play time doesn't count.
"""
import math
import queue
import random
import threading
import time

from .hardware import HardwareError

KEYS = ("up", "down", "left", "right", "a", "b", "menu")
# These come in like keys:
LOST = "lost"                               # the GameCube unit was restarted, so the game is gone
GAMES_CHANGED = "games changed"             # other games are in the menu now
TIMES_CHANGED = "times changed"             # set_times() was called
RESET = "reset"                             # this screen has another TV or GameCube now
PER_PAGE = 6
IDLE = ("browse", "info", "error")          # where a guest may have walked away
IN_USE = ("loading", "playing", "quit", "timeup")
ANSWER_SECONDS = 300                        # how long "time is up" waits for an answer before the game is stopped


class Screen(threading.Thread):
    def __init__(self, number, config, catalog, gamecube, keyserver, history, boot_seconds, play_minutes, log, changed,
                 attract_minutes=0, attract_seconds=12, quit_minutes=0):
        super().__init__(daemon=True, name="screen %d" % number)
        self.number, self.config, self.catalog = number, config, catalog
        self.gamecube, self.keyserver = gamecube, keyserver
        self.lock = threading.RLock()       # held while a key is handled. settings.py takes it to change the three above
        self.history, self.play = history, None     # self.play: the running game's line in the history
        self.changed = changed              # called after every change
        self._log = log
        self.state, self.left = "browse", 0
        self.game, self.selected = None, 0          # the highlighted or running one / where it is in the menu
        self._select(0)
        self.set_times(boot_seconds, play_minutes, attract_minutes, attract_seconds, quit_minutes)
        self.limit = self.play_seconds              # what the running game gets for each order. It keeps that to its end
        self.answer_by = None                       # when a question is answered with "quit"
        self.to_show = []                           # banks that the attract mode hasn't shown yet
        self.time_left, self.clock = 0, None        # seconds of play time left when the clock last stopped / started when
        self.played, self.orders = 0, 0             # seconds played until then / how often play time was ordered
        self.paused = False
        self.next_tick = None               # when tick() is due
        self.keys = queue.Queue()

    def set_times(self, boot_seconds, play_minutes, attract_minutes, attract_seconds, quit_minutes):
        self.boot_seconds, self.play_seconds = boot_seconds, play_minutes * 60          # 0 = no limit
        self.attract_after, self.attract_seconds, self.quit_seconds = attract_minutes * 60, attract_seconds, quit_minutes * 60

    # ---- thread
    def press(self, key):
        self.keys.put(key)

    def run(self):
        with self.lock:
            self.reset()
            self._wait_for_guest()
        while True:
            try:
                key = self.keys.get(timeout=None if self.next_tick is None else
                                    max(0, self.next_tick - time.monotonic()))
            except queue.Empty:
                with self.lock:
                    self.tick()
            else:
                with self.lock:
                    self.key(key)

    def snapshot(self):
        return {"number": self.number, "name": self.config.name, "state": self.state, "selected": self.selected,
                "game": self.game and self.game.bank, "left": self.left, "boot": self.boot_seconds, "minutes": self.minutes_left(),
                "again": self.limit // 60, "answer": self._answer_minutes()}

    # ---- helpers
    @property
    def games(self):
        return self.catalog.shown

    def _select(self, position):
        games = self.games
        self.selected = max(0, min(position, len(games) - 1))
        self.game = games[self.selected] if games else None

    def log(self, text):
        self._log("[%s] %s" % (self.config.name, text))

    def _show(self, state):
        self.state = state
        if state in ("browse", "info"):
            self._find_again()
        self.changed()

    def _tune(self, what, channel):
        if channel:
            self.keyserver.tune(self.config.terminal, channel)
        else:
            self.log("%s is not set, so the channel stays as it is" % what)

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

    # ---- pause and play time
    def minutes_left(self):
        """Play time left in minutes, rounded up. None = there is no limit."""
        if not self.limit:
            return None
        used = 0 if self.clock is None else time.monotonic() - self.clock
        return math.ceil(max(0, self.time_left - used) / 60)

    def _start_clock(self):
        self.clock = time.monotonic()
        self.next_tick = self.clock + (self.time_left % 60 or 60)           # when a minute is over

    def _stop_clock(self):
        if self.clock is not None:
            used = time.monotonic() - self.clock
            self.time_left = max(0, self.time_left - used)
            self.played += used
            self.history.update(self.play, self.played, self.orders)
        self.clock = self.next_tick = None

    def _pause(self):
        self.gamecube.pause(self.config.gamecube_slot)
        self.paused = True

    def _interrupt(self):
        """The game waits; the guest's controller and TV go back to the menu."""
        self._stop_clock()
        self._try(self._pause, lambda: self.keyserver.clear_route(self.config.terminal), self._tune_menu)

    def _play(self):
        """Show the game and count its time. A paused game goes on only now that the TV shows it. If pausing it had failed,
        resuming it would pause it: both press START."""
        self._tune_gamecube()
        if self.paused:
            self.gamecube.resume(self.config.gamecube_slot)
            self.paused = False
        self._start_clock()
        self._show("playing")

    def _stop_game(self, reason):
        self._stop_clock()
        if self.play is not None:
            self.history.update(self.play, self.played, self.orders, reason)
            self.play = None
        self.paused = False
        self._try(lambda: self.gamecube.stop(self.config.gamecube_slot),
                  lambda: self.keyserver.clear_route(self.config.terminal), self._tune_menu)

    def reset(self):
        """harbor can't know what was running before it started, so it begins with the game stopped and the menu on."""
        self._stop_game("harbor was started")

    # ---- starting a game
    def _start_game(self):
        self.limit = self.play_seconds
        self.left, self.time_left, self.played, self.orders = self.boot_seconds, self.limit, 0, 1
        self._show("loading")
        self.log("starting %s (bank %d)" % (self.game.title, self.game.bank))
        try:
            self.gamecube.launch(self.game.bank, self.config.gamecube_slot)
            self._route()
        except HardwareError as e:
            self._failed(e)
            return
        self.next_tick = time.monotonic() + 1

    def _failed(self, error, reason="an error"):
        self.log("ERROR %s" % error)
        self._stop_game(reason)
        self._show("error")

    def tick(self):
        getattr(self, "_tick_" + self.state)()
        self._wait_for_guest()

    # ---- attract mode
    def _wait_for_guest(self):
        if self.state in IDLE and self.attract_after:
            self.next_tick = time.monotonic() + self.attract_after

    def _tick_attract(self):
        """Show the next game: all of them in a random order, then again in another one."""
        games = {g.bank: i for i, g in enumerate(self.games)}
        self.to_show = [b for b in self.to_show if b in games]
        if not games:
            self._show("browse")            # it says that there are none
            return
        if not self.to_show:
            self.to_show = random.sample(list(games), len(games))
            if len(games) > 1 and self.to_show[-1] == self.game.bank:
                self.to_show.reverse()
        self._select(games[self.to_show.pop()])
        self.next_tick = time.monotonic() + self.attract_seconds
        self._show("attract")

    _tick_browse = _tick_info = _tick_error = _tick_attract

    def _key_attract(self, key):
        self.next_tick = None
        if key == "menu":
            self._try(self._tune_menu)
        self._show("info" if key == "a" else "browse")

    def _tick_loading(self):
        """One second of the countdown has passed."""
        self.left -= 1
        self.next_tick += 1
        if self.left > 0:
            self.changed()
            return
        self.next_tick = None
        self.play = self.history.start(self.config.name, self.game)
        try:
            self._play()
        except HardwareError as e:
            self._failed(e)

    def _tick_playing(self):
        """A minute of play time has passed."""
        self._stop_clock()
        if self.time_left >= 1 or not self.limit:
            self._start_clock()
            self.changed()
            return
        self.log("the play time of %s is over" % self.game.title)
        self._interrupt()
        self._wait_for_answer(ANSWER_SECONDS)
        self._show("timeup")

    # ---- questions that nobody answers
    def _wait_for_answer(self, seconds):
        """0 = for ever"""
        self.answer_by = time.monotonic() + seconds if seconds else None
        self.next_tick = time.monotonic() + min(60, seconds) if seconds else None

    def _answer_minutes(self):
        """Minutes until the game is stopped, rounded up. None = nothing is asked, or there is no limit."""
        if self.state not in ("quit", "timeup") or self.answer_by is None:
            return None
        return max(1, math.ceil((self.answer_by - time.monotonic()) / 60))

    def _still_waiting(self):
        left = self.answer_by - time.monotonic()
        if left < 1:
            self.log("nobody answered")
            return False
        self.next_tick = time.monotonic() + min(60, left)
        self.changed()                      # the screen shows the minutes
        return True

    def _tick_quit(self):
        if not self._still_waiting():
            self._quit("no answer to the quit question")

    def _tick_timeup(self):
        if not self._still_waiting():
            self._quit("no answer when the time was up")

    # ---- keys
    def key(self, key):
        if key == GAMES_CHANGED:
            self._show(self.state)
        elif key == TIMES_CHANGED:
            if self.state in IDLE or self.state == "attract" and not self.attract_after:
                self.next_tick = None
                self._show("browse" if self.state == "attract" else self.state)
        elif key == RESET:
            if self.state not in IN_USE:    # somebody was faster and has started a game: that did everything already
                self.reset()
                self._show("browse")
        elif key != LOST:
            getattr(self, "_key_" + self.state)(key)
        elif self.state in IN_USE:
            self._failed("the GameCube unit was restarted, %s is gone" % self.game.title, "the GameCube unit was restarted")
        if key != GAMES_CHANGED:
            self._wait_for_guest()

    def _find_again(self):
        """The list may have changed while the guest did something else. If the game is gone, take the one in its place."""
        for i, g in enumerate(self.games):
            if self.game and g.bank == self.game.bank:
                return self._select(i)
        self._select(self.selected)
        self.state = "browse"

    def _key_browse(self, key):
        page = self.selected // PER_PAGE
        if key == "up":
            self._select(self.selected - 1)
        elif key == "down":
            self._select(self.selected + 1)
        elif key == "left":
            self._select((page - 1) * PER_PAGE)
        elif key == "right":
            self._select((page + 1) * PER_PAGE)
        elif key == "a" and self.game:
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
            self._select(self.selected + (1 if key == "right" else -1))
            self.changed()

    def _key_loading(self, key):
        if key in ("b", "menu"):
            self.log("cancelled")
            self._stop_game("cancelled")
            self._show("info")

    def _key_playing(self, key):
        if key == "menu":
            self._interrupt()
            self._wait_for_answer(self.quit_seconds)
            self._show("quit")

    def _quit(self, reason):
        self.log("quitting %s" % self.game.title)
        self._stop_game(reason)
        self._show("browse")

    def _go_on(self):
        try:
            self._route()
            self._play()
        except HardwareError as e:
            self._failed(e)

    def _key_quit(self, key):
        if key == "a":
            self._quit("the guest quit")
        elif key in ("b", "menu"):
            self._go_on()

    def _key_timeup(self, key):             # MENU does nothing here: it could cost the guest the game's progress
        if key == "a":
            self.log("another %d minutes of %s" % (self.limit // 60, self.game.title))
            self.time_left = self.limit
            self.orders += 1
            self._go_on()
        elif key == "b":
            self._quit("the time was up")

    def _key_error(self, key):
        if key in ("a", "b", "menu"):
            self._show("info")
