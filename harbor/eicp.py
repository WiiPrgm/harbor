"""The key server (eICP / KSR-300) on the network: it brings the guests' key presses, sends a controller to a GameCube and
changes the TV's channel. A "terminal" is the TV's LodgeNet part: it has the controller port and answers over the coax.

The messages, their order and all numbers are the ones LodgeNet's own server used, read from its programs. KEYSERVER.md has
them with their sources. Nothing here has run on a real key server yet.

One thread keeps the connection. When it is lost it is made again, and the key server is put back into the state the screens
last asked for. Until then the screens go on as a menu, and only starting a game fails.
"""
import select
import socket
import struct
import threading
import time
from collections import deque
from enum import IntEnum

from .hardware import HardwareError, polling_slot

TIMEOUT = 5                                 # seconds, for connecting and for each reply
RETRY_SECONDS = 5
ALIVE_SECONDS = 10                          # how often to check that the key server is still there
POLL_SECONDS = 30                           # how long polling may take to start
TABLE = 120                                 # terminals in the key server's polling table

MENU_SLOT = 1                               # polling slot of all menus, one subslot per screen
GAME_SUBSLOT = 0                            # the subslot also tells the speed: 1 to 4 is slow, 0 is game speed
SUBSLOTS = 0x44                             # subslots per polling slot: 4 fast, 4 slow
NOWHERE = 0xFF
INTERACTIVE = 3                             # TV mode in which the terminal sends its keys to the server
GAME_TUNE = 0x2B
MENU_PRESSED = 0x12
DISCOVERED, LOST = 8, 6                     # what an update can be about
NOT_CONNECTED = "the key server is not connected"


class Rid(IntEnum):
    RC_ICP_STATUS = 0
    RC_CONFIG_ICP = 4
    RC_POLL_INIT = 6
    RC_START_POLL = 8
    RC_STOP_POLL = 9
    RC_ROUTE_KYS = 10
    RC_START_SLOT_POLL = 17
    RC_REGISTER_GT2 = 20
    RC_ENABLE_MUX_KYS = 21
    RC_TV_TUNE = 23
    RC_DISCOVER_MODE = 24
    RC_BC_TIME_DATE = 60
    RR_KEYS = 64
    RR_IP_GT_UPDATES = 80
    RR_TV_STATUS = 85
    RW_TV_CONTROL = 131


ERRORS = {1: "can't add to the polling table", 2: "the polling table is full", 3: "poll indexes out of sequence",
          4: "polling is not initialized", 5: "polling is not active", 6: "not supported", 7: "can't read from the terminal",
          8: "can't write to the terminal", 9: "there is no such terminal", 10: "invalid multicast",
          11: "multicast already active", 12: "wrong message length", 13: "the key stream is already open",
          14: "internal error", 15: "the key router refused the command", 16: "can't read from the key router",
          17: "can't write to the key router", 18: "can't read from the key router's device",
          19: "can't write to the key router's device", 20: "wrong terminal software"}
STATES = {0: "its state is undefined", 1: "it waits for the polling table", 2: "it is still starting to poll",
          4: "polling is suspended", 6: "its key emulator is being updated"}
WAITING_FOR_TABLE, POLLING, MULTIPLEXED = 1, 3, 5

# Key codes depend on the device they come from. Bit 7 means that the key is being held.
_ARROWS = {0x32: "up", 0x33: "down", 0x31: "left", 0x30: "right"}
_SELECT = {0x10: "a", 0x11: "a", 0x12: "menu"}                                          # Select, Order, Menu
_REMOTE = {**_ARROWS, **_SELECT, 0x35: "b"}                                             # * or Back
_KEYPAD = {**_SELECT, 0x0C: "up", 0x0D: "down", 0x0F: "b"}                              # Channel up and down, *
SOURCES = {
    1: ("keypad", _KEYPAD), 2: ("LRC2xxx remote", _KEYPAD), 3: ("maid remote", {}),
    4: ("technician remote", {**_SELECT, 0x32: "up", 0x33: "down", 0x13: "left", 0x14: "right", 0x35: "b"}),
    5: ("Super Nintendo controller", {0x0C: "up", 0x0D: "down", 0x31: "left", 0x30: "right", 0x10: "a", 0x12: "menu"}),
    6: ("IR keyboard", {}), 7: ("LRC3xxx remote", _REMOTE),
    8: ("game controller", {**_REMOTE, 0x0C: "up", 0x0D: "down", 0x43: "a", 0x42: "b"}),   # 0x32, 0x33 are the stick
    10: ("LRC310x remote", _REMOTE), 11: ("pendant", _REMOTE), 12: ("LRC3200 remote", _REMOTE),
    13: ("LRC4000 remote", _REMOTE), 14: ("LRC4000 keyboard", {})}
