"""The GameCube unit (MSA-500) on USB: launch and stop games. The commands are the ones n0vacube uses.

Vendor control requests with a one-byte status as the reply. The unit is opened when it is first needed and opened again
after a USB error, so it can be plugged in or restarted while harbor runs.
"""
import threading
import time

from .hardware import HardwareError, controller_number

VID, PID = 0x1398, 0x0001
IN = 0xC0                                   # vendor request, device to host
TIMEOUT_MS = 15000
STARTING, BOOTLOADER = 0, 3

# Replies to 0x02, read from the 1.07 firmware (0x105DE). FAULTS last until the unit is restarted.
FAULTS = {4: "the unit's main board has a fault (its FPGA doesn't load)", 5: "the unit's drive doesn't react",
          6: "the unit's drive has no password feature, so the unit doesn't use it",
          7: "the unit can't exchange data with its drive (cable or adapter)",
          8: "the unit's drive refused LodgeNet's password"}
STATE = {STARTING: "the unit is still starting, try again in a minute", 2: "the unit is locked", **FAULTS}
NOT_READY = 5                               # 0x04's reply; 0x02 then says why
LAUNCH = {1: "there is no GameCube in that slot", 2: "that bank doesn't exist", 3: "bad channel", 4: "that bank is empty"}
STOP = {1: "there is no GameCube in that slot"}


def _open():
    try:
        import usb.core
    except ImportError:
        raise HardwareError("pyusb is missing: pip install -r requirements.txt")
    try:
        import libusb_package
        backend = libusb_package.get_libusb1_backend()
    except ImportError:
        backend = None                      # pyusb falls back to the system libusb
    try:
        dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend)
    except usb.core.NoBackendError:
        raise HardwareError("libusb is missing: pip install libusb-package")
    if dev is None:
        raise HardwareError("no GameCube unit found on USB (%04X:%04X)" % (VID, PID))
    try:
        dev.set_configuration()
    except (usb.core.USBError, NotImplementedError) as e:
        raise HardwareError("the GameCube unit is there, but can't be used (%s). Linux: install 99-harbor.rules. "
                            "Windows: restart harbor, it sets up the driver." % e)
    return dev


def _request(dev, request, value=0, index=0):
    return bytes(dev.ctrl_transfer(IN, request, value, index, 1, TIMEOUT_MS))[0]


class Msa500:
    DRIVE_CHECK_S = 3                       # the unit looks at its drive only after it has been unlocked

    def __init__(self, log, unlock_key, open_device=_open):
        self.log, self.key, self.open_device = log, unlock_key, open_device
        self.dev = None
        self.lock = threading.Lock()        # both screens share the unit
        self.status = "not connected yet"

    def _connect(self):
        dev = self.open_device()
        if _request(dev, 0x02) == BOOTLOADER:
            raise HardwareError("the GameCube unit has no working firmware, only its bootloader")
        if _request(dev, 0x13, *self.key):
            raise HardwareError("the GameCube unit refused the unlock key")
        give_up = time.monotonic() + self.DRIVE_CHECK_S
        while _request(dev, 0x02) == STARTING and time.monotonic() < give_up:
            time.sleep(0.1)
        self.log("GC   connected, %d banks" % _request(dev, 0x11))
        self.dev = dev

    def _send(self, request, value=0, index=0):
        """Send a command and return its status. After a USB error the unit is opened again and the command sent once
        more: launching a bank or stopping a slot twice does no harm. Pausing twice does: it presses START twice."""
        for attempt in (1, 2) if request not in (0x06, 0x07) else (2,):
            try:
                if self.dev is None:
                    self._connect()
                return _request(self.dev, request, value, index)
            except OSError as e:            # usb.core.USBError is one
                self.dev = None
                if attempt == 2:
                    raise HardwareError("USB error: %s" % e)

    def _command(self, name, request, value, index, errors):
        with self.lock:
            try:
                if request == 0x05:
                    # The unit answers 0x05 only when its drive is up, and never if there is a fault
                    state = self._send(0x02)
                    if state == STARTING:
                        self.status = STATE[STARTING]
                        self.log("GC   %s: not needed, the unit is still starting" % name)
                        return
                    if state in FAULTS:
                        raise HardwareError(FAULTS[state])
                status = self._send(request, value, index)
                if request == 0x04 and status == NOT_READY:
                    state = self._send(0x02)
                    raise HardwareError(STATE.get(state, "the unit isn't ready (state %d)" % state))
            except HardwareError as e:
                self.status = str(e)
                raise HardwareError("%s: %s" % (name, e))
            self.status = "connected"
        if status and errors is not None:
            raise HardwareError("%s: %s" % (name, errors.get(status, "unknown status %d" % status)))
        self.log("GC   %s: done" % name)

    def launch(self, bank, slot):
        # The byte that follows FF at the start of the controller data on the serial line. LodgeNet's library sends this
        # before every start and ignores the reply.
        self._command("SetSecondHeaderByte", 0x12, 0xFE, 0, None)
        self._command("StartGame bank %d on GameCube %d" % (bank, slot), 0x04, controller_number(slot) << 8 | bank, slot,
                      LAUNCH)

    def stop(self, slot):
        self._command("StopGame on GameCube %d" % slot, 0x05, 0, slot, STOP)

    def pause(self, slot):
        self._command("HaltGame on GameCube %d" % slot, 0x06, 0, slot, STOP)

    def resume(self, slot):
        self._command("ResumeGame on GameCube %d" % slot, 0x07, 0, slot, STOP)
