"""python -m pytest tests     (no hardware, no browser)"""
import ctypes
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from keyserver_sim import KeyServerSim, Room

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from harbor import app, eicp, kiosk, kstest, winusb                                       # noqa: E402
from harbor.catalog import Catalog, same_game                        # noqa: E402
from harbor.config import Config, ConfigError, load_games           # noqa: E402
from harbor.hardware import HardwareError                           # noqa: E402
from harbor.history import History                                 # noqa: E402
from harbor.msa500 import Msa500                                    # noqa: E402
from harbor import screen as screen_module                         # noqa: E402
from harbor.screen import GAMES_CHANGED, LOST, Screen             # noqa: E402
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
    return Screen(1, config.screens[0], Catalog(load_games()), hw, hw, History(print, ":memory:"), 3, 0, lambda text: None, lambda: None)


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
    assert screen.state == "quit" and hw.take() == [("pause", 0), ("clear_route", 1), ("tune", 1, 11)]
    press(screen, "b")
    assert screen.state == "playing" and hw.take() == [("route_keys", 1, 0), ("tune", 1, 21), ("resume", 0)]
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


@pytest.mark.parametrize("keys, state", [("", "browse"), ("a", "info"), ("aa", "error"), ("aat", "error"), ("aatm", "error")])
def test_the_unit_was_restarted(screen, hw, keys, state):
    for k in keys:
        screen.key({"a": "a", "m": "menu"}[k]) if k != "t" else [screen.tick() for _ in range(3)]
    hw.take()
    screen.key(LOST)
    assert screen.state == state and hw.take() == (STOPPED if state == "error" else [])
    assert screen.next_tick is None and screen.clock is None and not screen.paused


def test_menu_brings_the_menu_back_on_a_tv_that_shows_something_else(screen, hw):
    press(screen, "menu")
    assert screen.state == "browse" and hw.take() == [("tune", 1, 11)]
    press(screen, "a", "menu")
    assert screen.state == "browse" and hw.take() == [("tune", 1, 11)]


def test_a_game_that_was_not_paused_is_not_resumed(screen, hw):     # resuming presses START, so it would pause it
    press(screen, "a", "a")
    screen.tick(), screen.tick(), screen.tick()
    hw.broken = {"pause"}
    press(screen, "menu")
    assert screen.state == "quit" and hw.take()[-2:] == [("clear_route", 1), ("tune", 1, 11)]
    press(screen, "b")
    assert screen.state == "playing" and hw.take() == [("route_keys", 1, 0), ("tune", 1, 21)]
    hw.broken = set()
    press(screen, "menu", "a", "a", "a")    # the next game starts without a pause left over
    hw.take()
    screen.tick(), screen.tick(), screen.tick()
    assert screen.state == "playing" and hw.take() == [("tune", 1, 21)]


# ---------------------------------------------------------------- play time
class Clock:
    now = 1000.0

    def monotonic(self):
        return self.now

    def run(self, screen, seconds):
        """Let time pass; tick() comes whenever it is due, as in Screen.run()."""
        end = self.now + seconds
        while screen.next_tick is not None and screen.next_tick <= end:
            self.now = max(self.now, screen.next_tick)
            screen.tick()
        self.now = end


