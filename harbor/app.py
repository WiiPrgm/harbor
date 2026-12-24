"""Put the parts together and run them."""
import argparse
import signal
import sys
import threading
import time

from . import __version__, winusb
from .config import ConfigError, load, load_games
from .history import FILE
from .kiosk import Kiosk
from .screen import Screen
from .server import Hub, make_server
from .settings import Settings, make_gamecube, make_history, make_keyserver, start_gamecube, start_keyserver, times


def build(config, games, demo=False, history_file=FILE):
    """The hub with its screens and drivers, nothing started yet."""
    hub = Hub(config, games)
    hub.history = make_history(config, hub.log, demo, history_file)
    hub.settings = Settings(hub, demo, history_file)
    hub.gamecube, hub.keyserver = make_gamecube(config, hub.log, demo), make_keyserver(config, hub.log, demo)
    boot_seconds, play_minutes, *others = times(config)
    hub.screens = [Screen(i, s, hub.catalog, hub.gamecube, hub.keyserver, hub.history, boot_seconds, play_minutes, hub.log, hub.changed,
                          *others) for i, s in enumerate(config.screens, 1)]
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
    start_keyserver(hub)
    start_gamecube(hub)
    for s in hub.screens:
        s.start()
    threading.Thread(target=hub.watch_files, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not args.no_kiosk:
        hub.kiosk = Kiosk(config, hub.log)
        hub.kiosk.start()
    signal.signal(signal.SIGTERM, signal.default_int_handler)       # stop the same way as with Ctrl-C
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        if hub.kiosk:
            hub.kiosk.stop()
