"""Open one full-screen browser per monitor and keep it open."""
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

LINUX = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge")
WINDOWS = (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
           r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
MAC = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
       "/Applications/Chromium.app/Contents/MacOS/Chromium")


def find_browser(configured):
    if configured:
        return configured if Path(configured).exists() else shutil.which(configured)
    if sys.platform.startswith("linux"):
        return next(filter(None, map(shutil.which, LINUX)), None)
    return next((p for p in (WINDOWS if sys.platform == "win32" else MAC) if Path(p).exists()), None)


def parse_xrandr(text):
    """[(x, y, width, height)] from `xrandr --listmonitors`, left to right."""
    found = re.findall(r"^\s*\d+: \S+ (\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)", text, re.M)
    return sorted((int(x), int(y), int(w), int(h)) for w, h, x, y in found)


def monitors():
    """[(x, y, width, height)] of the connected monitors, left to right. Empty if that can't be found out."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        ctypes.windll.user32.SetProcessDPIAware()
        found = []
        callback = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                      wintypes.LPARAM)

        def add(_monitor, _dc, rect, _data):
            r = rect.contents
            found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
            return 1
        ctypes.windll.user32.EnumDisplayMonitors(None, None, callback(add), 0)
        return sorted(found)
    if sys.platform.startswith("linux") and shutil.which("xrandr"):
        out = subprocess.run(["xrandr", "--listmonitors"], capture_output=True, text=True)
        return parse_xrandr(out.stdout)
    return []


def command(browser, url, profile, place, extra_flags):
    x, y, w, h = place
    flags = ["--kiosk", "--app=" + url, "--user-data-dir=%s" % profile, "--window-position=%d,%d" % (x, y),
             "--window-size=%d,%d" % (w, h), "--no-first-run", "--no-default-browser-check", "--noerrdialogs",
             "--disable-session-crashed-bubble", "--disable-infobars", "--disable-features=Translate",
             "--password-store=basic"]
    if sys.platform.startswith("linux"):
        flags.append("--ozone-platform=x11")        # under Wayland a program can't choose its monitor, through X it can
    return [browser, *flags, *extra_flags]


class Kiosk:
    def __init__(self, config, log):
        self.config, self.log = config, log
        self.stopped, self.processes = None, {}

    def start(self):
        self.stopped, self.processes = threading.Event(), {}
        browser, places = find_browser(self.config.kiosk["browser"]), monitors()
        port = self.config.server["port"]
        if not browser:
            self.log("no Chromium, Chrome or Edge found: open the pages /1, /2 ... yourself, or set browser in "
                     "harbor.toml")
            return
        for number, screen in enumerate(self.config.screens, 1):
            url = "http://127.0.0.1:%d/%d" % (port, number)
            if not 1 <= screen.monitor <= len(places):
                self.log("[%s] monitor %d not found (%d connected). Its menu is at %s" % (
                    screen.name, screen.monitor, len(places), url))
                continue
            profile = Path.home() / ".harbor" / ("screen%d" % number)      # its own profile = its own window
            cmd = command(browser, url, profile, places[screen.monitor - 1], self.config.kiosk["extra_flags"])
            threading.Thread(target=self._keep_open, args=(number, screen.name, cmd, self.stopped, self.processes), daemon=True).start()

    def _keep_open(self, number, name, cmd, stopped, processes):
        while not stopped.is_set():
            try:
                process = processes[number] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                self.log("[%s] the browser didn't start: %s" % (name, e))
                return
            if stopped.is_set():                    # just now
                process.terminate()
            code = process.wait()
            if code == 0 or stopped.is_set():       # closed by hand
                return
            self.log("[%s] the browser stopped (code %d), starting it again" % (name, code))
            time.sleep(2)

    def stop(self):
        self.stopped.set()
        for p in list(self.processes.values()):
            p.terminate()

    def restart(self):
        """The windows have to be on other monitors. A browser that is still closing would keep its new window from opening."""
        self.stop()
        for p in list(self.processes.values()):
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.start()
