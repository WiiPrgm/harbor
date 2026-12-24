"""A simulated key server with TVs and their controllers. It only accepts what the real one's library would send.

What a real TV does with MENU during a game is an assumption here, see KEYSERVER.md.
"""
import socket
import struct
import threading

# rid: (length of the arguments, length of the reply), from the tables in LodgeNet's libeicp.so.1
SIZES = {0: (0, 34), 4: (2, 4), 6: (2, 4), 8: (0, 4), 9: (0, 4), 10: (4, 4), 17: (2, 4), 20: (6, 4), 21: (4, 4),
         23: (12, 4), 24: (2, 4), 60: (8, 4), 64: (2, 20), 80: (2, 14), 85: (2, 20), 131: (8, 4)}
KEYS, UPDATES = 64, 80


def cksum(data):
    low = sum(data) & 0xFF
    high = sum(byte * (len(data) - i) for i, byte in enumerate(data)) & 0xFF
    return low | high << 8


class Room:
    """A TV with a controller, by default showing a TV channel."""

    def __init__(self):
        self.mode, self.channel, self.program, self.slot = 1, 3, 0, (0, 0)
        self.entry, self.presses, self.deaf = bytes(5), 0, False


class KeyServerSim:
    def __init__(self, port=0):
        self.listener = socket.create_server(("127.0.0.1", port))
        self.port = self.listener.getsockname()[1]
        self.rooms = {}                     # address: Room
        self.log, self.problems, self.refuse = [], [], {}
        self.console_keys = []              # (port, code) that reached a GameCube
        self.connections, self.lock = [], threading.RLock()
        self.switch_on()
        threading.Thread(target=self._accept, daemon=True).start()

    def switch_on(self):
        self.state, self.table, self.size = 1, {}, 0
        self.routes, self.mux, self.highest, self.streams = {}, {}, 0, {}

    def switch_off(self):
        try:                                # else the waiting accept() still takes one more connection
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.listener.close()
        self.drop()

    def drop(self):
        for c in self.connections:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.connections, self.streams = [], {}

    def take(self):
        log, self.log = self.log, []
        return log

    # ---- network
    def _accept(self):
        while True:
            try:
                c = self.listener.accept()[0]
            except OSError:
                return
            self.connections.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        f = c.makefile("rb")
        try:
            while True:
                head = f.read(8)
                if len(head) < 8:
                    return
                length, seq, rid, check = struct.unpack("<4H", head)
                args = f.read(length)
                if cksum(head[:6] + bytes(2) + args) != check:
                    self.problems.append("checksum of request %d" % rid)
                if SIZES.get(rid, (None,))[0] != length:
                    self.problems.append("request %d with %d bytes" % (rid, length))
                with self.lock:
                    self.log.append((rid, args))
                    if rid in (KEYS, UPDATES):
                        self.streams[rid] = c, seq
                        continue
                    error, data = self.refuse.get(rid), b""
                    if not error:
                        result = getattr(self, "_do_%d" % rid)(args)
                        error, data = result if isinstance(result, tuple) else (result or 0, b"")
                    self._reply(c, rid, seq, error, 0, data)
        except (OSError, ValueError):
            pass

    def _reply(self, c, rid, seq, error, flags, data):
        args = struct.pack("<HH", error, flags) + data.ljust(SIZES[rid][1] - 4, b"\0")
        head = struct.pack("<3H", len(args), seq, rid)
        c.sendall(head + struct.pack("<H", cksum(head + bytes(2) + args)) + args)

    def push(self, rid, data):
        c, seq = self.streams[rid]
        self._reply(c, rid, seq, 0, 1, data)

    # ---- requests
    def _do_0(self, _):
        return 0, b"KSR-300\0" + b"1.10.0\0\0" + bytes(8) + bytes([self.state, 0]) + struct.pack("<HH", self.size, 60)

    def _do_4(self, _): pass
    def _do_24(self, _): pass
    def _do_60(self, args): self.clock = struct.unpack("<HBBBBBB", args)

    def _do_6(self, args):
        if self.state != 1:
            return 6
        self.size, self.state = struct.unpack("<H", args)[0], 4

    def _do_8(self, _):
        if self.state == 1:
            return 4
        self.state = 3

    def _do_9(self, _):
        self.state = 4

    def _do_20(self, args):
        number, address = struct.unpack("<H", args[:2])[0], int.from_bytes(args[2:5], "big")
        if not 1 <= number <= self.size:
            return 9
        self.table.pop(number, None)
        if address:
            self.table[number] = address

    def _do_10(self, args):
        slot, subslot, port, subport = args
        if subport != 0xFF or subslot:      # games use subslot 0, 1 to 4 are the slow ones
            self.problems.append("route %s" % args.hex())
        self.routes.pop(slot, None)
        if port != 0xFF:
            self.routes[slot] = port

    def _do_17(self, args):
        self.highest = args[0]
        if args[1] != 0x44:
            self.problems.append("slot polling %s" % args.hex())

    def _do_21(self, args):
        number, slot, subslot = struct.unpack("<HBB", args)
        self.mux[slot, subslot] = number

    def _room(self, number):
        return self.rooms.get(self.table.get(number)) if self.state == 3 else None

    def _do_85(self, args):
        room = self._room(struct.unpack("<H", args)[0])
        if not room or room.deaf:
            return 7
        return 0, struct.pack("<BBHHBBBB", room.mode, room.channel, room.program, 0, 0, 16, 46, 1)

    def _do_23(self, args):
        number, control, group, mode, channel, program, slot, subslot = struct.unpack("<HHBBHHBB", args)
        room = self._room(number)
        if not room or room.deaf:
            return 8
        if control != 1 or group != 1:
            self.problems.append("tune %s" % args.hex())
        room.mode, room.channel, room.program, room.slot = mode, channel, program, (slot, subslot)

    def _do_131(self, args):
        number, control, code, channel, slot, subslot = struct.unpack("<HHBBBB", args)
        room = self._room(number)
        if not room or room.deaf:
            return 8
        if (control, code) != (1, 0x2B):
            self.problems.append("TV control %s" % args.hex())
        room.mode, room.channel, room.program, room.slot = 3, channel, 0, (slot, subslot)

    # ---- the guest
    def press(self, address, code, source=8, twice=False):
        """Press a key on the controller of a room. `twice`: MENU comes as an entry and once more as a key."""
        with self.lock:
            room = self.rooms[address]
            number = next(n for n, a in self.table.items() if a == address)
            in_menu = room.mode == 3 and self.mux.get(room.slot) == number and room.slot[0] <= self.highest
            if room.mode == 3 and room.slot[1] == 0 and code != 0x12:       # playing
                if room.slot[0] <= self.highest and room.slot[0] in self.routes:
                    self.console_keys.append((self.routes[room.slot[0]], code))
                return
            if not in_menu:
                if code != 0x12:
                    return                  # the TV handles it by itself
                room.presses += 1
                room.entry, room.mode, room.slot = bytes([0x12, 20, 15, 0, room.presses]), 1, (0, 0)
            event = struct.pack("<HBBBBHB", number, source, code, 0, 0, 0, 0)
            event += bytes([room.entry[0], room.channel]) + room.entry[1:] + b"\0"
            self.push(KEYS, event)
            if twice:
                self.push(KEYS, event)

    def discover(self, address):
        self.push(UPDATES, struct.pack("<HBB", 0, 8, 0) + address.to_bytes(3, "big") + bytes(3))
