"""What the screens need from the hardware, and the stand-ins that only write it down.

A driver raises HardwareError when a command didn't work. `status` is one line for the control page.
"""


class HardwareError(Exception):
    pass


def polling_slot(gamecube):
    """The key server's polling slot for a GameCube's controller. Polling slot 1 is for the menus."""
    return gamecube + 2


def controller_number(gamecube):
    """The controller the GameCube unit has to listen to on its serial line from the key server. It counts them from 0, the
    key server counts its polling slots from 1."""
    return polling_slot(gamecube) - 1


class LogGameCube:
    status = "not used, commands are only logged"

    def __init__(self, log):
        self.log = log

    def start(self, lost, drive):
        """lost(slot) is called when a game has ended because the unit was restarted, drive(banks) when the titles on the drive
        have been read. banks: bank -> title, or None if the bank is empty."""

    def check_drive(self):
        """Read the titles again."""

    def close(self):
        """Another driver takes over."""

    def launch(self, bank, slot):
        self.log("GC   StartGame bank %d on GameCube %d (not sent)" % (bank, slot))

    def stop(self, slot):
        self.log("GC   StopGame on GameCube %d (not sent)" % slot)

    def pause(self, slot):
        """The unit presses START for the guest and then ignores the guest's controller."""
        self.log("GC   HaltGame on GameCube %d (not sent)" % slot)

    def resume(self, slot):
        """It presses START again and lets the controller through."""
        self.log("GC   ResumeGame on GameCube %d (not sent)" % slot)


class LogKeyServer:
    """Keys then only come in over HTTP (POST /api/key) and from the control page."""
    status = "not used, commands are only logged"

    def __init__(self, log):
        self.log = log

    def start(self, on_key):
        """on_key(terminal, key) is called for every key press; key is one of screen.KEYS."""

    def close(self):
        """Another driver takes over."""

    def route_keys(self, terminal, slot):
        """Send the terminal's controller to a GameCube."""
        self.log("KSR  RC_ROUTE_KYS terminal %d -> GameCube %d, RC_START_SLOT_POLL (not sent)" % (terminal, slot))

    def clear_route(self, terminal):
        self.log("KSR  clear route of terminal %d, stop slot poll (not sent)" % terminal)

    def tune(self, terminal, channel):
        """Change the terminal's TV: to the GameCube's channel if its controller is routed, otherwise to the menu."""
        self.log("KSR  RC_TV_TUNE terminal %d -> channel %d (not sent)" % (terminal, channel))
