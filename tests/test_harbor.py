"""python -m pytest tests     (no hardware, no browser)"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from harbor import app, kiosk                                       # noqa: E402
from harbor.config import Config, ConfigError, load_games           # noqa: E402
from harbor.hardware import HardwareError                           # noqa: E402
from harbor.msa500 import Msa500                                    # noqa: E402
from harbor.screen import Screen                                    # noqa: E402
from harbor.server import make_server                               # noqa: E402

EXAMPLE = (ROOT / "harbor.example.toml").read_text("utf-8")


def make_config(tmp_path, *changes):
    text = EXAMPLE.replace("menu_channel = 0", "menu_channel = 11", 1).replace(
        "gamecube_channel = 0", "gamecube_channel = 21", 1)
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    (tmp_path / "harbor.toml").write_text(text, "utf-8")
    return Config(tmp_path / "harbor.toml")


class FakeHardware:
    """GameCube unit and key server in one: writes down the calls, fails the ones named in `broken`."""
    status = "fake"

    def __init__(self):
        self.calls, self.broken = [], set()

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, *args))
            if name in self.broken:
                raise HardwareError(name + " failed")
        return call

    def take(self):
        calls, self.calls = self.calls, []
        return calls


@pytest.fixture
def hw():
    return FakeHardware()


@pytest.fixture
def screen(tmp_path, hw):
    config = make_config(tmp_path)
    return Screen(1, config.screens[0], load_games(), hw, hw, 3, lambda text: None, lambda: None)


def press(screen, *keys):
    for k in keys:
        screen.key(k)


STOPPED = [("stop", 0), ("clear_route", 1), ("tune", 1, 11)]


# ---------------------------------------------------------------- the menu
def test_browse(screen):
    press(screen, "up")
    assert screen.selected == 0
    press(screen, "down", "down", "right")
    assert screen.selected == 6             # the next page starts at its first game
    press(screen, "down", "left")
    assert screen.selected == 0
    press(screen, *["right"] * 20)
    assert screen.selected == len(screen.games) - 1
    press(screen, "down")
    assert screen.selected == len(screen.games) - 1


def test_a_whole_game(screen, hw):
    press(screen, "down", "a", "a")
    assert screen.state == "loading" and screen.left == 3
    assert hw.take() == [("launch", 3, 0), ("route_keys", 1, 0)]     # second game in the list: bank 3
    screen.tick(), screen.tick()
    assert screen.state == "loading" and not hw.take()
    screen.tick()
    assert screen.state == "playing" and hw.take() == [("tune", 1, 21)]
    press(screen, "up", "a", "b")           # these belong to the game now
    assert screen.state == "playing" and not hw.take()
    press(screen, "menu")
    assert screen.state == "quit" and hw.take() == [("clear_route", 1), ("tune", 1, 11)]
    press(screen, "b")
    assert screen.state == "playing" and hw.take() == [("route_keys", 1, 0), ("tune", 1, 21)]
    press(screen, "menu", "a")
    assert screen.state == "browse" and hw.take()[-3:] == STOPPED and screen.selected == 1


def test_cancel_while_loading(screen, hw):
    press(screen, "a", "a")
    hw.take()
    press(screen, "menu")
    assert screen.state == "info" and hw.take() == STOPPED and screen.next_tick is None


@pytest.mark.parametrize("broken", ["launch", "route_keys", "tune"])
def test_failure_stops_the_game_and_tells_the_guest(screen, hw, broken):
    hw.broken = {broken}
    press(screen, "a", "a")
    while screen.state == "loading":
        screen.tick()
    assert screen.state == "error" and hw.take()[-3:] == STOPPED
    press(screen, "b")
    assert screen.state == "info"


def test_everything_broken_still_works_as_a_menu(screen, hw):
    hw.broken = {"launch", "stop", "route_keys", "clear_route", "tune"}
    screen.reset()
    press(screen, "a", "a", "a", "b", "down")
    assert screen.state == "browse" and screen.selected == 1


def test_channel_0_is_not_sent(tmp_path, hw):
    s = Screen(2, make_config(tmp_path).screens[1], load_games(), hw, hw, 1, lambda text: None, lambda: None)
    press(s, "a", "a")
    s.tick()
    press(s, "menu", "a")
    assert s.state == "browse" and not [c for c in hw.calls if c[0] == "tune"]


# ---------------------------------------------------------------- the GameCube unit
class FakeDevice:
    def __init__(self, replies=None):
        self.sent, self.replies, self.unplugged = [], {0x02: 2, 0x13: 0, 0x11: 39, 0x04: 0, 0x05: 0, **(replies or {})}, False

    def ctrl_transfer(self, kind, request, value, index, length, timeout):
        assert (kind, length) == (0xC0, 1)
        if self.unplugged:
            raise OSError("No such device")
        self.sent.append((request, value, index))
        return bytes([self.replies[request]])


def make_unit(*devices):
    devices = list(devices)
    return Msa500(lambda text: None, [0x87FB, 0xA207], lambda: devices.pop(0))


def test_launch_and_stop():
    d = FakeDevice()
    unit = make_unit(d)
    unit.launch(12, 1)
    unit.stop(1)
    assert d.sent == [(0x02, 0, 0), (0x13, 0x87FB, 0xA207), (0x11, 0, 0), (0x04, 12, 1), (0x05, 0, 1)]
    assert unit.status == "connected"


def test_unit_was_restarted():
    old, new = FakeDevice(), FakeDevice()
    unit = make_unit(old, new)
    unit.launch(12, 0)
    old.unplugged = True
    unit.stop(0)
    assert new.sent[-1] == (0x05, 0, 0) and (0x13, 0x87FB, 0xA207) in new.sent


@pytest.mark.parametrize("replies, text", [({0x04: 4}, "empty"), ({0x04: 1}, "no GameCube"), ({0x02: 3}, "bootloader"),
                                           ({0x13: 1}, "unlock key"), ({0x04: 99}, "unknown status 99")])
def test_unit_errors(replies, text):
    with pytest.raises(HardwareError, match=text):
        make_unit(FakeDevice(replies)).launch(12, 0)


# ---------------------------------------------------------------- web server
@pytest.fixture
def web(tmp_path):
    config = make_config(tmp_path, ("port = 8080", "port = 0"), ("boot_seconds = 10", "boot_seconds = 1"))
    hub = app.build(config, load_games(), demo=True)
    server = make_server(hub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for s in hub.screens:
        s.start()
    hub.url = "http://127.0.0.1:%d" % server.server_port
    yield hub
    server.shutdown()


def post(hub, body, kind="application/json"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    try:
        return urllib.request.urlopen(urllib.request.Request(hub.url + "/api/key", data, {"Content-Type": kind})).status
    except urllib.error.HTTPError as e:
        return e.code


def wait_for(condition):
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_each_terminal_controls_its_own_screen(web):
    one, two = web.screens
    assert post(web, {"terminal": 2, "key": "down"}) == post(web, {"screen": 2, "key": "a"}) == 200
    wait_for(lambda: two.state == "info")
    assert (one.state, one.selected, two.selected) == ("browse", 0, 1)
    post(web, {"terminal": 2, "key": "a"})
    wait_for(lambda: two.state == "playing")       # the real countdown, one second
    assert one.state == "browse"


@pytest.mark.parametrize("body, kind, status", [
    ({"screen": 1, "key": "jump"}, "application/json", 400), ({"screen": 3, "key": "a"}, "application/json", 400),
    ({"key": "a"}, "application/json", 400), (b"[1]", "application/json", 400), (b"{", "application/json", 400),
    ({"screen": 1, "key": "a"}, "text/plain", 415)])
def test_bad_messages(web, body, kind, status):
    assert post(web, body, kind) == status


def test_pages(web):
    for path in ("/", "/1", "/2", "/web/stage.css", "/web/fonts/antonio-latin-700-normal.woff2", "/api/menu"):
        assert urllib.request.urlopen(web.url + path).status == 200
    for path in ("/3", "/0", "/web/../config.py", "/web/%2e%2e/config.py", "/covers/../harbor.toml", "/web/", "/x"):
        with pytest.raises(urllib.error.HTTPError, match="404"):
            urllib.request.urlopen(web.url + path)


def test_events(web):
    stream = urllib.request.urlopen(web.url + "/events")
    first = json.loads(stream.readline()[6:])
    assert [s["name"] for s in first["screens"]] == ["Screen 1", "Screen 2"]
    post(web, {"screen": 1, "key": "down"})
    while True:
        line = stream.readline()
        if line.startswith(b"data: ") and json.loads(line[6:])["screens"][0]["selected"] == 1:
            break


# ---------------------------------------------------------------- settings and monitors
@pytest.mark.parametrize("old, new, text", [
    ("port = 8080", 'port = "x"', "port in"), ("terminal = 2", "terminal = 1", "same terminal"),
    ("gamecube_slot = 1", "gamecube_slot = 4", "0 to 3"), ("monitor = 2", "monitr = 2", "no monitor"),
    ("[menu]", "[menus]", "no \\[menu\\]"), ("[server]", "[server", "harbor.toml")])
def test_mistakes_in_the_settings(tmp_path, old, new, text):
    with pytest.raises(ConfigError, match=text):
        make_config(tmp_path, (old, new))


def test_eicp_says_that_it_is_missing(tmp_path):
    with pytest.raises(ConfigError, match="isn't written yet"):
        app.build(make_config(tmp_path, ('driver = "log"', 'driver = "eicp"')), load_games())


def test_games():
    games = load_games()
    assert len(games) == 35 and len({g.bank for g in games}) == 35


def test_monitors():
    text = "Monitors: 2\n 0: +HDMI-2 1920/510x1080/290+1920+0  HDMI-2\n 1: +*HDMI-1 1920/510x1080/290+0+0  HDMI-1\n"
    assert kiosk.parse_xrandr(text) == [(0, 0, 1920, 1080), (1920, 0, 1920, 1080)]
