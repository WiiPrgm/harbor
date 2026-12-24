"""Change harbor.toml from the settings page (/settings), and take over what has changed in it while harbor runs.

The page and an editor work the same way: harbor notices that the file is another one. What the menu shows and its times are used at
once. TVs, GameCubes and connections wait until nobody plays. Only the keys in EDITABLE can be changed from the page: the control page
has no password, so it must not be able to choose which program harbor starts as the browser.
"""
import json
import os
import re
import sys
import threading
import tomllib

from . import winusb
from .config import BOOT_RANGE, MENU_RANGES, PORT_RANGE, RANGES, Config, ConfigError, ScreenConfig
from .eicp import KeyServer
from .hardware import LogGameCube, LogKeyServer
from .history import History
from .kiosk import monitors
from .msa500 import Msa500
from .screen import IN_USE, RESET, TIMES_CHANGED

EDITABLE = {"menu": ("play_minutes", "quit_minutes", "play_time", "price", "attract_minutes", "attract_seconds", "hide_empty", "stretch"),
            "gamecube": ("driver", "boot_seconds"), "keyserver": ("driver", "host", "port"),
            "screen": tuple(ScreenConfig.__annotations__)}
HEADER = re.compile(r"\s*\[{1,2}\s*([\w-]+)\s*\]{1,2}\s*(?:#.*)?")
LINE = re.compile(r"""(\s*([\w-]+)\s*=\s*)("(?:[^"\\]|\\.)*"|'[^']*'|[^\s#"'][^#]*?)(\s*)(#.*)?""")


# ---------------------------------------------------------------- the file
def _toml(value):
    if type(value) not in (str, int, bool):
        raise ConfigError("%r can't be a setting" % (value,))
    return json.dumps(value, ensure_ascii=False)        # TOML writes these three like JSON


def _change(lines, section, number, key, value):
    """Change one line, or add it at the end of its section. number: which of several blocks with that name, from 0."""
    count, end = 0, None
    for i, line in enumerate(lines):
        line, ending = line.rstrip("\r\n"), line[len(line.rstrip("\r\n")):]
        if header := HEADER.fullmatch(line):
            if end is not None:
                break
            if header[1] == section:
                if count == number:
                    end = i
                count += 1
        elif end is not None and (found := LINE.fullmatch(line)):
            end = i
            if found[2] == key:
                gap, comment = found[4], found[5] or ""
                if comment and "\t" not in gap:         # leave the comment in its column if there is room
                    gap = " " * max(2, len(found[3]) + len(gap) - len(value))
                lines[i] = found[1] + value + gap + comment + ending
                return
    if end is not None:
        ending = "\r\n" if lines[0].endswith("\r\n") else "\n"
        lines[end] = lines[end].rstrip("\r\n") + ending
        lines.insert(end + 1, "%s = %s%s" % (key, value, ending))


def change(text, changes):
    """The text of harbor.toml with {(section, number, key): value} changed. Comments and everything else stay as they are."""
    data, lines = tomllib.loads(text), text.splitlines(keepends=True)
    try:
        for (section, number, key), value in changes.items():
            block = data[section][number] if section == "screen" else data[section]
            block[key] = value
            _change(lines, section, number, key, _toml(value))
        text = "".join(lines)
        if tomllib.loads(text) == data:
            return text
    except (LookupError, tomllib.TOMLDecodeError):
        pass
    raise ConfigError("harbor.toml is written in a way that harbor can't change. Change it in an editor")


def _flat(config):
    """Every setting by a name for people."""
    found = {k: v for part in (config.menu, config.gamecube) for k, v in part.items() if k != "driver"}
    found |= {"GameCube unit": config.gamecube["driver"], "key server": tuple(config.keyserver.items()), "browser": config.kiosk}
    return found | {"%s of screen %d" % (k, i): getattr(s, k) for i, s in enumerate(config.screens, 1) for k in EDITABLE["screen"]}