INVALID_SOURCE = 0xFF
MODES = {1: "TV", INTERACTIVE: "interactive"}


class Refused(HardwareError):
    """The key server answered with an error. The connection is fine."""


def checksum(data):
    a = b = 0
    for byte in data:
        a = a + byte & 0xFF
        b = b + a & 0xFF
    return b << 8 | a


def frame(request, seq, args):
    head = struct.pack("<HHH", len(args), seq, request)
    return head + struct.pack("<H", checksum(head + b"\0\0" + args)) + args


class Trace:
    """The last messages, for the report of the test page. The regular looks at the key server's state are left out as long as it
    stays the same, and so are the empty places in the polling table."""

    def __init__(self):
        self.lines, self.state = deque(maxlen=5000), None

    def add(self, name, arrow, request, data):
        if request == Rid.RC_ICP_STATUS:
            if arrow == ">" or data == self.state:
                return
            self.state = data
        if request == Rid.RC_REGISTER_GT2 and (arrow == "<" and not any(data) or arrow == ">" and not any(data[2:])):
            return
        now = time.time()
        self.lines.append("%s.%03d %-8s %s %-16s %s" % (time.strftime("%H:%M:%S", time.localtime(now)), now % 1 * 1000, name, arrow,
                                                        getattr(request, "name", request), data.hex(" ")))


class Link:
    """One connection. The commands and the two streams of events each have their own, as on LodgeNet's server."""

    def __init__(self, host, port, name, trace):
        self.name, self.trace = name, trace
        self.sock = socket.create_connection((host, port), TIMEOUT)     # the time limit stays for reading and writing
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.seq = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.sock.close()

    def _read(self, count):
        data = b""
        while len(data) < count:
            more = self.sock.recv(count - len(data))
            if not more:
                raise ConnectionError("the key server closed the connection")
            data += more
        return data

    def send(self, request, args=b""):
        self.seq = self.seq % 0xFFFF + 1
        self.trace.add(self.name, ">", request, args)
        self.sock.sendall(frame(request, self.seq, args))

    def receive(self, request, size=0):
        """The reply to a request, or the next event of a stream: (flags, data)."""
        head = self._read(8)
        length, seq, got, check = struct.unpack("<HHHH", head)
        args = self._read(length)
        self.trace.add(self.name, "<", request if got == request else got, args)
        if checksum(head[:6] + b"\0\0" + args) != check:
            raise ConnectionError("wrong checksum in a reply")
        if (got, seq) != (request, self.seq) or length < 4:
            raise ConnectionError("unexpected reply %d to %s" % (got, request.name))
        error, flags = struct.unpack_from("<HH", args)
        if error:
            raise Refused("%s: %s" % (request.name, ERRORS.get(error, "unknown error %d" % error)))
        if len(args) < 4 + size:
            raise ConnectionError("the reply to %s is too short" % request.name)
        return flags, args[4:]

    def request(self, request, args=b"", size=0):
        self.send(request, args)
        return self.receive(request, size)[1]


class Terminal:
    """A TV with its controller port, and what its screen last asked for."""

    def __init__(self, screen, subslot):
        self.name, self.number, self.address = screen.name, screen.terminal, screen.address
        self.program, self.port, self.subslot = screen.menu_program, screen.key_port, subslot
        self.game_slot = polling_slot(screen.gamecube_slot)
        self.route = None                   # polling slot of the GameCube that has the controller
        self.tuned = None                   # (channel, route)
        self.seen = ""                      # what the TV said about itself last
        self.entry = None                   # the last key that took the terminal out of TV or game mode, with its time
        self.menu_time = 0
        self.lock = threading.RLock()       # held while the TV is tuned, so that two changes can't mix


