#!/usr/bin/env python3
"""easymouse server: runs on the Linux machine that has the keyboard and mouse.

Reads /dev/input directly (so it works on Wayland) and, while another computer
is selected, grabs the devices and forwards everything to it.

    Ctrl+Alt+1    this computer
    Ctrl+Alt+2    first client   (default: mac)
    Ctrl+Alt+3    second client  (default: pc)
    Ctrl+Alt+Esc  panic: release the devices immediately

You can also push the mouse past the right edge of this screen for the Mac and
past the left edge for the PC (change with --right / --left).
"""
import argparse
import asyncio
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path

import evdev
from evdev import ecodes as e

import edge
import protocol

TOKEN_FILE = Path.home() / ".config/easymouse/token"
CTRL = {e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL}
ALT = {e.KEY_LEFTALT, e.KEY_RIGHTALT}
DIGITS = [e.KEY_1, e.KEY_2, e.KEY_3, e.KEY_4, e.KEY_5, e.KEY_6, e.KEY_7, e.KEY_8, e.KEY_9]
PING_EVERY = 1.0
EDGE_PUSH = 100
OPPOSITE = {"left": "right", "right": "left"}
DEAD_AFTER = 4.0


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


class Touchpad:
    """Just enough touchpad handling: move, two-finger scroll, tap to click."""

    def __init__(self, res_x, res_y):
        self.res_x, self.res_y = res_x or 30, res_y or 30
        self.fingers = 1
        self.x = self.y = self.last_x = self.last_y = None
        self.rest_x = self.rest_y = 0.0
        self.started = 0.0
        self.travel = 0.0
        self.tap_fingers = 1
        self.clicked = False
        self.pressed = e.BTN_LEFT

    def feed(self, ev, now):
        """Return a list of (kind, a, b) actions for one input event."""
        if ev.type == e.EV_ABS:
            if ev.code == e.ABS_X:
                self.x = ev.value
            elif ev.code == e.ABS_Y:
                self.y = ev.value
        elif ev.type == e.EV_KEY:
            counts = {e.BTN_TOOL_FINGER: 1, e.BTN_TOOL_DOUBLETAP: 2, e.BTN_TOOL_TRIPLETAP: 3}
            if ev.code in counts and ev.value:
                self.fingers = counts[ev.code]
                self.tap_fingers = max(self.tap_fingers, self.fingers)
                self.last_x = self.last_y = None
            elif ev.code == e.BTN_TOUCH:
                if ev.value:
                    self.started, self.travel, self.clicked = now, 0.0, False
                    self.tap_fingers = self.fingers
                    self.last_x = self.last_y = None
                else:
                    self.last_x = self.last_y = None
                    self.fingers = 1
                    if now - self.started < 0.18 and self.travel < 1.5 and not self.clicked:
                        button = e.BTN_RIGHT if self.tap_fingers == 2 else e.BTN_LEFT
                        return [("button", button, 1), ("button", button, 0)]
            elif ev.code == e.BTN_LEFT:
                # physical click of the pad; two fingers down means right click
                self.clicked = True
                button = e.BTN_RIGHT if self.fingers == 2 and ev.value else e.BTN_LEFT
                if ev.value:
                    self.pressed = button
                return [("button", self.pressed, ev.value)]
        elif ev.type == e.EV_SYN and ev.code == e.SYN_REPORT:
            return self._motion()
        return []

    def _motion(self):
        if self.x is None or self.y is None:
            return []
        if self.last_x is None:
            self.last_x, self.last_y = self.x, self.y
            return []
        mm_x = (self.x - self.last_x) / self.res_x
        mm_y = (self.y - self.last_y) / self.res_y
        self.last_x, self.last_y = self.x, self.y
        self.travel += abs(mm_x) + abs(mm_y)
        scrolling = self.fingers == 2
        scale = 15 if scrolling else 14
        self.rest_x += mm_x * scale
        self.rest_y += mm_y * scale
        dx, dy = int(self.rest_x), int(self.rest_y)
        self.rest_x -= dx
        self.rest_y -= dy
        if not (dx or dy):
            return []
        # scroll is in 1/120 notches, positive = up / right
        return [("wheel", -dx, dy)] if scrolling else [("move", dx, dy)]