# ---------------------------------------------------------------- the parts that depend on the settings
def make_gamecube(config, log, demo):
    return LogGameCube(log) if demo or config.gamecube["driver"] == "log" else Msa500(log, config.gamecube["unlock_key"])


def make_keyserver(config, log, demo):
    if demo or config.keyserver["driver"] == "log":
        return LogKeyServer(log)
    return KeyServer(log, config.keyserver["host"], config.keyserver["port"], config.screens)


def make_history(config, log, demo, file):
    """Without a GameCube unit nothing is really played, so the history isn't kept."""
    return History(log, ":memory:" if demo or config.gamecube["driver"] == "log" else file)


def times(config):
    m = config.menu
    return config.gamecube["boot_seconds"], m["play_minutes"], m["attract_minutes"], m["attract_seconds"], m["quit_minutes"]


def start_gamecube(hub):
    if sys.platform == "win32" and isinstance(hub.gamecube, Msa500):
        winusb.setup(hub.log)
    hub.gamecube.start(hub.lost, hub.catalog.set_drive)


def start_keyserver(hub):
    hub.keyserver.start(lambda terminal, key: hub.press({"terminal": terminal, "key": key}))


class Settings:
    def __init__(self, hub, demo, history_file):
        self.hub, self.demo, self.history_file = hub, demo, history_file
        self.saved = hub.config             # what is in the file. hub.config is what harbor uses
        self.problem = ""                   # a mistake in the file
        self.waiting, self.restart = [], [] # what has to end first / what only a new start of harbor changes
        self.version = 0                    # changes with the file
        self.stamp = self._stamp()
        self.lock = threading.RLock()       # one change at a time
        self.wake = threading.Event()

    def _stamp(self):
        try:
            s = self.saved.path.stat()
            return s.st_mtime_ns, s.st_size
        except OSError:
            return None

    # ---- for the page
    def status(self):
        return {"version": self.version, "problem": self.problem, "waiting": self.waiting, "restart": self.restart}

    def state(self):
        c, server = self.saved, self.hub.keyserver
        return {**self.status(), "demo": self.demo, "found": sorted(server.found) if isinstance(server, KeyServer) else [],
                "monitors": [(w, h) for _, _, w, h in monitors()],
                "ranges": {**MENU_RANGES, **RANGES, "boot_seconds": BOOT_RANGE, "port": PORT_RANGE},
                "values": {"screens": {i: {k: getattr(s, k) for k in EDITABLE["screen"]} for i, s in enumerate(c.screens, 1)},
                           **{part: {k: getattr(c, part)[k] for k in EDITABLE[part]} for part in ("menu", "gamecube", "keyserver")}}}

    def save(self, wanted):
        """Write changed settings into the file: {"menu": {"price": "$5"}, "screens": {"1": {"address": 1001}}}. Returns an error text,
        or None."""
        try:
            changes = {}
            for part, values in wanted.items():
                blocks = values if part == "screens" else {"1": values}
                section = "screen" if part == "screens" else part
                for number, block in blocks.items():
                    for key, value in block.items():
                        if key not in EDITABLE.get(section, ()):
                            return "there is no setting %s" % key
                        changes[section, int(number) - 1, key] = value
        except (AttributeError, ValueError):
            return "unknown request"
        if not all(0 <= number < (len(self.saved.screens) if section == "screen" else 1) for section, number, _ in changes):
            return "there is no such screen"
        with self.lock:
            path = self.saved.path.resolve()
            try:
                old = path.read_bytes().decode("utf-8")
                new = change(old, changes)
                Config(path, new)           # finds what doesn't go together
                if new != old:
                    draft = path.with_name(path.name + ".new")
                    draft.write_bytes(new.encode("utf-8"))
                    os.replace(draft, path)             # so that a power cut can't leave half a file
            except (OSError, ValueError, ConfigError) as e:
                return str(e)
            self.check()

    # ---- while harbor runs
    def check(self):
        """Take over what has changed in the file. With a mistake in it everything stays as it was."""
        with self.lock:
            before, stamp = self.status(), self._stamp()
            if stamp != self.stamp:
                self.stamp, self.version = stamp, self.version + 1
                try:
                    self.saved, self.problem = Config(self.saved.path), ""
                except ConfigError as e:
                    self.problem = str(e)
                    self.hub.log("ERROR %s. The settings stay as they were." % e)
            if not self.problem:
                self._use()
            if self.status() != before:
                self.hub.changed()

    def _use(self):
        new, now = self.saved, self.hub.config
        if new is now:
            return
        old = _flat(now)
        if (new.menu, times(new)) != (now.menu, times(now)):
            now.menu = new.menu
            now.gamecube = {**now.gamecube, "boot_seconds": new.gamecube["boot_seconds"]}
            for s in self.hub.screens:
                s.set_times(*times(now))
                s.press(TIMES_CHANGED)
            self.hub.catalog.configure(now.menu["hide_empty"])
        self.restart = [what for what, a, b in (("the address of the control page", new.server, now.server),
                                                ("the number of screens", len(new.screens), len(now.screens))) if a != b]
        parts = [(c.screens, c.gamecube, c.keyserver, c.kiosk) for c in (new, now)]
        waited, self.waiting = self.waiting, []
        if parts[0] != parts[1] and len(new.screens) == len(now.screens):
            self.waiting = self._busy() or self._use_parts(new, now)
            if self.waiting and not waited:
                self.hub.log("the settings of the TVs and connections wait for %s" % " and ".join(self.waiting))
        changed = [k for k, v in _flat(now).items() if old.get(k) != v]
        if changed:
            self.hub.log("new settings: " + ", ".join(changed))

    def _busy(self):
        return ["the key server test"] if self.hub.tester.on else ["the game on " + s.config.name for s in self.hub.screens
                                                                   if s.state in IN_USE]

    def _use_parts(self, new, now):
        """Replace what works with the old settings. Returns what has started just now and has to end first, or nothing."""
        hub, screens = self.hub, self.hub.screens
        for s in screens:
            s.lock.acquire()                # no key is handled until everything fits together again
        try:
            if busy := self._busy():
                return busy
            other_unit = [new.gamecube[k] != now.gamecube[k] for k in ("driver", "unlock_key")]
            other_driver = new.keyserver["driver"] != now.keyserver["driver"]
            other_tvs = [_for_tv(a) != _for_tv(b) for a, b in zip(new.screens, now.screens)]
            other_server = new.keyserver != now.keyserver or any(other_tvs)
            other_windows = new.kiosk != now.kiosk or [s.monitor for s in new.screens] != [s.monitor for s in now.screens]
            now.screens, now.gamecube, now.keyserver, now.kiosk = new.screens, new.gamecube, new.keyserver, new.kiosk
            if any(other_unit):
                hub.gamecube.close()
                hub.gamecube = make_gamecube(now, hub.log, self.demo)
                hub.catalog.forget_drive()
            if other_unit[0]:
                version, hub.history = hub.history.version, make_history(now, hub.log, self.demo, self.history_file)
                hub.history.version = version + 1       # so that the control page shows the other one
            if other_driver:
                hub.keyserver.close()
                hub.keyserver = make_keyserver(now, hub.log, self.demo)
            elif other_server and isinstance(hub.keyserver, KeyServer):
                hub.keyserver.configure(now.keyserver["host"], now.keyserver["port"], now.screens)
            for s, config in zip(screens, now.screens):
                s.config, s.gamecube, s.keyserver, s.history = config, hub.gamecube, hub.keyserver, hub.history
        finally:
            for s in screens:
                s.lock.release()
        if other_driver:
            start_keyserver(hub)
        if any(other_unit):
            start_gamecube(hub)
        for s, other in zip(screens, other_tvs):
            if other or other_server or any(other_unit):
                s.press(RESET)
        if other_windows and hub.kiosk:
            hub.kiosk.restart()
        return []


def _for_tv(screen):
    """What the key server and the GameCube unit have to know about a screen."""
    return [getattr(screen, k) for k in EDITABLE["screen"] if k not in ("name", "monitor")]
