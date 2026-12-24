"""Put the parts together and run them."""
import argparse
import signal
import sys
import threading
import time

from . import __version__, winusb
from .config import ConfigError, load, load_games
from .eicp import KeyServer
from .hardware import LogGameCube, LogKeyServer
from .history import FILE
from .kiosk import Kiosk
from .msa500 import Msa500
from .screen import Screen
from .server import Hub, make_server


def make_gamecube(config, log, demo):
    driver = "log" if demo else config.gamecube["driver"]
    if driver == "log":
        return LogGameCube(log)
    if driver == "msa500":
        return Msa500(log, config.gamecube["unlock_key"])
    raise ConfigError("harbor.toml: driver in [gamecube] has to be \"msa500\" or \"log\"")


def make_keyserver(config, log, demo):
    driver = "log" if demo else config.keyserver["driver"]
    if driver == "log":
        return LogKeyServer(log)
    if driver == "eicp":
        return KeyServer(log, config.keyserver["host"], config.keyserver["port"], config.screens)
    raise ConfigError("harbor.toml: driver in [keyserver] has to be \"log\" or \"eicp\"")


def build(config, games, demo=False, history_file=FILE):
    """The hub with its screens and drivers, nothing started yet. Without a GameCube unit nothing is really played, so the
    history isn't kept."""
    real = not demo and config.gamecube["driver"] == "msa500"
    hub = Hub(config, games, history_file if real else ":memory:")
    hub.gamecube, hub.keyserver = make_gamecube(config, hub.log, demo), make_keyserver(config, hub.log, demo)
    hub.screens = [Screen(i, s, hub.catalog, hub.gamecube, hub.keyserver, hub.history,
                          config.gamecube["boot_seconds"], config.menu["play_minutes"], hub.log, hub.changed,
                          config.menu["attract_minutes"], config.menu["attract_seconds"], config.menu["quit_minutes"])
                   for i, s in enumerate(config.screens, 1)]
    return hub


def main():
    parser = argparse.ArgumentParser(prog="harbor", description="The LodgeNet GameCube menu on two TVs.")
    parser.add_argument("--demo", action="store_true", help="only log the commands, for the GameCube unit too")
    parser.add_argument("--no-kiosk", action="store_true", help="don't open the menus on the monitors")
    parser.add_argument("--setup-usb", action="store_true", help=argparse.SUPPRESS)     # winusb.py starts harbor with this
    parser.add_argument("--version", action="version", version="harbor " + __version__)
    args = parser.parse_args()
    if args.setup_usb:
        return winusb.install() if sys.platform == "win32" else "harbor: --setup-usb is for Windows"
    try:
        config = load()
        hub = build(config, load_games(), args.demo)
        server = make_server(hub)
    except ConfigError as e:
        return "harbor: %s" % e
    except OSError as e:
        return "harbor: can't listen on %s:%d (%s). Is harbor already running?" % (
            config.server["listen"], config.server["port"], e)
    hub.log("harbor %s, %d games. Control page: http://127.0.0.1:%d/" % (
        __version__, len(hub.catalog.games), config.server["port"]))
    if sys.platform == "win32" and not args.demo and config.gamecube["driver"] == "msa500":
        winusb.setup(hub.log)
    hub.keyserver.start(lambda terminal, key: hub.press({"terminal": terminal, "key": key}))
    hub.gamecube.start(hub.lost, hub.catalog.set_drive)
    for s in hub.screens:
        s.start()
    threading.Thread(target=hub.watch_files, daemon=True).start()
    kiosk = Kiosk(config, hub.log)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not args.no_kiosk:
        kiosk.start()
    signal.signal(signal.SIGTERM, signal.default_int_handler)       # stop the same way as with Ctrl-C
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        kiosk.stop()