class Server:
    def __init__(self, token, names, layout=None):
        self.token = token
        self.layout = layout or {}  # side of this screen -> client name
        self.at_edge = None         # (side, fraction down) while the pointer is there
        self.push = 0
        self.names = names          # hotkey order
        self.clients = {}           # name -> Client
        self.active = None          # None means this computer
        self.pending = False        # a switch waiting for all keys to be up
        self.pending_target = None
        self.held = set()           # (device path, code) currently down
        self.swallow = set()        # hotkey keys whose release must not be forwarded
        self.devices = {}           # path -> InputDevice
        self.pads = {}              # path -> Touchpad
        self.grabbed = set()
        self.acc = [0, 0, 0, 0]     # dx, dy, wheel x, wheel y until SYN_REPORT
        self.hires = set()          # devices that send high-resolution wheel events

    # ---- switching -------------------------------------------------------
    def request(self, target):
        """Switch once nothing is held, so no machine is left with a stuck key."""
        if target is not None and target not in self.clients:
            log(f"{target} is not connected")
            return
        self.pending, self.pending_target = True, target
        self._apply_pending()

    def _apply_pending(self):
        if self.pending and not self.held:
            self.pending = False
            self.switch(self.pending_target)

    def switch(self, target):
        if target == self.active or (target is not None and target not in self.clients):
            return
        self._send({"t": "release"})
        self._send({"t": "active", "on": False})
        self.active = target
        self.swallow.clear()
        self.push = 0
        self.acc = [0, 0, 0, 0]
        if target is None:
            self.ungrab()
        else:
            self.grab()
            self._send({"t": "active", "on": True})
        log("now controlling:", target or "this computer")

    def grab(self):
        for path, dev in self.devices.items():
            if path not in self.grabbed:
                try:
                    dev.grab()
                    self.grabbed.add(path)
                except OSError as err:
                    log(f"could not grab {dev.name}: {err}")

    def ungrab(self):
        for path in list(self.grabbed):
            try:
                self.devices[path].ungrab()
            except (OSError, KeyError):
                pass
            self.grabbed.discard(path)

    def panic(self):
        self.pending = False
        self.switch(None)
        self.ungrab()

    def _send(self, msg):
        client = self.clients.get(self.active)
        if client:
            client.send(msg)

    # ---- screen edges ----------------------------------------------------
    def edge_changed(self, side, fraction):
        if side is None or not self.at_edge or self.at_edge[0] != side:
            self.push = 0
        self.at_edge = (side, fraction) if side else None

    def local_motion(self, dx):
        """Mouse movement while this computer is selected."""
        if not self.at_edge or self.held:    # never switch in the middle of a drag
            self.push = 0
            return
        side, fraction = self.at_edge
        outward = -dx if side == "left" else dx
        self.push = self.push + outward if outward > 0 else 0
        target = self.layout.get(side)
        if self.push >= EDGE_PUSH and target in self.clients:
            self.push = 0
            self.request(target)
            if self.active == target:
                self._send({"t": "enter", "edge": OPPOSITE[side], "y": fraction})

    def return_edge(self, name):
        """The side of the client's screen that leads back here."""
        return next((OPPOSITE[s] for s, n in self.layout.items() if n == name), None)

    # ---- input -----------------------------------------------------------
    def handle(self, path, ev):
        if path in self.pads:
            if ev.type == e.EV_KEY and ev.code == e.BTN_LEFT:
                self._track(path, ev.code, ev.value)
            for kind, a, b in self.pads[path].feed(ev, ev.timestamp()):
                if self.active is None:
                    if kind == "move":
                        self.local_motion(a)
                    continue
                if kind == "move":
                    self._send({"t": "m", "x": a, "y": b})
                elif kind == "wheel":
                    self._send({"t": "w", "x": a, "y": b})
                else:
                    self._send({"t": "b", "c": a, "v": b})
            self._apply_pending()
            return

        if ev.type == e.EV_KEY:
            self._key(path, ev.code, ev.value)
        elif ev.type == e.EV_REL:
            if ev.code == e.REL_X:
                self.acc[0] += ev.value
            elif ev.code == e.REL_Y:
                self.acc[1] += ev.value
            elif ev.code in (e.REL_WHEEL_HI_RES, e.REL_HWHEEL_HI_RES):
                self.hires.add(path)
                self.acc[2 if ev.code == e.REL_HWHEEL_HI_RES else 3] += ev.value
            elif ev.code in (e.REL_WHEEL, e.REL_HWHEEL) and path not in self.hires:
                self.acc[2 if ev.code == e.REL_HWHEEL else 3] += ev.value * 120
        elif ev.type == e.EV_SYN and ev.code == e.SYN_REPORT:
            dx, dy, wx, wy = self.acc
            self.acc = [0, 0, 0, 0]
            if self.active is None:
                if dx:
                    self.local_motion(dx)
            else:
                if dx or dy:
                    self._send({"t": "m", "x": dx, "y": dy})
                if wx or wy:
                    self._send({"t": "w", "x": wx, "y": wy})

    def _track(self, path, code, value):
        if value:
            self.held.add((path, code))
        else:
            self.held.discard((path, code))

    def _key(self, path, code, value):
        self._track(path, code, value)
        down = {c for _, c in self.held}
        if value == 1 and down & CTRL and down & ALT:
            if code == e.KEY_ESC:
                self.swallow.add(code)
                self.panic()
                return
            if code in DIGITS[: len(self.names) + 1]:
                index = DIGITS.index(code)
                self.swallow.add(code)
                self.request(None if index == 0 else self.names[index - 1])
                return
        if code in self.swallow:
            if value == 0:
                self.swallow.discard(code)
        elif self.active is not None:
            is_button = e.BTN_MOUSE <= code <= e.BTN_TASK
            if is_button:
                self._send({"t": "b", "c": code, "v": value})
            elif code < e.BTN_MISC:
                self._send({"t": "k", "c": code, "v": value})
        self._apply_pending()

    # ---- devices ---------------------------------------------------------
    async def watch_devices(self, only_name=None):
        """Pick up keyboards and mice, including ones plugged in later."""
        while True:
            for path in evdev.list_devices():
                if path in self.devices:
                    continue
                try:
                    dev = evdev.InputDevice(path)
                except OSError:
                    continue
                kind = classify(dev)
                if not kind or (only_name and dev.name != only_name):
                    dev.close()
                    continue
                self.devices[path] = dev
                if kind == "touchpad":
                    self.pads[path] = Touchpad(
                        dev.absinfo(e.ABS_X).resolution, dev.absinfo(e.ABS_Y).resolution)
                log(f"using {kind}: {dev.name}")
                if self.active is not None:
                    self.grab()
                asyncio.ensure_future(self._read(path, dev))
            await asyncio.sleep(2)

    async def _read(self, path, dev):
        try:
            async for ev in dev.async_read_loop():
                self.handle(path, ev)
        except OSError:
            log(f"lost device: {dev.name}")
        except Exception:
            self.panic()
            raise
        finally:
            self.grabbed.discard(path)
            self.devices.pop(path, None)
            self.pads.pop(path, None)
            self.held = {(p, c) for p, c in self.held if p != path}
            self._apply_pending()

    # ---- network ---------------------------------------------------------
    async def serve_client(self, reader, writer):
        peer = writer.get_extra_info("peername")
        client = None
        try:
            nonce = secrets.token_hex(16)
            writer.write(protocol.encode({"t": "challenge", "nonce": nonce}))
            hello = protocol.decode(await asyncio.wait_for(reader.readline(), 5))
            name, theirs = str(hello.get("name", "")), str(hello.get("nonce", ""))
            expected = protocol.sign(self.token, "client", nonce, name)
            if not secrets.compare_digest(expected, str(hello.get("mac", ""))):
                log(f"rejected {peer[0]}: wrong token")
                return
            if name not in self.names:
                log(f"rejected {peer[0]}: unknown name {name!r} (expected one of {self.names})")
                return
            client = Client(writer)
            old = self.clients.get(name)
            if old:
                old.writer.close()
            self.clients[name] = client
            client.send({"t": "welcome", "mac": protocol.sign(self.token, "server", theirs),
                         "edge": self.return_edge(name)})
            log(f"{name} connected from {peer[0]}  (Ctrl+Alt+{self.names.index(name) + 2})")
            while True:
                line = await asyncio.wait_for(reader.readline(), DEAD_AFTER)
                if not line:
                    break
                if protocol.decode(line).get("t") == "edge" and self.active == name:
                    self.request(None)
        except (asyncio.TimeoutError, OSError, ValueError):
            pass
        finally:
            for name, current in list(self.clients.items()):
                if current is client:
                    if self.active == name:
                        self.panic()
                    del self.clients[name]
                    log(f"{name} disconnected")
            writer.close()

    async def ping(self):
        while True:
            for client in list(self.clients.values()):
                client.send({"t": "ping"})
            await asyncio.sleep(PING_EVERY)


