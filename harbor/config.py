"""Read harbor.toml and games.json. Every mistake becomes a ConfigError that says what to change."""
import json
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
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


@dataclass(frozen=True)
class Game:
    bank: int
    title: str
    rating: str
    text: str


def _section(data, name, kinds):
    """The settings of one [section], each checked against the type it must have."""
    section = data.get(name)
    if not isinstance(section, dict):
        raise ConfigError("harbor.toml has no [%s] section" % name)
    for key, kind in kinds.items():
        if key not in section:
            raise ConfigError("harbor.toml: [%s] has no %s" % (name, key))
        if type(section[key]) is not kind:
            raise ConfigError("harbor.toml: %s in [%s] has to be a %s" % (key, name, kind.__name__))
    return section


class Config:
    def __init__(self, path):
        try:
            with open(path, "rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError("%s: %s" % (path, e))
        self.server = _section(data, "server", {"listen": str, "port": int})
        self.keyserver = _section(data, "keyserver", {"driver": str, "host": str, "port": int})
        self.gamecube = _section(data, "gamecube", {"driver": str, "unlock_key": list, "boot_seconds": int})
        self.menu = _section(data, "menu", {"play_time": str, "price": str, "stretch": bool})
        self.kiosk = _section(data, "kiosk", {"browser": str, "extra_flags": list})
        self.screens = []
        for i, block in enumerate(data.get("screen", []), 1):
            kinds = {k: t for k, t in ScreenConfig.__annotations__.items()}
            s = _section({"screen": block}, "screen", kinds)
            unknown = set(s) - set(kinds)
            if unknown:
                raise ConfigError("harbor.toml: screen %d has unknown settings: %s" % (i, ", ".join(sorted(unknown))))
            self.screens.append(ScreenConfig(**s))
        if not self.screens:
            raise ConfigError("harbor.toml has no [[screen]] blocks")
        for what in ("terminal", "gamecube_slot", "monitor"):
            values = [getattr(s, what) for s in self.screens]
            if len(set(values)) < len(values):
                raise ConfigError("harbor.toml: two screens have the same %s" % what)
        if not all(0 <= s.gamecube_slot <= 3 for s in self.screens):
            raise ConfigError("harbor.toml: gamecube_slot has to be 0 to 3")


def load():
    path = ROOT / "harbor.toml"
    if not path.exists():
        shutil.copy(ROOT / "harbor.example.toml", path)
    return Config(path)


def load_games(path=ROOT / "games.json"):
    try:
        games = [Game(**g) for g in json.loads(Path(path).read_text("utf-8"))]
    except (OSError, ValueError, TypeError) as e:
        raise ConfigError("%s: %s" % (path, e))
    if not games:
        raise ConfigError("%s has no games" % path)
    for g in games:
        if g.rating not in RATINGS:
            raise ConfigError("%s: %s has the rating %r, it has to be one of %s" % (
                path, g.title, g.rating, ", ".join(RATINGS)))
    return games
