"""Read harbor.toml and games.json. Every mistake becomes a ConfigError that says what to change."""
import json
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GAMES = ROOT / "games.json"
RATINGS = {"E": "EVERYONE", "E10+": "EVERYONE 10+", "T": "TEEN", "M": "MATURE 17+"}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ScreenConfig:
    name: str
    terminal: int
    menu_channel: int
    gamecube_channel: int
    gamecube_slot: int
    monitor: int
    address: int = 0
    menu_program: int = 0
    key_port: int = 0


RANGES = {"terminal": (1, 120), "address": (0, 0xFFFFFF), "menu_channel": (0, 255), "menu_program": (0, 0xFFFF),
          "gamecube_channel": (0, 255), "gamecube_slot": (0, 3), "key_port": (0, 254)}
MENU_RANGES = {"play_minutes": (0, 1440), "quit_minutes": (0, 1440), "attract_minutes": (0, 1440), "attract_seconds": (3, 600)}
BOOT_RANGE, PORT_RANGE = (0, 600), (1, 65535)
DRIVERS = {"gamecube": ("msa500", "log"), "keyserver": ("log", "eicp")}


@dataclass(frozen=True)
class Game:
    bank: int
    title: str
    rating: str
    text: str
    drive_title: str = ""       # the bank's title on the drive, if it is right although it looks like another game


def _section(data, name, kinds, defaults=()):
    """The settings of one [section], each checked against the type it must have."""
    section = data.get(name)
    if not isinstance(section, dict):
        raise ConfigError("harbor.toml has no [%s] section" % name)
    section = {**dict(defaults), **section}
    for key, kind in kinds.items():
        if key not in section:
            raise ConfigError("harbor.toml: [%s] has no %s" % (name, key))
        if type(section[key]) is not kind:
            raise ConfigError("harbor.toml: %s in [%s] has to be a %s" % (key, name, kind.__name__))
    return section


def _in_range(section, ranges):
    for name, (low, high) in ranges.items():
        if not low <= section[name] <= high:
            raise ConfigError("harbor.toml: %s has to be %d to %d" % (name, low, high))


class Config:
    def __init__(self, path, text=None):
        """text: what the file is going to hold, to check it before it is written."""
        self.path = Path(path)
        try:
            data = tomllib.loads(self.path.read_text("utf-8") if text is None else text)
        except (OSError, ValueError) as e:      # ValueError: not TOML, or not UTF-8
            raise ConfigError("%s: %s" % (path, e))
        self.server = _section(data, "server", {"listen": str, "port": int})
        self.keyserver = _section(data, "keyserver", {"driver": str, "host": str, "port": int})
        self.gamecube = _section(data, "gamecube", {"driver": str, "unlock_key": list, "boot_seconds": int})
        self.menu = _section(data, "menu", {"play_time": str, "play_minutes": int, "price": str, "stretch": bool,
                                            "hide_empty": bool, "attract_minutes": int, "attract_seconds": int,
                                            "quit_minutes": int},
                             {"play_minutes": 60, "hide_empty": True, "attract_minutes": 5, "attract_seconds": 12,
                              "quit_minutes": 10})
        _in_range(self.menu, MENU_RANGES)
        _in_range(self.gamecube, {"boot_seconds": BOOT_RANGE})
        _in_range(self.keyserver, {"port": PORT_RANGE})
        for name, drivers in DRIVERS.items():
            if getattr(self, name)["driver"] not in drivers:
                raise ConfigError("harbor.toml: driver in [%s] has to be \"%s\" or \"%s\"" % (name, *drivers))
        if not self.menu["play_minutes"] and "{minutes}" in self.menu["play_time"]:
            raise ConfigError("harbor.toml: play_time mentions {minutes}, but play_minutes = 0 means no limit. Change one of them")
        self.kiosk = _section(data, "kiosk", {"browser": str, "extra_flags": list})
        self.screens = []
        for i, block in enumerate(data.get("screen", []), 1):
            kinds = {k: t for k, t in ScreenConfig.__annotations__.items()}
            defaults = {k: getattr(ScreenConfig, k) for k in kinds if hasattr(ScreenConfig, k)}
            s = _section({"screen": block}, "screen", kinds, defaults)
            unknown = set(s) - set(kinds)
            if unknown:
                raise ConfigError("harbor.toml: screen %d has unknown settings: %s" % (i, ", ".join(sorted(unknown))))
            _in_range(s, RANGES)
            self.screens.append(ScreenConfig(**s))
        if not self.screens:
            raise ConfigError("harbor.toml has no [[screen]] blocks")
        for what in ("terminal", "address", "gamecube_slot", "monitor"):
            values = [getattr(s, what) for s in self.screens]
            if what == "address":
                values = [v for v in values if v]       # 0 = not set yet
            if len(set(values)) < len(values):
                raise ConfigError("harbor.toml: two screens have the same %s" % what)


def load():
    path = ROOT / "harbor.toml"
    if not path.exists():
        shutil.copy(ROOT / "harbor.example.toml", path)
    return Config(path)


def load_games(path=GAMES):
    try:
        games = [Game(**g) for g in json.loads(Path(path).read_text("utf-8"))]
    except (OSError, ValueError, TypeError) as e:
        raise ConfigError("%s: %s" % (path, e))
    if not games:
        raise ConfigError("%s has no games" % path)
    banks = set()
    for g in games:
        for name, kind in Game.__annotations__.items():
            if type(getattr(g, name)) is not kind:
                raise ConfigError("%s: %s of %r has to be a %s" % (path, name, g.title, "number" if kind is int else "text"))
        if not 0 <= g.bank <= 254 or g.bank in banks:
            raise ConfigError("%s: %s has bank %d. It has to be 0 to 254, and no two games can have the same" % (
                path, g.title, g.bank))
        banks.add(g.bank)
        if g.rating not in RATINGS:
            raise ConfigError("%s: %s has the rating %r, it has to be one of %s" % (
                path, g.title, g.rating, ", ".join(RATINGS)))
    return games
