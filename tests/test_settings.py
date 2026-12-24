"""The settings page: harbor.toml is changed by the page or by hand while harbor runs."""
import json
import threading
import time
import urllib.request

import pytest
from test_harbor import (A, DOWN, EXAMPLE, FakeDevice, app, hw, idle, catalog, kiosk, make_config, post, press, screen, sim, tester,   # noqa: F401
                         tv, wait_for, web)

from harbor import settings
from harbor.config import ConfigError, load_games
from harbor.hardware import HardwareError
from harbor.msa500 import Msa500
from harbor.screen import RESET, TIMES_CHANGED


# ---------------------------------------------------------------- the file
def test_only_the_value_changes():
    new = settings.change(EXAMPLE, {("menu", 0, "price"): 'free "today" # really', ("menu", 0, "stretch"): True, ("screen", 1, "address"): 70000,
                                    ("screen", 0, "menu_channel"): 73, ("keyserver", 0, "driver"): "eicp"})
    old, new = EXAMPLE.splitlines(), new.splitlines()
    assert [b for a, b in zip(old, new) if a != b] == [
        'driver = "eicp"             # "log" only writes down what would be sent. "eicp" is the real one.',
        r'price = "free \"today\" # really"',
        "stretch = true              # true fills a 4:3 TV instead of adding black bars", "menu_channel = 73", "address = 70000"]
    assert len(old) == len(new) and new.index("address = 70000") > new.index('name = "Screen 2"')


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_a_missing_setting_is_added(ending):
    text = "[[screen]] # one|name = 'a'  # b||# two|[[screen]]|name = 'c'".replace("|", ending)
    text = settings.change(text, {("screen", 0, "address"): 5, ("screen", 1, "address"): 6, ("screen", 1, "name"): "ü"})
    assert text == "[[screen]] # one|name = 'a'  # b|address = 5||# two|[[screen]]|name = \"ü\"|address = 6|".replace("|", ending)


@pytest.mark.parametrize("text", ["menu = {price = '1'}", "[menu]\n'price' = '1'", "menu.price = '1'", '[menu]\nprice = """\na"""',
                                  "[menu]\nx = '''\nprice = 1'''\n", "[menu]\nprice = [\n1]", "[x]"])
def test_a_file_that_is_written_in_another_way_is_left_alone(text):
    with pytest.raises(ConfigError, match="editor"):
        settings.change(text, {("menu", 0, "price"): "2"})


@pytest.mark.parametrize("wanted, text", [
    ({"menu": {"prize": "x"}}, "no setting prize"), ({"kiosk": {"browser": "x"}}, "no setting"), ({"server": {"port": 1}}, "no setting"),
    ({"gamecube": {"unlock_key": [1, 2]}}, "no setting"), ({"menu": 1}, "unknown"), ({"screens": {"x": {"name": "a"}}}, "unknown"),
    ({"screens": {"0": {"name": "a"}}}, "no such screen"), ({"screens": {"3": {"name": "a"}}}, "no such screen"),
    ({"menu": {"price": None}}, "can't be"), ({"menu": {"price": 5}}, "price"), ({"menu": {"stretch": 1}}, "stretch"),
    ({"menu": {"play_minutes": True}}, "play_minutes"), ({"menu": {"play_minutes": 0}}, "no limit"), ({"menu": {"price": "\ud800"}}, "encode"),
    ({"screens": {"1": {"address": 5}, "2": {"address": 5}}}, "same address"), ({"keyserver": {"port": 0}}, "1 to 65535")])
def test_wrong_settings_change_nothing(web, wanted, text):
    before = web.config.path.read_bytes()
    assert text in web.settings.save(wanted)
    assert web.config.path.read_bytes() == before and web.settings.version == 0 and len(list(web.config.path.parent.glob("harbor*"))) == 1


def test_an_edited_file_is_used_too(web):
    path = web.config.path
    good = path.read_text("utf-8")
    path.write_text(good.replace("$6.95 + tax", "$7") + "x", "utf-8")
    web.settings.check(), web.settings.check()
    assert "harbor.toml" in web.settings.problem and web.menu()["price"] == "$6.95 + tax" and web.settings.save({"menu": {"price": "$8"}})
    assert sum("ERROR" in line for line in web.lines) == 1
    path.write_text(good.replace("$6.95 + tax", "$7"), "utf-8")
    web.settings.check()
    assert not web.settings.problem and web.menu()["price"] == "$7"
    third = EXAMPLE[EXAMPLE.rindex("[[screen]]"):].replace(" = 2\n", " = 3\n").replace("slot = 1", "slot = 2") + "\n"
    path.write_text(good.replace("port = 0", "port = 81") + "\n" + third, "utf-8")
    web.settings.check()
    assert web.settings.status()["restart"] == ["the address of the control page", "the number of screens"] and len(web.config.screens) == 2
    path.unlink()
    web.settings.check()
    assert web.settings.problem