class Client:
    def __init__(self, writer):
        self.writer = writer

    def send(self, msg):
        if self.writer.is_closing():
            return
        # a client that stopped reading must not queue keystrokes forever
        if self.writer.transport.get_write_buffer_size() > 256 * 1024:
            self.writer.close()
            return
        self.writer.write(protocol.encode(msg))


def classify(dev):
    caps = dev.capabilities()
    keys = set(caps.get(e.EV_KEY, []))
    if dev.name.startswith("easymouse"):
        return None
    if e.BTN_TOOL_FINGER in keys and e.EV_ABS in caps:
        return "touchpad"
    if e.REL_X in caps.get(e.EV_REL, []) and e.BTN_LEFT in keys:
        return "mouse"
    if e.KEY_A in keys and e.KEY_SPACE in keys:
        return "keyboard"
    return None


def load_token():
    if not TOKEN_FILE.exists():
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18) + "\n")
    return TOKEN_FILE.read_text().strip()


def tailscale_ip():
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5)
        return out.stdout.split()[0]
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return None


def watch_edges(server):
    try:
        strips = edge.EdgeStrips(sorted(server.layout), server.edge_changed)
    except OSError as err:
        log(f"screen edge switching is off: {err}")
        return None
    loop = asyncio.get_running_loop()

    def readable():
        try:
            strips.read()
        except OSError as err:
            log(f"screen edge switching stopped: {err}")
            loop.remove_reader(strips.fileno())
            server.edge_changed(None, 0.0)

    loop.add_reader(strips.fileno(), readable)
    log("edges:", ", ".join(f"{side} -> {name}" for side, name in sorted(server.layout.items())))
    return strips


