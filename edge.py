"""Notice when the pointer is at the left or right edge of the Linux desktop.

Wayland never tells a program where the pointer is, but it does say when the
pointer enters one of the program's own surfaces. So we put an invisible 1px
strip on each edge (wlr layer shell, supported by COSMIC, Sway, Hyprland, KDE).
This speaks the Wayland protocol directly, so nothing needs installing.
"""
import array
import os
import socket
import struct


def pack_string(text):
    data = text.encode() + b"\0"
    return struct.pack("<I", len(data)) + data + b"\0" * (-len(data) % 4)


def read_string(data, offset):
    length = struct.unpack_from("<I", data, offset)[0]
    text = data[offset + 4:offset + 4 + length - 1].decode(errors="replace")
    return text, offset + 4 + (length + 3) // 4 * 4


# leave the corners alone: menus and close buttons live there
CORNER = 48


class Strip:
    def __init__(self, side, output):
        self.side, self.output = side, output
        self.surface = self.layer = self.buffer = None
        self.height = 0


class EdgeStrips:
    """Calls on_change(side, fraction) on enter and on_change(None, 0) on leave."""

    WANTED = {"wl_compositor": 4, "wl_shm": 1, "wl_seat": 1, "zwlr_layer_shell_v1": 1}

    def __init__(self, sides, on_change):
        self.sides, self.on_change = sides, on_change
        runtime = os.environ.get("XDG_RUNTIME_DIR", "")
        display = os.environ.get("WAYLAND_DISPLAY")
        if not display:
            raise OSError("no Wayland session (start this from a terminal on the desktop)")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(os.path.join(runtime, display))
        self.data = b""
        self.next_id = 2
        self.handlers = {1: self._display}
        self.globals = {}       # interface -> object id
        self.outputs = {}       # registry name -> {"id", "x", "width"}
        self.strips = []
        self.pointer = None
        self.current = None     # strip the pointer is in
        self.dirty = False

        self.registry = self._new(self._registry)
        self._send(1, 1, struct.pack("<I", self.registry))
        self._roundtrip()
        missing = set(self.WANTED) - set(self.globals)
        if missing:
            raise OSError("this desktop lacks " + ", ".join(sorted(missing)))
        self._roundtrip()       # output sizes and seat capabilities
        self._build()
        self._roundtrip()

    # ---- wire ------------------------------------------------------------
    def fileno(self):
        return self.sock.fileno()

    def _new(self, handler=None):
        object_id, self.next_id = self.next_id, self.next_id + 1
        if handler:
            self.handlers[object_id] = handler
        return object_id

    def _send(self, object_id, opcode, body=b"", fd=None):
        message = struct.pack("<II", object_id, (8 + len(body)) << 16 | opcode) + body
        if fd is None:
            self.sock.sendall(message)
        else:
            rights = (socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))
            self.sock.sendmsg([message], [rights])

    def read(self):
        """Handle whatever the compositor has sent. Call when the socket is readable."""
        chunk = self.sock.recv(65536)
        if not chunk:
            raise OSError("the compositor closed the connection")
        self.data += chunk
        while len(self.data) >= 8:
            object_id, word = struct.unpack_from("<II", self.data)
            size = word >> 16
            if size < 8 or len(self.data) < size:
                break
            body, self.data = self.data[8:size], self.data[size:]
            handler = self.handlers.get(object_id)
            if handler:
                handler(word & 0xFFFF, body)
        if self.dirty:
            self.dirty = False
            self._build()

    def _roundtrip(self):
        done = []
        callback = self._new(lambda opcode, body: done.append(True))
        self._send(1, 0, struct.pack("<I", callback))
        while not done:
            self.read()

    # ---- events ----------------------------------------------------------
    def _display(self, opcode, body):
        if opcode == 0:
            object_id, code = struct.unpack_from("<II", body)
            raise OSError(f"Wayland error {code} on {object_id}: {read_string(body, 8)[0]}")

    def _registry(self, opcode, body):
        name = struct.unpack_from("<I", body)[0]
        if opcode == 1:  # global removed
            if self.outputs.pop(name, None):
                self.dirty = True
            return
        interface, offset = read_string(body, 4)
        offered = struct.unpack_from("<I", body, offset)[0]
        if interface == "wl_output":
            output = {"x": 0, "width": 0}
            output["id"] = self._new(lambda op, data, o=output: self._output(o, op, data))
            self.outputs[name] = output
            self._bind(name, interface, min(offered, 2), output["id"])
        elif interface in self.WANTED and interface not in self.globals:
            handler = self._seat if interface == "wl_seat" else None
            self.globals[interface] = self._new(handler)
            self._bind(name, interface, min(offered, self.WANTED[interface]),
                       self.globals[interface])

    def _bind(self, name, interface, version, object_id):
        self._send(self.registry, 0, struct.pack("<I", name) + pack_string(interface)
                   + struct.pack("<II", version, object_id))

    def _output(self, output, opcode, body):
        if opcode == 0:
            output["x"] = struct.unpack_from("<i", body)[0]
        elif opcode == 1 and struct.unpack_from("<I", body)[0] & 1:  # current mode
            output["width"] = struct.unpack_from("<i", body, 4)[0]
        elif opcode == 2 and self.strips:
            self.dirty = True   # monitor layout changed

    def _seat(self, opcode, body):
        if opcode == 0 and struct.unpack_from("<I", body)[0] & 1 and self.pointer is None:
            self.pointer = self._new(self._pointer)
            self._send(self.globals["wl_seat"], 0, struct.pack("<I", self.pointer))

    def _pointer(self, opcode, body):
        if opcode == 0:     # enter
            _, surface, _, y = struct.unpack_from("<IIii", body)
            self.current = next((s for s in self.strips if s.surface == surface), None)
            self._report(y)
        elif opcode == 1:   # leave
            self.current = None
            self.on_change(None, 0.0)
        elif opcode == 2 and self.current:  # motion
            self._report(struct.unpack_from("<Iii", body)[2])

    def _report(self, fixed_y):
        if self.current and self.current.height:
            y = fixed_y / 256 + CORNER
            fraction = min(max(y / (self.current.height + 2 * CORNER), 0.0), 1.0)
            self.on_change(self.current.side, fraction)

    # ---- surfaces --------------------------------------------------------
    def _build(self):
        for strip in self.strips:
            self._send(strip.layer, 7)      # layer_surface.destroy
            self._send(strip.surface, 0)    # surface.destroy
            if strip.buffer:
                self._send(strip.buffer, 0)
        self.strips = []
        if self.current:
            self.current = None
            self.on_change(None, 0.0)
        outputs = list(self.outputs.values())
        if not outputs:
            return
        for side in self.sides:
            # only the outermost monitor gets a strip, not the joins between monitors
            if side == "left":
                output = min(outputs, key=lambda o: o["x"])
            else:
                output = max(outputs, key=lambda o: o["x"] + o["width"])
            self._make_strip(side, output)

    def _make_strip(self, side, output):
        strip = Strip(side, output)
        strip.surface = self._new()
        self._send(self.globals["wl_compositor"], 0, struct.pack("<I", strip.surface))
        strip.layer = self._new(lambda op, data, s=strip: self._layer(s, op, data))
        self._send(self.globals["zwlr_layer_shell_v1"], 0,
                   struct.pack("<IIII", strip.layer, strip.surface, output["id"], 3)  # overlay
                   + pack_string("easymouse-edge"))
        self._send(strip.layer, 0, struct.pack("<II", 1, 0))    # 1px wide, full height
        anchor = 1 | 2 | (4 if side == "left" else 8)
        self._send(strip.layer, 1, struct.pack("<I", anchor))
        self._send(strip.layer, 2, struct.pack("<i", -1))       # ignore panels
        self._send(strip.layer, 3, struct.pack("<iiii", CORNER, 0, CORNER, 0))   # margin
        self._send(strip.surface, 6)                            # commit
        self.strips.append(strip)

    def _layer(self, strip, opcode, body):
        if opcode != 0 or strip not in self.strips:
            return
        serial, _, height = struct.unpack_from("<III", body)
        self._send(strip.layer, 6, struct.pack("<I", serial))   # ack_configure
        if height and height != strip.height or not strip.buffer:
            strip.height = height or 1
            if strip.buffer:
                self._send(strip.buffer, 0)
            strip.buffer = self._transparent_buffer(strip.height)
            self._send(strip.surface, 1, struct.pack("<Iii", strip.buffer, 0, 0))
            self._send(strip.surface, 2, struct.pack("<iiii", 0, 0, 1, strip.height))
        self._send(strip.surface, 6)

    def _transparent_buffer(self, height):
        size = 4 * height
        fd = os.memfd_create("easymouse")
        try:
            os.ftruncate(fd, size)      # all zeroes = fully transparent ARGB
            pool, buffer = self._new(), self._new()
            self._send(self.globals["wl_shm"], 0, struct.pack("<Ii", pool, size), fd=fd)
            self._send(pool, 0, struct.pack("<IiiiiI", buffer, 0, 1, height, 4, 0))
            self._send(pool, 1)         # pool.destroy; the buffer stays valid
        finally:
            os.close(fd)
        return buffer


if __name__ == "__main__":
    # run this file on its own to check edge detection: push the mouse to a side
    last = []

    def show(side, fraction):
        if [side] != last:
            last[:] = [side]
            print(f"pointer at {side} edge ({fraction:.0%} down)" if side else "pointer left edge",
                  flush=True)

    strips = EdgeStrips(["left", "right"], show)
    print(f"watching {len(strips.strips)} edges, heights {[s.height for s in strips.strips]}",
          flush=True)
    while True:
        strips.read()
