"""What the screens need from the hardware, and the stand-ins that only write it down.

A driver raises HardwareError when a command didn't work. `status` is one line for the control page.
"""


class HardwareError(Exception):
    pass


class LogGameCube:
    status = "not used, commands are only logged"

    def __init__(self, log):
        self.log = log

    def launch(self, bank, slot):
        self.log("GC   StartGame bank %d on GameCube %d (not sent)" % (bank, slot))

    def stop(self, slot):
        self.log("GC   StopGame on GameCube %d (not sent)" % slot)


class LogKeyServer:
    """Keys then only come in over HTTP (POST /api/key) and from the control page."""
    status = "not used, commands are only logged"

    def __init__(self, log):
        self.log = log

    def start(self, on_key):
        """on_key(terminal, key) is called for every key press; key is one of screen.KEYS."""

    def route_keys(self, terminal, slot):
        """Send the terminal's controller to a GameCube."""
        self.log("KSR  RC_ROUTE_KYS terminal %d -> GameCube %d, RC_START_SLOT_POLL (not sent)" % (terminal, slot))

    def clear_route(self, terminal):
        self.log("KSR  clear route of terminal %d, stop slot poll (not sent)" % terminal)

    def tune(self, terminal, channel):
        self.log("KSR  RC_TV_TUNE terminal %d -> channel %d (not sent)" % (terminal, channel))