class KeyServer:
    def __init__(self, log, host, port, screens):
        self.log = log
        self._set_up(host, port, screens)
        self.setup, self.closed = 0, False  # counts the changes that need a new connection
        self.status = "not connected yet"
        self.commands = None                # the Link for commands, None while there is no connection
        self.stream = None                  # the Link for keys
        self.failure = None                 # the command that ended the connection
        self.polled = None                  # highest polling slot the key server was told about
        self.lock = threading.RLock()       # one command at a time
        self.reported = set()
        self.wake = threading.Event()       # ends the wait before the next try
        self.trace, self.found = Trace(), set()             # for the test page, like the next three
        self.events, self.count = deque(maxlen=200), 0
        self.testing = False                # True: keys aren't passed on

    def _set_up(self, host, port, screens):
        self.host, self.port = host, port
        self.terminals = {s.terminal: Terminal(s, i) for i, s in enumerate(screens, 1)}

    def start(self, on_key):
        self.on_key = on_key
        threading.Thread(target=self._run, daemon=True, name="key server").start()

    def configure(self, host, port, screens):
        """Other TVs or another key server. What the test page has collected stays."""
        with self.lock:
            self._set_up(host, port, screens)
            self._start_again("it starts again with new settings")

    def close(self):
        self.closed = True
        self._start_again("it isn't used any more")

    def _start_again(self, why):
        """The polling table can only be filled at the start, so the connection is made again."""
        with self.lock:
            self.failure, self.setup = why, self.setup + 1
            if self.commands:
                self._disconnect()
        self.wake.set()

    def _disconnect(self):
        self.commands = None
        try:
            self.stream.sock.shutdown(socket.SHUT_RDWR)                 # ends _listen(), and with it the session
        except OSError:
            pass

    # ---- what the screens ask for
    def _usable(self, terminal):
        t = self.terminals[terminal]
        if not t.address:
            raise HardwareError("%s has no TV yet: its address is not set" % t.name)
        return t

    def route_keys(self, terminal, slot):
        t = self._usable(terminal)
        with t.lock:
            t.route = polling_slot(slot)
            self._route(t)
        self.log("KSR  terminal %d: controller goes to GameCube %d" % (terminal, slot))

    def clear_route(self, terminal):
        t = self.terminals[terminal]
        with t.lock:
            routed, t.route = t.route, None
            if t.tuned and t.tuned[1]:
                t.tuned = None
            if not routed or not self.commands:         # without a connection it is done when there is one again
                return
            with self.lock:
                self._poll_slots()
                self._send(Rid.RC_ROUTE_KYS, bytes([routed, GAME_SUBSLOT, NOWHERE, NOWHERE]))
        self.log("KSR  terminal %d: controller goes to the menu" % terminal)

    def tune(self, terminal, channel):
        t = self._usable(terminal)
        with t.lock:
            t.tuned = channel, t.route
            if self.commands or t.route:                # the menu can wait for the connection, a game can't
                self._tune(t)

    # ---- what the test page asks for
    def tv_status(self, t):
        self._tv_status(t)

    def set_address(self, t, address):
        """Use another TV for a screen."""
        t.address = address
        self._start_again("it starts again with a new address")

    # ---- commands
    def _send(self, request, args=b"", size=0):
        with self.lock:
            if not self.commands:
                raise HardwareError(NOT_CONNECTED)
            try:
                return self.commands.request(request, args, size)
            except OSError as e:
                self.failure = "%s: %s" % (request.name, e)
                self._disconnect()
                raise HardwareError(self.failure)

    def _route(self, t):
        with self.lock:
            self._send(Rid.RC_ROUTE_KYS, bytes([t.route, GAME_SUBSLOT, t.port, NOWHERE]))
            self._poll_slots()

    def _poll_slots(self):
        """Tell the key server the highest polling slot in use, if that has changed."""
        highest = max([MENU_SLOT] + [t.route for t in self.terminals.values() if t.route])
        if highest != self.polled:
            self._send(Rid.RC_START_SLOT_POLL, bytes([highest, SUBSLOTS]))
            self.polled = highest

    def _tv_status(self, t):
        """(channel, program, command group)"""
        if self.terminals.get(t.number) is not t:
            raise HardwareError("the settings of %s were changed" % t.name)
        data = self._send(Rid.RR_TV_STATUS, struct.pack("<H", t.number), 16)
        program = data[2] | data[3] << 8
        t.seen = "%s mode, channel %d%s" % (MODES.get(data[0], data[0]), data[1], " program %d" % program if program else "")
        return data[1], data[2] | data[3] << 8, data[9]

    def _tune(self, t):
        """Send the tune and look whether the TV did it. Like LodgeNet's server: up to 10 looks, then once more."""
        channel, route = t.tuned
        program = 0 if route else t.program
        problem = "the TV of terminal %d didn't change to channel %d" % (t.number, channel)
        for _ in range(2):
            try:
                group = self._tv_status(t)[2]
                if route:                   # LodgeNet has its own tune for games. It only knows analog channels.
                    self._send(Rid.RW_TV_CONTROL, struct.pack("<HHBBBB", t.number, 1, GAME_TUNE, channel, route,
                                                              GAME_SUBSLOT))
                else:
                    self._send(Rid.RC_ENABLE_MUX_KYS, struct.pack("<HBB", t.number, MENU_SLOT, t.subslot))
                    with self.lock:
                        self._poll_slots()
                    self._send(Rid.RC_TV_TUNE, struct.pack("<HHBBHHBB", t.number, 1, group, INTERACTIVE, channel, program,
                                                           MENU_SLOT, t.subslot))
            except Refused as e:
                problem = str(e)
                time.sleep(0.25)
                continue
            for _ in range(10):
                time.sleep(0.25)
                try:
                    if self._tv_status(t)[:2] == (channel, program):
                        self.log("KSR  terminal %d: TV is on channel %d" % (t.number, channel))
                        return
                except Refused:             # the terminal didn't answer this time
                    pass
        raise HardwareError(problem)

    # ---- the connection
    def _run(self):
        while not self.closed:
            try:
                self._session()
            except (OSError, HardwareError) as e:
                status = "not connected (%s)" % (self.failure or e)
                if status != self.status and not self.closed:           # once, not for every try
                    self.status = status
                    self.log("KSR  %s. Trying again every %d seconds" % (status, RETRY_SECONDS))
            self.wake.wait(RETRY_SECONDS)
            self.wake.clear()

    def _session(self):
        self.failure, setup = None, self.setup
        with Link(self.host, self.port, "commands", self.trace) as commands, Link(self.host, self.port, "keys", self.trace) as keys, \
                Link(self.host, self.port, "updates", self.trace) as updates:
            firmware = self._bring_up(commands, keys, updates)
            with self.lock:
                if self.setup != setup:     # something was changed meanwhile
                    raise HardwareError("it starts again")
                self.commands, self.stream, self.polled = commands, keys, None
            try:
                for t in self.terminals.values():
                    self._restore_route(t)
                self.status = "connected, firmware %s" % firmware
                self.log("KSR  " + self.status)
                for t in self.terminals.values():       # takes seconds if a TV doesn't answer
                    threading.Thread(target=self._restore_channel, args=(t,), daemon=True).start()
                self._listen(keys, updates)
            finally:
                with self.lock:
                    self.commands = None

    def _bring_up(self, commands, keys, updates):
        """The start of LodgeNet's neod: get polling to run and tell the key server which terminal is which."""
        status = commands.request(Rid.RC_ICP_STATUS, size=30)
        state = status[24]
        if state not in (WAITING_FOR_TABLE, 2, POLLING, 4, MULTIPLEXED):
            raise HardwareError(STATES.get(state, "unknown state %d" % state))
        if state == WAITING_FOR_TABLE:      # it was just switched on
            commands.request(Rid.RC_POLL_INIT, struct.pack("<H", TABLE))
        end = time.monotonic() + POLL_SECONDS
        while state not in (POLLING, MULTIPLEXED):
            if time.monotonic() > end:
                raise HardwareError("polling doesn't start: " + STATES.get(state, "unknown state %d" % state))
            commands.request(Rid.RC_START_POLL)
            state = commands.request(Rid.RC_ICP_STATUS, size=30)[24]
            time.sleep(0.2)
        self._try(commands, Rid.RC_CONFIG_ICP, struct.pack("<H", 60))   # heart rate
        self._try(commands, Rid.RC_DISCOVER_MODE, bytes([2, 40]))       # report terminals that aren't in the table

        keys.send(Rid.RR_KEYS, struct.pack("<H", 1))                    # 1 = start. The events are the only reply.
        updates.send(Rid.RR_IP_GT_UPDATES, struct.pack("<H", 1))
        commands.request(Rid.RC_STOP_POLL)
        for t in self.terminals.values():
            if not t.address:
                self._report("[%s] the address of its TV is not set, so the key server can't use it yet" % t.name)
        # The used ones first, then 0 = "nothing there" for the others
        addresses = {t.number: t.address for t in self.terminals.values() if t.address}
        for number in [*addresses, *(n for n in range(1, TABLE + 1) if n not in addresses)]:
            address = addresses.get(number, 0)
            self._try(commands, Rid.RC_REGISTER_GT2, struct.pack("<H", number) + address.to_bytes(3, "big") + b"\0",
                      report=bool(address))
        commands.request(Rid.RC_START_POLL)
        now = time.localtime()
        self._try(commands, Rid.RC_BC_TIME_DATE, struct.pack("<HBBBBBB", now.tm_year, now.tm_mon - 1, now.tm_hour,
                                                             now.tm_min, now.tm_sec, now.tm_mday, (now.tm_wday + 1) % 7 + 1))
        return status[8:16].split(b"\0")[0].decode("ascii", "replace").strip()

    def _try(self, commands, request, args, report=True):
        """LodgeNet's server goes on when one of these is refused."""
        try:
            commands.request(request, args)
        except Refused as e:
            if report:
                self.log("KSR  ERROR %s" % e)

    def _restore_route(self, t):
        with t.lock:
            try:
                if t.route:
                    self._route(t)
                else:
                    self._send(Rid.RC_ROUTE_KYS, bytes([t.game_slot, GAME_SUBSLOT, NOWHERE, NOWHERE]))
            except Refused as e:
                self.log("KSR  [%s] ERROR %s" % (t.name, e))

    def _restore_channel(self, t):
        with t.lock:
            if t.tuned and t.address:
                try:
                    self._tune(t)
                except HardwareError as e:
                    if self.commands and self.terminals.get(t.number) is t:     # otherwise the next connection does it
                        self.log("KSR  [%s] ERROR %s. MENU on its controller tries again" % (t.name, e))

    # ---- events
    def _listen(self, keys, updates):
        checked = time.monotonic()
        while True:
            ready = select.select([keys.sock, updates.sock], [], [], ALIVE_SECONDS)[0]
            if keys.sock in ready:
                self._key(*keys.receive(Rid.RR_KEYS))
            if updates.sock in ready:
                self._update(*updates.receive(Rid.RR_IP_GT_UPDATES))
            if time.monotonic() - checked >= ALIVE_SECONDS:
                self._send(Rid.RC_ICP_STATUS)
                checked = time.monotonic()

    def _report(self, text):
        """Log something only the first time."""
        if text not in self.reported:
            self.reported.add(text)
            self.log("KSR  " + text)

    def _key(self, flags, data):
        if flags & 3 != 1 or len(data) < 16:            # bit 0: there is an event in it
            return
        number, source, code = struct.unpack_from("<HBB", data)
        t = self.terminals.get(number)
        self._keep(data, t)
        if not t:
            return
        # MENU takes the terminal out of a game or a TV channel. That comes as an "entry" with its time, which stays in all
        # later events until the next one.
        entry = data[9], data[11:15]
        if entry[0] and entry != t.entry:
            t.entry = entry
            if entry[0] == MENU_PRESSED:
                self._menu(t)
        if code & 0x80 or self.testing:     # bit 7: held
            return
        name, keys = SOURCES.get(source, ("unknown", {}))
        key = keys.get(code)
        if key == "menu":
            self._menu(t)
        elif key:
            self.on_key(number, key)
        elif source != INVALID_SOURCE:      # once per key, or a game would fill the log
            self._report("terminal %d: key 0x%02X from source %d (%s) has no use in harbor" % (number, code, source, name))

    def _menu(self, t):
        """One press can come both as an entry and as a key. Taken as two, it would open the question and close it again."""
        now = time.monotonic()
        if now - t.menu_time > 1 and not self.testing:
            self.on_key(t.number, "menu")
        t.menu_time = now

    def _keep(self, data, t):
        """Remember an event for the test page."""
        number, source, code = struct.unpack_from("<HBB", data)
        device, keys = SOURCES.get(source, ("unknown", {}))
        menu = data[9] == MENU_PRESSED and t is not None and t.entry != (data[9], data[11:15])
        self.count += 1
        self.events.append({
            "number": self.count, "time": time.strftime("%H:%M:%S"), "terminal": number, "source": source, "device": device,
            "code": code & 0x7F, "held": bool(code & 0x80) and not menu, "key": "menu" if menu else keys.get(code & 0x7F),
            "raw": data.hex(" ")})

    def _update(self, flags, data):
        if flags & 3 != 1 or len(data) < 10:
            return
        number, what = struct.unpack_from("<HB", data)
        if what == DISCOVERED:
            self.found.add(int.from_bytes(data[4:7], "big"))
            self._report("found a TV with the address %d. To use it, give it to a screen on the settings page"
                         % int.from_bytes(data[4:7], "big"))
        elif what == LOST and number in self.terminals:
            self.log("KSR  [%s] its terminal doesn't answer any more" % self.terminals[number].name)