# ---------------------------------------------------------------- the running menu
def test_menu_settings_are_used_at_once(web):
    screen, version = web.screens[0], web.catalog.version
    assert web.settings.save({"menu": {"price": "$5", "play_minutes": 30, "attract_minutes": 0}, "gamecube": {"boot_seconds": 2}}) is None
    assert web.menu()["price"] == "$5" and web.menu()["play_time"].startswith("30 ") and web.catalog.version > version
    assert (screen.play_seconds, screen.boot_seconds, screen.attract_after) == (1800, 2, 0)
    wait_for(lambda: screen.next_tick is None)          # nobody waits for the attract mode any more
    assert web.settings.status() == {"version": 1, "problem": "", "waiting": [], "restart": []}
    assert any("new settings: play_minutes" in line for line in web.lines)
    assert "# then the game is paused" in web.config.path.read_text("utf-8")


def test_a_running_game_keeps_its_tv_and_its_play_time(web):
    one = web.screens[0]
    post(web, {"screen": 1, "key": "a"}), post(web, {"screen": 1, "key": "a"})
    wait_for(lambda: one.state == "playing")
    assert web.settings.save({"screens": {"1": {"menu_channel": 12, "gamecube_slot": 2}, "2": {"menu_channel": 13}}, "menu": {
        "play_minutes": 0, "play_time": "", "price": ""}}) is None
    assert web.settings.status()["waiting"] == ["the game on Screen 1"] and one.config.menu_channel == 11 and one.minutes_left() == 60
    assert web.menu()["price"] == ""
    post(web, {"screen": 1, "key": "menu"}), post(web, {"screen": 1, "key": "a"})
    wait_for(lambda: one.state == "browse")
    assert any("terminal 1 -> channel 11" in line for line in web.lines[-3:])
    web.settings.check()                                # as every two seconds
    assert not web.settings.waiting and (one.config.menu_channel, one.config.gamecube_slot, web.screens[1].config.menu_channel) == (12, 2, 13)
    wait_for(lambda: all(any("terminal %d -> channel %d" % t in line for line in web.lines) for t in ((1, 12), (2, 13))))
    post(web, {"screen": 1, "key": "a"}), post(web, {"screen": 1, "key": "a"})
    wait_for(lambda: one.state == "playing")
    assert one.minutes_left() is None


def test_two_screens_can_change_places(web):
    assert "same terminal" in web.settings.save({"screens": {"1": {"terminal": 2}}})
    assert web.settings.save({"screens": {"1": {"terminal": 2}, "2": {"terminal": 1}}}) is None
    post(web, {"terminal": 1, "key": "down"})
    wait_for(lambda: web.screens[1].selected == 1)


def test_times_change_while_the_menu_is_up(idle):
    screen, _ = idle

    def attract_after(minutes):
        screen.set_times(3, 60, minutes, 12, 10)
        screen.key(TIMES_CHANGED)
        return screen.state, screen.next_tick is not None
    assert attract_after(0) == ("browse", False) and attract_after(5) == ("browse", True)
    screen.tick()
    assert attract_after(6) == ("attract", True) and attract_after(0) == ("browse", False)


def test_a_game_that_was_faster_than_the_new_settings_goes_on(screen, hw):
    press(screen, "a", "a", RESET)
    assert screen.state == "loading" and ("stop", 0) not in hw.take()


def test_over_http(web):
    state = json.load(urllib.request.urlopen(web.url + "/api/settings"))
    assert state["values"]["screens"]["1"]["menu_channel"] == 11 and state["ranges"]["attract_seconds"] == [3, 600] and state["demo"]
    assert "unlock_key" not in json.dumps(state)
    assert urllib.request.urlopen(web.url + "/settings").status == 200
    data = json.dumps({"menu": {"price": "5 €"}}).encode()
    request = urllib.request.Request(web.url + "/api/settings", data, {"Content-Type": "application/json"})
    assert urllib.request.urlopen(request).status == 200 and web.menu()["price"] == "5 €"
    assert "5 €" in web.config.path.read_text("utf-8")


