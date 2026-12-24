"""The key server test page (/keyserver): what the key server reports, and its commands by hand.

While the test is on, key presses only go to that page and the screens don't react. It ends by itself when the page is closed.
"""
import platform
import socket
import threading
import time

from . import __version__
from .eicp import KeyServer
from .hardware import HardwareError
from .screen import IN_USE

KEEP_SECONDS = 30                           # without a sign of the page the test ends
OUR_ADDRESS, ITS_ADDRESS = "10.20.1.1", "10.20.1.128"
# Button -> what harbor should take it for. None: harbor has no use for it, but its code is good to know.
BUTTONS = {"A": "a", "B": "b", "Cross up": "up", "Cross down": "down", "Cross left": "left", "Cross right": "right",
           "Stick up": "up", "Stick down": "down", "Stick left": "left", "Stick right": "right", "MENU": "menu",
           "START": None, "X": None, "Y": None, "Z": None, "L": None, "R": None}


def check_network(host, port):
    """Can the key server be reached? [(fine, text)]"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, port))         # sends nothing, only looks up the way
            own = s.getsockname()[0]
    except OSError as e:
        return [(False, "This computer has no way to %s (%s). Give its network port the address %s, mask 255.255.248.0." % (
            host, e, OUR_ADDRESS))]
    found = []
    if host == ITS_ADDRESS:
        found.append((own == OUR_ADDRESS, "This computer's address there is %s%s" % (own, "." if own == OUR_ADDRESS else
                      ". The key server expects %s, mask 255.255.248.0." % OUR_ADDRESS)))
    try:
        socket.create_connection((host, port), 5).close()
    except ConnectionRefusedError:
        found.append((False, "%s answers, but not on port %d. Is that the key server?" % (host, port)))
    except OSError as e:
        found.append((False, "%s port %d doesn't answer (%s). Check the cable and the hub, that the key server is on, and that Marina is "
                             "off." % (host, port, e)))
    else:
        found.append((True, "The key server answers on %s port %d." % (host, port)))
    return found


class KeyServerTest:
    def __init__(self, hub):
        self.hub, self.on, self.seen = hub, False, 0
        self.network, self.buttons, self.tried = [], {}, []
        self.worked = {}                    # terminal -> settings that worked by hand

    @property
    def server(self):
        """The driver, or None if harbor only logs what it would send."""
        return self.hub.keyserver if isinstance(self.hub.keyserver, KeyServer) else None

    def _screens(self):
        return {s.config.terminal: s for s in self.hub.screens}

    # ---- for the page
    def state(self):
        self.seen = time.monotonic()
        server, config = self.server, self.hub.config.keyserver
        state = {"driver": bool(server), "host": config["host"], "port": config["port"], "status": self.hub.keyserver.status,
                 "on": self.on, "network": self.network, "tried": self.tried[-12:], "expected": BUTTONS, "buttons": self.buttons,
                 "keep": self._keep()}
        if server:
            screens = self._screens()
            state["found"] = sorted(server.found)
            state["keys"] = list(server.events)[-40:]
            state["tvs"] = [{"name": t.name, "terminal": t.number, "address": t.address, "menu_channel": s.config.menu_channel,
                             "gamecube_channel": s.config.gamecube_channel, "slot": s.config.gamecube_slot, "tv": t.seen}
                            for t, s in ((t, screens.get(t.number)) for t in server.terminals.values()) if s]
        return state

    def do(self, message):
        """Carry out what a button on the page asks for. Returns an error text, or None."""
        what = message.get("do")
        try:
            if what == "network":
                self.network = check_network(self.hub.config.keyserver["host"], self.hub.config.keyserver["port"])
            elif not self.server:
                return "harbor doesn't use the key server yet. Change that on the settings page"
            elif what == "start":
                return self._start()
            elif what == "stop":
                self._stop()
            elif what == "save":
                return self.hub.settings.save({"screens": {self._screens()[n].number: s for n, s in self._new().items()}})
            elif what == "button":
                return self._button(message)
            elif not self.on:
                return "start the test first"
            elif what in ("status", "tune", "address"):
                return getattr(self, "_" + what)(**{k: v for k, v in message.items() if k != "do"})
            else:
                return "unknown request"
        except HardwareError as e:
            return str(e)
        except TypeError:
            return "unknown request"

    # ---- the test
    def _start(self):
        busy = [s.config.name for s in self.hub.screens if s.state in IN_USE]
        if busy:
            return "a game is running on %s. Quit it first" % " and ".join(busy)
        if not self.on:
            self.on = self.server.testing = True
            self.seen = time.monotonic()
            self.hub.log("KSR  the test page has the key server now. The screens don't react to keys")
            threading.Thread(target=self._expire, daemon=True).start()

    def _expire(self):
        while self.on:
            time.sleep(0.5)
            if time.monotonic() - self.seen > KEEP_SECONDS:
                self._stop()

    def _stop(self):
        if not self.on:
            return
        self.on = self.server.testing = False
        self.hub.log("KSR  the test is over")
        for number, s in self._screens().items():
            t = self.server.terminals.get(number)
            if not t:
                continue
            t.program = s.config.menu_program
            if t.address:
                try:
                    self.server.clear_route(number)
                except HardwareError as e:
                    self.hub.log("KSR  ERROR %s" % e)
                s.press("menu")             # brings its menu back

    def _terminal(self, terminal):
        t = self.server.terminals.get(terminal)
        if not t:
            raise HardwareError("there is no such TV")
        if not t.address:
            raise HardwareError("%s has no address yet" % t.name)
        if not self.server.commands:
            raise HardwareError("the key server is not connected")
        return t

    def _result(self, t, text, error=None):
        self.tried.append("%s  %s: %s%s" % (time.strftime("%H:%M:%S"), t.name, text, ". " + error if error else ""))
        return error

    def _status(self, terminal):
        t = self._terminal(terminal)
        try:
            self.server.tv_status(t)
        except HardwareError as e:
            return self._result(t, "read the TV's state", str(e))

    def _tune(self, terminal, channel, program=0, gamecube=None):
        """As harbor does it for the menu, or with a GameCube's number as it does it for a game."""
        t = self._terminal(terminal)
        for value, highest in ((channel, 255), (program, 0xFFFF), (gamecube or 0, 3)):
            if type(value) is not int or not 0 <= value <= highest:
                return "channels go up to 255, programs to 65535, GameCubes from 0 to 3"
        text = "tune to channel %d%s, controller to %s" % (channel, " program %d" % program if program else "",
                                                           "the menu" if gamecube is None else "GameCube %d" % gamecube)
        try:
            if gamecube is None:
                t.program = program
                self.server.clear_route(terminal)
            else:
                self.server.route_keys(terminal, gamecube)
            self.server.tune(terminal, channel)
        except HardwareError as e:
            return self._result(t, text, str(e))
        self._result(t, text + ": done")
        self._worked(terminal, **({"menu_channel": channel, "menu_program": program} if gamecube is None else
                                  {"gamecube_channel": channel, "gamecube_slot": gamecube}))

    def _address(self, terminal, address):
        t = self.server.terminals.get(terminal)
        if not t or type(address) is not int or not 0 < address <= 0xFFFFFF:
            return "an address is a number from 1 to 16777215"
        if any(o.address == address for o in self.server.terminals.values() if o is not t):
            return "another screen has this address"
        self.server.set_address(t, address)
        self._result(t, "address %d" % address)
        self._worked(terminal, address=address)

    def _worked(self, terminal, **settings):
        self.worked.setdefault(terminal, {}).update(settings)

    def _new(self):
        """What worked and isn't in harbor.toml yet: terminal -> settings"""
        saved = {s.terminal: s for s in self.hub.settings.saved.screens}
        found = {n: {k: v for k, v in settings.items() if getattr(saved[n], k) != v} for n, settings in self.worked.items()
                 if n in saved and n in self._screens()}
        return {n: settings for n, settings in found.items() if settings}

    def _keep(self):
        """The same as lines: [(screen, [line])]"""
        return [(self._screens()[n].config.name, ["%s = %d" % item for item in settings.items()]) for n, settings in self._new().items()]

    def _button(self, message):
        name, event = message.get("name"), message.get("event")
        if name not in BUTTONS:
            return "there is no such button"
        found = next((e for e in list(self.server.events) if e["number"] == event), None)
        self.buttons[name] = dict(found or {}, right=BUTTONS[name] is None or bool(found) and found["key"] == BUTTONS[name])

    # ---- the report
    def report(self):
        """Everything as text, to look at it somewhere else."""
        server, config = self.server, self.hub.config
        out = ["harbor %s, key server report of %s" % (__version__, time.strftime("%Y-%m-%d %H:%M:%S")),
               "%s, Python %s" % (platform.platform(), platform.python_version()),
               "driver %(driver)s, host %(host)s, port %(port)d" % config.keyserver, "status: " + self.hub.keyserver.status, ""]
        out += ["%s %s" % ("ok     " if ok else "PROBLEM", text) for ok, text in self.network]
        out += ["", "SCREENS"] + ["%s: %s" % (s.name, ", ".join("%s %s" % (k, getattr(s, k)) for k in (
            "terminal", "address", "menu_channel", "menu_program", "gamecube_channel", "gamecube_slot", "key_port")))
            for s in config.screens]
        if server:
            out += ["%s now: address %d, TV %s" % (t.name, t.address, t.seen or "not read") for t in server.terminals.values()]
            out += ["", "ADDRESSES FOUND: " + (", ".join(map(str, sorted(server.found))) or "none"), "", "BUTTONS"]
            for name in BUTTONS:
                e = self.buttons.get(name)
                out.append("%-12s %s%s" % (name, "not tried" if not e else "nothing came" if "code" not in e else
                           "source %d (%s), code 0x%02X, harbor takes it for %s" % (
                               e["source"], e["device"], e["code"], e["key"] or "nothing"),
                           "" if not e or e["right"] else "  <-- WRONG"))
            for name, lines in self._keep():
                out += ["", "WORKED, BUT ISN'T IN harbor.toml: %s" % name, *lines]
            out += ["", "TRIED BY HAND", *self.tried, "", "MESSAGES (time, connection, > sent or < received, request, data)",
                    *server.trace.lines]
        return "\n".join(out + ["", "LOG", *self.hub.lines, ""])