async def run(args):
    names = args.clients.split(",")
    layout = {side: name for side, name in (("left", args.left), ("right", args.right))
              if name in names}
    server = Server(load_token(), names, layout)
    bind = args.bind or tailscale_ip()
    if not bind:
        sys.exit("Tailscale is not running. Pass --bind <this computer's IP address>.")
    listener = await asyncio.start_server(
        server.serve_client, bind, args.port, limit=protocol.MAX_LINE)
    log(f"listening on {bind}:{args.port}")
    log(f"on the Mac or PC, type this address: {bind}")
    log(f"and this token: run  cat {TOKEN_FILE}  (keep it private)")

    strips = watch_edges(server) if layout else None
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, stop.set)
    tasks = [asyncio.ensure_future(server.watch_devices(args.only_device)),
             asyncio.ensure_future(server.ping())]
    try:
        await stop.wait()
    finally:
        server.panic()
        listener.close()
        if strips:
            strips.sock.close()
        for task in tasks:
            task.cancel()


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--clients", default="mac,pc", help="names in hotkey order (default: mac,pc)")
    p.add_argument("--left", default="pc",
                   help="client past the left screen edge, or none (default: pc)")
    p.add_argument("--right", default="mac",
                   help="client past the right screen edge, or none (default: mac)")
    p.add_argument("--bind", help="address to listen on (default: the Tailscale address)")
    p.add_argument("--port", type=int, default=protocol.PORT)
    p.add_argument("--only-device", help="use only the input device with this name (for testing)")
    asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    main()