@pytest.fixture
def timed(tmp_path, hw, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(screen_module, "time", clock)
    s = Screen(1, make_config(tmp_path).screens[0], Catalog(load_games()), hw, hw, History(print, ":memory:"), 3, 5, lambda text: None, lambda: None)
    press(s, "a", "a")
    clock.run(s, 3)
    assert s.state == "playing" and s.minutes_left() == 5
    hw.take()
    return s, clock


def test_time_is_up_and_the_guest_plays_on(timed, hw):
    s, clock = timed
    clock.run(s, 61)
    assert s.minutes_left() == 4 and not hw.take()
    clock.run(s, 238)
    assert s.state == "playing" and s.minutes_left() == 1
    clock.run(s, 1.5)
    assert s.state == "timeup" and hw.take() == [("pause", 0), ("clear_route", 1), ("tune", 1, 11)]
    press(s, "menu", "up")
    assert s.state == "timeup" and not hw.take()
    press(s, "a")
    assert s.state == "playing" and s.minutes_left() == 5
    assert hw.take() == [("route_keys", 1, 0), ("tune", 1, 21), ("resume", 0)]
    clock.run(s, 301)
    assert s.state == "timeup"
    press(s, "b")
    assert s.state == "browse" and hw.take()[-3:] == STOPPED and s.next_tick is None


def test_time_stands_still_while_paused(timed, hw):
    s, clock = timed
    clock.run(s, 90)
    press(s, "menu")
    clock.run(s, 3600)
    assert s.state == "quit" and s.minutes_left() == 4
    press(s, "b")
    clock.run(s, 209)
    assert s.state == "playing"
    clock.run(s, 2)
    assert s.state == "timeup"


@pytest.fixture
def asked(tmp_path, hw, monkeypatch):
    """The "Quit?" question is up. It waits three minutes."""
    clock = Clock()
    monkeypatch.setattr(screen_module, "time", clock)
    s = Screen(1, make_config(tmp_path).screens[0], Catalog(load_games()), hw, hw, History(print, ":memory:"), 3, 60,
               lambda text: None, lambda: None, quit_minutes=3)
    press(s, "a", "a")
    clock.run(s, 63)
    press(s, "menu")
    hw.take()
    return s, clock


def test_no_answer_to_the_quit_question(asked, hw):
    s, clock = asked
    seen = []
    for _ in range(4):
        seen.append((s.state, s.snapshot()["answer"]))
        clock.run(s, 60)
    assert seen == [("quit", 3), ("quit", 2), ("quit", 1), ("browse", None)] and hw.take() == STOPPED
    assert s.history.summary()["last"][0]["reason"] == "no answer to the quit question"


def test_the_quit_question_starts_again_each_time(asked):
    s, clock = asked
    clock.run(s, 170)
    press(s, "up", "b")                     # other keys don't count as an answer
    clock.run(s, 400)
    assert s.state == "playing" and s.snapshot()["answer"] is None
    press(s, "menu")
    clock.run(s, 170)
    assert s.state == "quit"


def test_no_answer_when_time_is_up(timed, hw):
    s, clock = timed
    clock.run(s, 301 + 298)
    assert s.state == "timeup"
    hw.take()
    clock.run(s, 3)
    assert s.state == "browse" and hw.take() == STOPPED


def test_the_next_game_gets_the_full_time(timed):
    s, clock = timed
    clock.run(s, 200)
    press(s, "menu", "a", "a", "a")
    clock.run(s, 3)
    assert s.state == "playing" and s.minutes_left() == 5


def test_no_limit(screen):
    press(screen, "a", "a")
    screen.tick(), screen.tick(), screen.tick()
    screen.tick()                           # a minute
    assert screen.state == "playing" and screen.next_tick and screen.minutes_left() is None


def test_play_time_text(tmp_path):
    hub = app.build(make_config(tmp_path, ("play_minutes = 60", "play_minutes = 90")), load_games(), demo=True)
    assert hub.menu()["play_time"] == "90 minutes of play time for"
    old = make_config(tmp_path, ("play_minutes = 60", "#"), ("{minutes} minutes", "60 minutes"))        # before 0.4.0
    assert old.menu["play_minutes"] == 60


def test_everything_broken_still_works_as_a_menu(screen, hw):
    hw.broken = {"launch", "stop", "route_keys", "clear_route", "tune", "pause", "resume"}
    screen.reset()
    press(screen, "a", "a", "a", "b", "down")
    assert screen.state == "browse" and screen.selected == 1


def test_channel_0_is_not_sent(tmp_path, hw):
    s = Screen(2, make_config(tmp_path).screens[1], Catalog(load_games()), hw, hw, History(print, ":memory:"), 1, 0, lambda text: None, lambda: None)
    press(s, "a", "a")
    s.tick()
    press(s, "menu", "a")
    assert s.state == "browse" and not [c for c in hw.calls if c[0] == "tune"]


# ---------------------------------------------------------------- the GameCube unit
class FakeDevice:
    """state: the replies to 0x02 after unlocking, one after the other; the last one stays."""
    def __init__(self, replies=None, state=(1,), locked=2):
        self.sent, self.unplugged, self.titles, self.titles_read = [], False, {}, 0
        self.replies = {0x13: 0, 0x11: 39, 0x04: 0, 0x05: 0, 0x12: 7, **(replies or {})}
        self.states, self.state = list(state), locked

    def ctrl_transfer(self, kind, request, value, index, length, timeout):
        assert (kind, length) == (0xC0, 32 if request == 0x0C else 1)
        if self.unplugged:
            raise OSError("No such device")
        if request == 0x0C:
            self.titles_read += 1
            return self.titles.get(value, "Game %d" % value).encode("latin-1").ljust(32, b"\0")[:32]
        self.sent.append((request, value, index))
        if request != 0x02:
            return bytes([self.replies[request]])
        if any(r[0] == 0x13 for r in self.sent):
            self.state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return bytes([self.state])


def make_unit(*devices):
    devices = list(devices)
    unit = Msa500(lambda text: None, [0x87FB, 0xA207], lambda: devices.pop(0))
    unit.DRIVE_CHECK_S = 0.3
    return unit


def test_launch_and_stop():
    d = FakeDevice()
    unit = make_unit(d)
    unit.launch(12, 1)
    unit.stop(1)
    assert d.sent == [(0x02, 0, 0), (0x13, 0x87FB, 0xA207), (0x02, 0, 0), (0x11, 0, 0), (0x12, 0xFE, 0),
                      (0x04, 2 << 8 | 12, 1), (0x02, 0, 0), (0x05, 0, 1)]
    assert unit.status == "connected"


def test_unit_was_restarted():
    old, new = FakeDevice(), FakeDevice()
    unit = make_unit(old, new)
    unit.launch(12, 0)
    old.unplugged = True
    unit.stop(0)
    assert new.sent[-1] == (0x05, 0, 0) and (0x13, 0x87FB, 0xA207) in new.sent


def test_a_restart_ends_the_games():
    lost, lines = [], []
    first, same, restarted = FakeDevice(), FakeDevice(locked=1), FakeDevice(state=(0,))
    unit = make_unit(first, same, restarted)
    unit.log, unit.lost = lines.append, lost.append
    unit.launch(12, 0)
    unit.launch(13, 1)
    unit.stop(0)
    lines.clear()
    unit.watch()
    assert not lost and not lines and unit.status == "connected"
    first.unplugged = True                  # only the USB cable: the unit is still unlocked, so the games go on
    unit.watch()
    assert not lost and lines == ["GC   connected, 39 banks"]
    same.unplugged = True
    unit.watch()
    assert lost == [1] and "still starting" in unit.status
    restarted.states = [1]
    unit.watch()
    assert lost == [1] and unit.status == "connected" and lines[-1] == "GC   connected"


@pytest.mark.parametrize("replies, text", [({0x04: 4}, "empty"), ({0x04: 1}, "no GameCube"), ({0x13: 1}, "unlock key"),
                                           ({0x04: 99}, "unknown status 99")])
def test_unit_errors(replies, text):
    with pytest.raises(HardwareError, match=text):
        make_unit(FakeDevice(replies)).launch(12, 0)


def test_pause_and_resume():
    d = FakeDevice({0x06: 0, 0x07: 0})
    unit = make_unit(d)
    unit.pause(1)
    unit.resume(1)
    assert d.sent[-2:] == [(0x06, 0, 1), (0x07, 0, 1)]


def test_pause_is_never_sent_twice():       # that would press START twice
    d = FakeDevice({0x04: 0})
    unit = make_unit(d, FakeDevice({0x06: 0}))
    unit.launch(12, 0)
    d.unplugged = True
    with pytest.raises(HardwareError, match="USB error"):
        unit.pause(0)


def test_only_the_bootloader():
    with pytest.raises(HardwareError, match="bootloader"):
        make_unit(FakeDevice(locked=3)).launch(12, 0)


def test_unit_looks_at_its_drive_after_unlocking():
    d = FakeDevice(state=(0, 0, 1))
    make_unit(d).stop(0)
    assert d.sent[-1] == (0x05, 0, 0)


def test_unit_still_starting():             # 0x05 would only be answered once the drive is up
    d = FakeDevice({0x04: 5}, state=(0,))
    unit = make_unit(d)
    unit.stop(0)
    assert (0x05, 0, 0) not in d.sent and "still starting" in unit.status
    for reply in (5, 1, 2):                 # not ready, no GameCube, no such bank: all because it is starting
        d.replies[0x04] = reply
        with pytest.raises(HardwareError, match="still starting"):
            unit.launch(12, 0)


@pytest.mark.parametrize("state, text", [(4, "main board"), (5, "doesn't react"), (6, "password feature"), (7, "cable"),
                                         (8, "refused")])
def test_unit_with_a_fault(state, text):    # and here never
    d = FakeDevice({0x04: 5}, state=(state,))
    unit = make_unit(d)
    with pytest.raises(HardwareError, match=text):
        unit.stop(0)
    assert (0x05, 0, 0) not in d.sent
    with pytest.raises(HardwareError, match=text):
        unit.launch(12, 0)


# ---------------------------------------------------------------- its driver on Windows
def test_windows_structures():
    """The sizes and places that the Windows headers give for 64 bits."""
    sizes = {winusb.DevInfo: 32, winusb.InstallParams: 584, winusb.DriverInfo: 1568, winusb.DriverDetail: 1584,
             winusb.ExecuteInfo: 112}
    assert {s: ctypes.sizeof(s) for s in sizes} == sizes
    assert (winusb.InstallParams.path.offset, winusb.DriverDetail.hardware_id.offset, winusb.ExecuteInfo.process.offset) == (
        60, 1576, 104)


@pytest.mark.parametrize("needed, admin, code, asked, text", [
    (False, False, 0, [], None), (True, True, 0, ["install"], "is set up"), (True, False, 0, ["ask"], "is set up"),
    (True, False, 3010, ["ask"], "Restart Windows"), (True, False, 1223, ["ask"], "not allowed"),
    (True, True, -536870397, ["install"], "0xE0000203")])
def test_windows_asks_only_when_needed(monkeypatch, needed, admin, code, asked, text):
    calls, lines = [], []
    monkeypatch.setattr(winusb, "needed", lambda: needed)
    monkeypatch.setattr(winusb, "Windows", lambda: type("W", (), {"IsUserAnAdmin": lambda self: admin})())
    monkeypatch.setattr(winusb, "install", lambda: calls.append("install") or code)
    monkeypatch.setattr(winusb, "_install_as_administrator", lambda: calls.append("ask") or code)
    winusb.setup(lines.append)
    assert calls == asked and (text in lines[-1] if text else not lines)


def test_a_failure_in_windows_does_not_stop_harbor(monkeypatch):
    lines = []

    def fail():
        raise OSError("no")
    monkeypatch.setattr(winusb, "needed", fail)
    winusb.setup(lines.append)
    assert "couldn't be set up" in lines[-1]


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


# ---------------------------------------------------------------- the key server
UP, DOWN, A, B, MENU, X = 0x0C, 0x0D, 0x43, 0x42, 0x12, 0x46        # codes of a game controller


@pytest.fixture
def sim(monkeypatch):
    monkeypatch.setattr(eicp, "RETRY_SECONDS", 0.1)
    monkeypatch.setattr(eicp, "ALIVE_SECONDS", 0.5)
    s = KeyServerSim()
    s.rooms = {1001: Room(), 70000: Room()}
    yield s
    s.switch_off()
    assert not s.problems


def make_key_server_hub(tmp_path, port, address=1001):
    """harbor as it runs, but with a GameCube unit that only logs. Screen 2's menu is a digital channel."""
    config = make_config(tmp_path, ('driver = "log"', 'driver = "eicp"'), ('"10.20.1.128"', '"127.0.0.1"'),
                         ("51511", str(port)), ("boot_seconds = 10", "boot_seconds = 1"), ('"msa500"', '"log"'),
                         ("address = 0 ", "address = %d " % address), ("address = 0\n", "address = 70000\n"),
                         ("menu_channel = 0", "menu_channel = 73"), ("menu_program = 0\n", "menu_program = 2\n"),
                         ("gamecube_channel = 0", "gamecube_channel = 22"))
    hub = app.build(config, load_games())
    hub.keyserver.start(lambda terminal, key: hub.press({"terminal": terminal, "key": key}))
    for s in hub.screens:
        s.start()
    return hub


@pytest.fixture
def tv(tmp_path, sim):
    hub = make_key_server_hub(tmp_path, sim.port)
    wait_for(lambda: sim.rooms[1001].channel == 11 and sim.rooms[70000].channel == 73)
    return hub


def test_frame():
    """The checksum was compared with LodgeNet's own eicp_cksum()."""
    args = bytes.fromhex("05 00 01 00 00 01 49 00 01 00 00 00")
    assert eicp.frame(eicp.Rid.RC_TV_TUNE, 1, args).hex(" ") == "0c 00 01 00 17 00 75 79 " + args.hex(" ")


def test_bring_up(sim, tv):
    commands = [rid for rid, _ in sim.log if rid not in (64, 80)]       # those two come on connections of their own
    assert commands[:128] == [0, 6, 8, 0, 4, 24, 9, *[20] * 120, 8] and commands[128] == 60
    assert sim.size == 120 and sim.table == {1: 1001, 2: 70000} and sim.state == 3
    assert sim.clock[0] == time.localtime().tm_year and 1 <= sim.clock[6] <= 7
    assert (sim.rooms[1001].mode, sim.rooms[1001].program, sim.rooms[1001].slot) == (3, 0, (1, 1))
    assert (sim.rooms[70000].mode, sim.rooms[70000].program, sim.rooms[70000].slot) == (3, 2, (1, 2))
    assert tv.keyserver.status == "connected, firmware 1.10.0"


def test_a_game_with_the_real_messages(sim, tv):
    one, two = tv.screens
    sim.press(1001, DOWN)
    sim.press(1001, A)
    sim.press(1001, 0x80 | A)               # held: ignored
    wait_for(lambda: one.state == "info")
    assert one.selected == 1 and (two.state, two.selected) == ("browse", 0)
    sim.press(1001, A)
    wait_for(lambda: one.state == "playing")
    assert (sim.rooms[1001].channel, sim.rooms[1001].slot) == (21, (2, 0)) and sim.routes == {2: 0} and sim.highest == 2
    sim.press(1001, X)
    sim.press(1001, A)
    assert sim.console_keys == [(0, X), (0, A)]
    sim.press(70000, DOWN)                  # the other screen goes on
    wait_for(lambda: two.selected == 1)
    sim.press(1001, MENU, twice=True)
    wait_for(lambda: one.state == "quit")
    time.sleep(0.3)
    assert one.state == "quit" and sim.routes == {} and sim.highest == 1
    assert (sim.rooms[1001].channel, sim.rooms[1001].slot) == (11, (1, 1))
    sim.press(1001, B)
    wait_for(lambda: one.state == "playing")
    assert sim.rooms[1001].channel == 21 and sim.routes == {2: 0}
    time.sleep(1)
    sim.press(1001, MENU)
    wait_for(lambda: one.state == "quit")
    sim.press(1001, A)
    wait_for(lambda: one.state == "browse")
    assert sim.routes == {} and sim.rooms[1001].channel == 11


def test_each_gamecube_listens_to_the_controller_of_its_own_tv(sim, tv):
    unit = FakeDevice()
    for s in tv.screens:
        s.gamecube = make_unit(unit)
    for address in (1001, 70000):
        sim.press(address, A)
        sim.press(address, A)
    wait_for(lambda: [s.state for s in tv.screens] == ["playing"] * 2)
    listens = {index: value >> 8 for request, value, index in unit.sent if request == 0x04}
    # The unit counts the controllers on the serial line from 0, the key server its slots from 1
    assert listens == {0: sim.rooms[1001].slot[0] - 1, 1: sim.rooms[70000].slot[0] - 1} == {0: 1, 1: 2}


def test_cancel_during_the_countdown(sim, tv):
    tv.screens[0].boot_seconds = 60
    for key in (A, A):
        sim.press(1001, key)
    wait_for(lambda: sim.routes == {2: 0})
    sim.press(1001, B)
    wait_for(lambda: tv.screens[0].state == "info")
    assert sim.routes == {}


def test_key_server_restarts_during_a_game(sim, tv):
    sim.press(1001, A)
    sim.press(1001, A)
    wait_for(lambda: tv.screens[0].state == "playing")
    sim.switch_on()                         # forgets everything
    sim.rooms = {1001: Room(), 70000: Room()}
    sim.drop()
    wait_for(lambda: sim.rooms[1001].channel == 21 and sim.rooms[70000].channel == 73)
    assert sim.routes == {2: 0} and sim.table == {1: 1001, 2: 70000} and tv.screens[0].state == "playing"
    sim.press(1001, MENU)
    wait_for(lambda: tv.screens[0].state == "quit")


def test_harbor_is_a_menu_without_the_key_server(tmp_path, monkeypatch):
    monkeypatch.setattr(eicp, "RETRY_SECONDS", 0.1)
    s = KeyServerSim()
    s.switch_off()
    hub = make_key_server_hub(tmp_path, s.port)
    for key in ("down", "a", "a"):
        hub.press({"terminal": 1, "key": key})
    wait_for(lambda: hub.screens[0].state == "error")
    wait_for(lambda: "not connected" in hub.keyserver.status)
    time.sleep(0.5)
    assert len([line for line in hub.lines if "Trying again" in line]) == 1
    hub.press({"terminal": 1, "key": "b"})
    s = KeyServerSim(s.port)                # now it is switched on
    s.rooms = {1001: Room(), 70000: Room()}
    wait_for(lambda: s.rooms[1001].channel == 11)
    assert s.routes == {} and not s.problems
    s.switch_off()


def test_a_tv_that_does_not_answer_stops_the_game(sim, tv, monkeypatch):
    sim.press(1001, A)
    sim.press(1001, A)
    wait_for(lambda: sim.routes == {2: 0})
    sim.rooms[1001].deaf = True
    wait_for(lambda: tv.screens[0].state == "error")
    assert sim.routes == {}
    assert any("can't read from the terminal" in line for line in tv.lines)


def test_menu_key_on_a_tv_channel(sim, tv):
    sim.rooms[1001].mode, sim.rooms[1001].channel, sim.rooms[1001].slot = 1, 5, (0, 0)
    sim.press(1001, DOWN)                   # the TV's own business
    sim.press(1001, MENU)
    wait_for(lambda: sim.rooms[1001].channel == 11)
    assert (tv.screens[0].state, tv.screens[0].selected) == ("browse", 0)


@pytest.mark.parametrize("source, codes", [
    (8, [0x32, 0x33, 0x31, 0x30]), (8, [0x0C, 0x0D, 0x31, 0x30]), (7, [0x32, 0x33, 0x31, 0x30]), (4, [0x32, 0x33, 0x13, 0x14])])
def test_arrows_of_each_device(source, codes):
    assert [eicp.SOURCES[source][1][c] for c in codes] == ["up", "down", "left", "right"]


def test_unknown_keys_and_controllers_are_logged_once(sim, tv):
    for _ in range(3):
        sim.press(1001, X)
        sim.discover(123456)
    wait_for(lambda: any("123456" in line for line in tv.lines))
    assert len([line for line in tv.lines if "key 0x46 from source 8 (game controller)" in line]) == 1
    assert len([line for line in tv.lines if "address 123456" in line]) == 1


def test_no_address_yet(tmp_path, sim):
    hub = make_key_server_hub(tmp_path, sim.port, address=0)
    wait_for(lambda: sim.rooms[70000].channel == 73)
    assert sim.table == {2: 70000} and any("[Screen 1] the address of its TV is not set" in line for line in hub.lines)
    hub.press({"terminal": 1, "key": "a"})
    hub.press({"terminal": 1, "key": "a"})
    wait_for(lambda: hub.screens[0].state == "error")


def test_the_key_server_stops_answering(sim, tv):
    tv.keyserver.commands.sock.settimeout(0.2)
    with sim.lock:                          # holds back every reply
        wait_for(lambda: "timed out" in tv.keyserver.status)
        assert tv.keyserver.commands is None
    wait_for(lambda: tv.keyserver.status.startswith("connected"))


@pytest.mark.parametrize("rid, status", [(8, "polling is not initialized"), (0, "internal error")])
def test_the_key_server_refuses_to_start(tmp_path, sim, rid, status):
    sim.refuse = {rid: {8: 4, 0: 14}[rid]}
    hub = make_key_server_hub(tmp_path, sim.port)
    wait_for(lambda: status in hub.keyserver.status)
    sim.refuse = {24: 6}                    # an old firmware without discovery is fine
    wait_for(lambda: hub.keyserver.status.startswith("connected"))


# ---------------------------------------------------------------- the key server test page
@pytest.fixture
def tester(tv):
    assert tv.tester.do({"do": "start"}) is None
    yield tv.tester
    tv.tester._stop()


def test_keys_only_go_to_the_test_page(sim, tv, tester):
    for code in (A, 0x80 | A, X, MENU):
        sim.press(1001, code)
    wait_for(lambda: len(tester.state()["keys"]) == 4)
    keys = tester.state()["keys"]
    assert [(k["terminal"], k["code"], k["key"], k["held"]) for k in keys] == [
        (1, A, "a", False), (1, A, "a", True), (1, X, None, False), (1, MENU, "menu", False)]
    assert [s.state for s in tv.screens] == ["browse"] * 2 and "tested" in tv.press({"screen": 1, "key": "a"})
    tester.do({"do": "button", "name": "A", "event": keys[0]["number"]})
    tester.do({"do": "button", "name": "B", "event": keys[0]["number"]})
    tester.do({"do": "button", "name": "Cross up", "event": None})
    tester.do({"do": "button", "name": "Z", "event": None})
    assert {n: b["right"] for n, b in tester.buttons.items()} == {"A": True, "B": False, "Cross up": False, "Z": True}
    tester.do({"do": "stop"})
    time.sleep(1.1)
    sim.press(1001, A)
    wait_for(lambda: tv.screens[0].state == "info")


def test_channels_and_controllers_by_hand(sim, tv, tester):
    assert tester.do({"do": "tune", "terminal": 1, "channel": 40, "gamecube": 3}) is None
    assert (sim.rooms[1001].channel, sim.rooms[1001].slot) == (40, (5, 0)) and sim.routes == {5: 0}
    assert tester.do({"do": "tune", "terminal": 1, "channel": 41, "program": 7}) is None
    assert (sim.rooms[1001].channel, sim.rooms[1001].program) == (41, 7) and sim.routes == {}
    assert tester.state()["keep"] == [("Screen 1", ["gamecube_channel = 40", "gamecube_slot = 3", "menu_channel = 41", "menu_program = 7"])]
    sim.rooms[70000].channel = 5
    assert tester.do({"do": "status", "terminal": 2}) is None and "channel 5" in tester.state()["tvs"][1]["tv"]
    sim.rooms[70000].deaf = True
    assert "can't read" in tester.do({"do": "status", "terminal": 2})
    tester.do({"do": "stop"})               # everything is as before
    wait_for(lambda: (sim.rooms[1001].channel, sim.rooms[1001].program) == (11, 0))


@pytest.mark.parametrize("message", [
    {}, {"do": "x"}, {"do": "tune"}, {"do": "tune", "terminal": 1, "channel": "4"}, {"do": "tune", "terminal": 1, "channel": 256},
    {"do": "tune", "terminal": 9, "channel": 4}, {"do": "tune", "terminal": 1, "channel": 4, "gamecube": 4}, {"do": "status", "terminal": [1]},
    {"do": "address", "terminal": 1, "address": 0}, {"do": "address", "terminal": 1, "address": 70000}, {"do": "button", "name": "Q"},
    {"do": "start", "terminal": 1, "x": 2, "on": 1} | {"do": "status"}])
def test_wrong_requests_to_the_test_page(tester, message):
    assert tester.do(message)


def test_a_tv_gets_its_screen_by_hand(tmp_path, sim):
    hub = make_key_server_hub(tmp_path, sim.port, address=0)
    wait_for(lambda: sim.rooms[70000].channel == 73)
    hub.tester.do({"do": "start"})
    sim.discover(1001)
    wait_for(lambda: hub.tester.state()["found"] == [1001])
    assert "no address" in hub.tester.do({"do": "status", "terminal": 1})
    assert hub.tester.do({"do": "address", "terminal": 1, "address": 1001}) is None
    wait_for(lambda: sim.table == {1: 1001, 2: 70000} and hub.keyserver.status.startswith("connected"))
    assert hub.tester.do({"do": "tune", "terminal": 1, "channel": 11}) is None and sim.rooms[1001].channel == 11
    assert hub.tester.state()["keep"] == [("Screen 1", ["address = 1001"])]
    hub.tester._stop()


def test_the_test_ends_when_the_page_is_closed(tv, monkeypatch):
    monkeypatch.setattr(kstest, "KEEP_SECONDS", 0.3)
    tv.tester.do({"do": "start"})
    wait_for(lambda: not tv.tester.on)
    assert not tv.keyserver.testing


def test_no_test_during_a_game(sim, tv):
    sim.press(1001, A)
    sim.press(1001, A)
    wait_for(lambda: tv.screens[0].state in ("loading", "playing"))
    assert "Screen 1" in tv.tester.do({"do": "start"}) and not tv.tester.on


def test_the_report(sim, tv, tester):
    sim.press(1001, X)
    tester.do({"do": "network"})
    tester.do({"do": "tune", "terminal": 1, "channel": 40, "gamecube": 0})
    wait_for(lambda: tester.state()["keys"])
    text = tester.report()
    for part in ("connected, firmware 1.10.0", "ok      The key server answers", "keys     < RR_KEYS", "RW_TV_CONTROL    01 00 01 00 2b 28 02 00",
                 "gamecube_channel = 40", "RC_REGISTER_GT2  02 00 01 11 70 00"):
        assert part in text
    assert text.count("> RC_REGISTER_GT2") == 2


def test_test_page_without_a_key_server(tmp_path):
    hub = app.build(make_config(tmp_path, ('"10.20.1.128"', '"127.0.0.1"'), ("51511", "9")), load_games(), demo=True)
    state = hub.tester.state()
    assert not state["driver"] and "settings page" in hub.tester.do({"do": "start"}) and hub.tester.do({"do": "network"}) is None
    assert hub.tester.state()["network"][0][0] is False and "driver log" in hub.tester.report()


# ---------------------------------------------------------------- settings and monitors
@pytest.mark.parametrize("old, new, text", [
    ("port = 8080", 'port = "x"', "port in"), ("terminal = 2", "terminal = 1", "same terminal"),
    ("play_minutes = 60", "play_minutes = 0", "no limit"), ("play_minutes = 60", "play_minutes = -1", "0 to 1440"),
    ("attract_seconds = 12", "attract_seconds = 0", "3 to 600"),
    ('driver = "log"', 'driver = "x"', 'has to be "log" or "eicp"'), ("boot_seconds = 10", "boot_seconds = -1", "0 to 600"),
    ("gamecube_slot = 1", "gamecube_slot = 4", "0 to 3"), ("monitor = 2", "monitr = 2", "no monitor"),
    ("[menu]", "[menus]", "no \\[menu\\]"), ("[server]", "[server", "harbor.toml"),
    ("menu_channel = 11", "menu_channel = 256", "0 to 255"), ("terminal = 2", "terminal = 0", "1 to 120")])
def test_mistakes_in_the_settings(tmp_path, old, new, text):
    with pytest.raises(ConfigError, match=text):
        make_config(tmp_path, (old, new))


def test_settings_from_version_0_1_0_still_work(tmp_path):
    new = ("address", "menu_program", "key_port")
    text = "\n".join(line for line in EXAMPLE.splitlines() if not line.startswith(new))
    (tmp_path / "harbor.toml").write_text(text, "utf-8")
    assert [(s.address, s.menu_program, s.key_port) for s in Config(tmp_path / "harbor.toml").screens] == [(0, 0, 0)] * 2


def test_games():
    games = load_games()
    assert len(games) == 35 and len({g.bank for g in games}) == 35


def test_monitors():
    text = "Monitors: 2\n 0: +HDMI-2 1920/510x1080/290+1920+0  HDMI-2\n 1: +*HDMI-1 1920/510x1080/290+0+0  HDMI-1\n"
    assert kiosk.parse_xrandr(text) == [(0, 0, 1920, 1080), (1920, 0, 1920, 1080)]


# ---------------------------------------------------------------- the menu and the drive
@pytest.mark.parametrize("ours, theirs", [
    ("Legend of Zelda: Wind Waker", "The Legend of Zelda The Wind Wa"), ("Zelda: Twilight Princess", "LEGEND_OF_ZELDA_TWILIGHT_PRINCE"),
    ("Star Wars: Rogue Squadron II", "Star Wars Rogue Squadron 2"), ("Star Wars: Rogue Squadron 3", "Star Wars Rogue Squadron III"),
    ("Mario Kart: Double Dash!!", "Mario Kart Double Dash"), ("Wario Ware Inc. Mega Party Games", "WarioWare, Inc.: Mega Party Game"[:31]),
    ("TMNT", "Teenage Mutant Ninja Turtles"), ("Pokemon XD: Gale of Darkness", "Pok\xe9mon XD Gale of Darkness"), ("Chibi Robo", "Chibi-Robo!"),
    ("Legend of Zelda: Collector's Ed.", "Zelda Collectors Edition"), ("1080: Avalanche", "1080 AVALANCHE"), ("Geist", "GEIST"),
    ("Legend of Zelda: Collector's Ed.", "Legend of Zelda: Collector's E"),
    ("Paper Mario: The 1000-Year Door", "Paper Mario 1000 Year Door"), ("Kirby Air Ride", "Kirby's Air Ride"),
    ("The Urbz: Sims in the City", "Urbz, The"), ("WarioWare", "Wario Ware")])
def test_same_game(ours, theirs):
    assert same_game(ours, theirs)


@pytest.mark.parametrize("ours, theirs", [("Metroid Prime 2 Echoes", "Metroid Prime"), ("Mario Golf", "MarioParty6"),
                                          ("Mario Party 5", "Mario Party 6"), ("TMNT", "Teenage Mutant Ninja Turtles 2")])
def test_other_games(ours, theirs):
    assert not same_game(ours, theirs)


def test_no_two_games_of_the_menu_are_mixed_up():
    games = load_games()
    assert [(a.title, b.title) for a in games for b in games if a.bank != b.bank and same_game(a.title, b.title)] == []


@pytest.fixture
def catalog(tmp_path):
    (tmp_path / "covers").mkdir()
    (tmp_path / "games.json").write_text(json.dumps([
        {"bank": n, "title": t, "rating": "E", "text": ""} for n, t in ((2, "Animal Crossing"), (3, "Geist"), (4, "Mario Golf"))]))
    path = tmp_path / "games.json"
    c = Catalog(load_games(path), path=path, covers=tmp_path / "covers", log=lambda text: None)
    c.path = path
    return c


def banks(catalog):
    return [g.bank for g in catalog.shown]


def test_empty_banks_are_hidden_and_wrong_ones_reported(catalog):
    assert banks(catalog) == [2, 3, 4] and catalog.snapshot()["checked"] is None
    catalog.set_drive({0: "Card Program", 1: None, 2: "ANIMAL CROSSING", 3: None, 4: "Mario Party 5", 5: "Ikaruga"})
    assert banks(catalog) == [2, 4]
    assert [n.split(":")[0] for n in catalog.notes] == ["bank 3, Geist", "bank 4, Mario Golf", "bank 5"]
    assert "hidden" in catalog.notes[0] and '"drive_title": "Mario Party 5"' in catalog.notes[1] and "Ikaruga" in catalog.notes[2]
    catalog.set_drive({2: "Animal Crossing", 3: "Geist"})
    assert banks(catalog) == [2, 3] and "no such bank" in catalog.notes[0]
    catalog.hide_empty = False
    catalog.set_drive({n: None for n in range(5)})
    assert banks(catalog) == [2, 3, 4] and len(catalog.notes) == 3 and "hidden" not in catalog.notes[0]


def test_the_menu_is_edited_while_harbor_runs(catalog, tmp_path):
    calls = []
    catalog.changed = lambda: calls.append(1)
    catalog.reload()
    assert not calls
    catalog.set_drive({2: "Animal Crossing", 3: "Geist", 4: "Mario Party 5"})
    entry = {"bank": 4, "title": "Mario Golf", "rating": "E", "text": "", "drive_title": "Mario Party 5"}
    catalog.path.write_text(json.dumps([entry]))
    catalog.reload()
    assert banks(catalog) == [4] and len(calls) == 2 and all("not in the menu" in n for n in catalog.notes)
    catalog.path.write_text("[oops")
    catalog.reload()
    assert banks(catalog) == [4]
    (tmp_path / "covers" / "4.jpg").write_bytes(b"x")
    catalog.path.write_text(json.dumps([entry, {**entry, "bank": 3, "title": "Geist", "drive_title": ""}]))
    catalog.reload()
    page = catalog.describe()
    assert page["shown"] == [4, 3] and page["games"][4]["cover"].startswith("/covers/4.jpg?") and page["games"][3]["cover"] is None


@pytest.mark.parametrize("change, text", [
    ({"bank": "4"}, "has to be a number"), ({"bank": 300}, "0 to 254"), ({"bank": 2}, "no two games"), ({"rating": "X"}, "rating"),
    ({"title": 1}, "has to be a text"), ({"colour": "red"}, "colour")])
def test_mistakes_in_the_game_list(tmp_path, change, text):
    game = {"bank": 2, "title": "One", "rating": "E", "text": ""}
    (tmp_path / "g.json").write_text(json.dumps([game, {**game, "bank": 4, **change}]))
    with pytest.raises(ConfigError, match=text):
        load_games(tmp_path / "g.json")


def test_a_screen_follows_the_list(catalog, tmp_path, hw):
    s = Screen(1, make_config(tmp_path).screens[0], catalog, hw, hw, History(print, ":memory:"), 3, 0, lambda text: None, lambda: None)
    full = {2: "Animal Crossing", 3: "Geist", 4: "Mario Golf"}
    press(s, "down", "a")
    catalog.set_drive({**full, 2: None})
    press(s, GAMES_CHANGED)
    assert (s.state, s.game.title, s.selected) == ("info", "Geist", 0)
    catalog.set_drive({**full, 3: None})                    # the game on the order screen is gone
    press(s, GAMES_CHANGED)
    assert (s.state, s.game.title, s.selected) == ("browse", "Animal Crossing", 0)
    press(s, "down", "a", "a")
    catalog.set_drive({**full, 4: None})                    # and here the one that is running
    press(s, GAMES_CHANGED)
    s.tick(), s.tick(), s.tick()
    assert (s.state, s.game.title) == ("playing", "Mario Golf") and s.snapshot()["game"] == 4
    press(s, "menu", "a")
    assert (s.state, s.game.title) == ("browse", "Geist")
    catalog.set_drive({2: None, 3: None, 4: None})
    press(s, GAMES_CHANGED, "a", "down", "right", "menu")
    assert s.state == "browse" and s.game is None and s.snapshot()["game"] is None
    catalog.set_drive(full)
    press(s, GAMES_CHANGED, "a")
    assert s.state == "info" and s.game.title == "Animal Crossing"


def test_the_drive_is_read_when_it_can_have_changed():
    d, again, seen = FakeDevice({0x11: 4}), FakeDevice({0x11: 4}, locked=1), []
    d.titles = {1: ""}
    unit = make_unit(d, again)
    unit.drive = seen.append
    for _ in range(3):
        unit.watch()
    assert seen == [{0: "Game 0", 1: None, 2: "Game 2", 3: "Game 3"}] and d.titles_read == 4
    unit.check_drive()
    unit.watch()
    assert len(seen) == 2
    d.replies[0x04] = 4
    with pytest.raises(HardwareError, match="empty"):
        unit.launch(1, 0)
    unit.watch()
    assert len(seen) == 3
    d.unplugged = True
    unit.watch()
    assert len(seen) == 4 and again.titles_read == 4


def test_titles_of_a_unit_that_is_not_ready_are_ignored():
    d, seen = FakeDevice({0x11: 3}, state=(1, 1, 0)), []     # it restarts while the titles are read
    unit = make_unit(d)
    unit.drive = seen.append
    unit.watch()
    assert not seen and unit.unread


# ---------------------------------------------------------------- play history
def played(history, days=0):
    return [(p["title"], p["seconds"], p["reason"]) for p in history.summary(days)["last"]]


def test_history_of_a_game(timed):
    s, clock = timed
    assert played(s.history) == [("Animal Crossing", 0, "running")]
    clock.run(s, 121)
    assert played(s.history) == [("Animal Crossing", 120, "running")]       # written every minute
    press(s, "menu")
    clock.run(s, 1000)                      # the pause doesn't count
    press(s, "b")
    clock.run(s, 180)
    assert s.state == "timeup"
    press(s, "a")
    clock.run(s, 30)
    press(s, "menu", "a")
    assert played(s.history) == [("Animal Crossing", 330, "the guest quit")]
    assert s.history.summary()["orders"] == 2


@pytest.mark.parametrize("keys, reason", [
    (["menu", "a"], "the guest quit"), ([LOST], "the GameCube unit was restarted"), ([301, "b"], "the time was up"),
    ([301, 300], "no answer when the time was up")])
def test_how_a_game_ended(timed, keys, reason):
    s, clock = timed
    for k in keys:
        press(s, k) if isinstance(k, str) else clock.run(s, k)
    assert [r for _, _, r in played(s.history)] == [reason] and s.play is None


def test_a_game_that_never_ran_is_not_in_the_history(screen, hw):
    press(screen, "a", "a", "b")
    hw.broken = {"launch"}
    press(screen, "a")
    assert screen.state == "error" and played(screen.history) == []


def test_history_file(tmp_path):
    path, lines, games = tmp_path / "history.db", [], load_games()
    h = History(lines.append, path)
    now = time.time()
    for days_ago, game, seconds in ((40, 0, 600), (3, 1, 3600), (0, 1, 1800), (0, 2, 60)):
        row = h.start("Screen 1", games[game])
        h.update(row, seconds, 1, "the guest quit")
        h.db.execute("UPDATE plays SET started = ? WHERE id = ?", (int(now - days_ago * 86400), row))
    h.start("Zimmer; \"2\"", games[3])
    h = History(lines.append, path)         # harbor was killed and started again
    assert played(h)[0] == (games[3].title, 0, "harbor was stopped")
    assert [h.summary(d)["plays"] for d in (1, 7, 30, 0)] == [3, 4, 4, 5]
    assert h.summary()["games"][0] == {"name": games[1].title, "plays": 2, "seconds": 5400}
    text = h.spreadsheet().decode("utf-8-sig").splitlines()
    assert len(text) == 6 and text[0].startswith("Start,End,Screen") and ",60.0,1,the guest quit" in text[2]
    assert not lines


def test_a_broken_disk_does_not_stop_a_game(tmp_path):
    (tmp_path / "history.db").write_bytes(b"this is not a database, it is only text" * 50)
    lines = []
    h = History(lines.append, tmp_path / "history.db")
    assert "isn't kept" in lines[0]
    h.db.execute("DROP TABLE plays")
    for _ in range(3):
        h.update(h.start("Screen 1", load_games()[0]), 60, 1)
    assert len(lines) == 2


def test_history_pages(tmp_path):
    hub = app.build(make_config(tmp_path, ("port = 8080", "port = 0")), load_games(), demo=True)
    server = make_server(hub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hub.history.start("Screen 1", load_games()[0])
    url = "http://127.0.0.1:%d" % server.server_address[1]
    assert json.load(urllib.request.urlopen(url + "/api/history?days=1"))["plays"] == 1
    assert json.load(urllib.request.urlopen(url + "/api/history?days=x"))["plays"] == 1
    with urllib.request.urlopen(url + "/history.csv") as r:
        assert "attachment" in r.headers["Content-Disposition"] and b"Animal Crossing" in r.read()
    server.shutdown()


# ---------------------------------------------------------------- attract mode
@pytest.fixture
def idle(tmp_path, hw, catalog, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(screen_module, "time", clock)
    s = Screen(1, make_config(tmp_path).screens[0], catalog, hw, hw, History(print, ":memory:"), 3, 0, lambda text: None,
               lambda: None, 5, 10)
    press(s, "down")
    return s, clock


def test_attract_mode(idle, hw):
    s, clock = idle
    clock.run(s, 299)
    press(s, "a")
    clock.run(s, 299)
    assert s.state == "info"
    clock.run(s, 2)
    seen = []
    for _ in range(12):
        assert s.state == "attract"
        seen.append(s.game.bank)
        clock.run(s, 10)
    assert all(sorted(seen[i:i + 3]) == [2, 3, 4] for i in (0, 3, 6, 9))      # each game once before the next round
    assert all(a != b for a, b in zip(seen, seen[1:])) and not hw.take()
    shown = s.game
    press(s, "a")
    assert (s.state, s.game) == ("info", shown)
    clock.run(s, 301)
    shown = s.game
    press(s, "b")
    assert (s.state, s.game) == ("browse", shown)
    clock.run(s, 301)
    press(s, "menu")
    assert s.state == "browse" and hw.take() == [("tune", 1, 11)]


def test_attract_mode_leaves_a_game_alone(idle):
    s, clock = idle
    press(s, "a", "a")
    clock.run(s, 4000)
    assert s.state == "playing"
    press(s, "menu")
    clock.run(s, 4000)
    assert s.state == "quit"
    press(s, "a")
    clock.run(s, 301)
    assert s.state == "attract"


def test_attract_mode_when_the_list_changes(idle, catalog):
    s, clock = idle
    clock.run(s, 301)
    catalog.set_drive({2: None, 3: "Geist", 4: None})
    press(s, GAMES_CHANGED)
    clock.run(s, 25)
    assert (s.state, s.game.title) == ("attract", "Geist")
    catalog.set_drive({2: None, 3: None, 4: None})
    press(s, GAMES_CHANGED)
    clock.run(s, 25)
    assert s.state == "browse" and s.game is None
    catalog.set_drive({2: "Animal Crossing"})
    press(s, GAMES_CHANGED, "up")
    clock.run(s, 301)
    assert (s.state, s.game.title) == ("attract", "Animal Crossing")