# ---------------------------------------------------------------- the hardware
def test_the_key_server_is_turned_on_and_off(tmp_path, sim):
    config = make_config(tmp_path, ('"10.20.1.128"', '"127.0.0.1"'), ("51511", str(sim.port)), ('"msa500"', '"log"'))
    hub = app.build(config, load_games())
    settings.start_keyserver(hub)
    for s in hub.screens:
        s.start()
    assert hub.settings.save({"keyserver": {"driver": "eicp"}, "screens": {"1": {"address": 1001}}}) is None
    wait_for(lambda: sim.rooms[1001].channel == 11)     # connected, and the menu is on
    sim.press(1001, A)
    wait_for(lambda: hub.screens[0].state == "info")
    sim.discover(70000)
    wait_for(lambda: hub.settings.state()["found"] == [70000])
    server = hub.keyserver
    assert hub.settings.save({"screens": {"2": {"address": 70000, "menu_channel": 12}}}) is None and hub.keyserver is server
    wait_for(lambda: sim.table == {1: 1001, 2: 70000} and sim.rooms[70000].channel == 12)
    assert server.found == {70000}                      # the test page still knows
    sim.press(70000, DOWN)
    wait_for(lambda: hub.screens[1].selected == 1)
    assert hub.settings.save({"keyserver": {"driver": "log"}}) is None and not server.commands
    assert "only logged" in hub.keyserver.status


def test_what_worked_on_the_test_page_is_saved(sim, tv, tester):
    tester.do({"do": "tune", "terminal": 1, "channel": 40, "gamecube": 3}), tester.do({"do": "tune", "terminal": 1, "channel": 41})
    assert tester.do({"do": "save"}) is None and tester.state()["keep"] == []
    text = tv.config.path.read_text("utf-8")
    assert "menu_channel = 41\n" in text and "gamecube_channel = 40 " in text and "gamecube_slot = 3 " in text
    assert tv.settings.waiting == ["the key server test"] and tv.screens[0].config.menu_channel == 11
    tester.do({"do": "stop"})
    tv.settings.check()
    assert tv.screens[0].config.menu_channel == 41 and not tv.settings.waiting
    wait_for(lambda: sim.rooms[1001].channel == 41 and tv.keyserver.status.startswith("connected"))
    assert "RW_TV_CONTROL" in tester.report()           # nothing is lost


def test_another_gamecube_unit(tmp_path, monkeypatch):
    devices = [FakeDevice(), FakeDevice()]
    monkeypatch.setattr(settings, "Msa500", lambda log, key: Msa500(log, key, lambda: devices.pop(0)))
    monkeypatch.setattr(settings, "start_gamecube", lambda hub: None)
    file = tmp_path / "history.db"
    hub = app.build(make_config(tmp_path, ('"msa500"', '"log"')), load_games(), history_file=file)
    for s in hub.screens:
        s.start()
    assert not file.exists()
    assert hub.settings.save({"gamecube": {"driver": "msa500"}}) is None
    unit = hub.gamecube
    assert file.exists() and all(s.gamecube is unit and s.history is hub.history for s in hub.screens)
    wait_for(lambda: unit.dev is not None)              # the screens stop what may have run there
    assert hub.settings.save({"gamecube": {"driver": "log"}}) is None and unit.dev is None
    with pytest.raises(HardwareError):
        unit.stop(0)
    assert unit.dev is None and len(devices) == 1       # it doesn't open the unit again


def test_the_windows_move(tmp_path, monkeypatch):
    opened = []

    class Process:
        def __init__(self, cmd, **_):
            self.url = next(c for c in cmd if c.startswith("--app="))[-1]
            self.place, self.over = next(c for c in cmd if c.startswith("--window-position=")), threading.Event()
            opened.append(self)

        def wait(self, timeout=None):
            assert self.over.wait(timeout)
            return 1

        def terminate(self):
            self.over.set()
    monkeypatch.setattr(kiosk.subprocess, "Popen", Process)
    monkeypatch.setattr(kiosk, "find_browser", lambda _: "chrome")
    monkeypatch.setattr(kiosk, "monitors", lambda: [(0, 0, 800, 600), (800, 0, 800, 600)])
    hub = app.build(make_config(tmp_path), load_games(), demo=True)
    hub.kiosk = kiosk.Kiosk(hub.config, hub.log)
    hub.kiosk.start()
    wait_for(lambda: len(opened) == 2)
    hub.settings.save({"screens": {"1": {"monitor": 2}, "2": {"monitor": 1}}})
    wait_for(lambda: len(opened) == 4)
    assert all(p.over.is_set() for p in opened[:2]) and not any(p.over.is_set() for p in opened[2:])
    assert {p.url: p.place.split("=")[1] for p in opened[2:]} == {"1": "800,0", "2": "0,0"}
    hub.settings.save({"menu": {"price": "$1"}})
    hub.kiosk.stop()
    time.sleep(0.05)
    assert len(opened) == 4 and all(p.over.is_set() for p in opened)
