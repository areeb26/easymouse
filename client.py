#!/usr/bin/env python3
"""easymouse client: runs on the Mac and on the Windows PC. Standard library only.

    python3 client.py          (macOS)
    python  client.py          (Windows)

The first run asks for the Linux computer's address and token, then remembers them.
"""
import argparse
import getpass
import os
import secrets
import socket
import sys
import time
from pathlib import Path

import protocol

TOKEN_FILE = Path.home() / ".easymouse-token"
SERVER_FILE = Path.home() / ".easymouse-server"
EDGE_PUSH = 120  # how far you have to push against the edge to go back


class Backend:
    """Common bookkeeping. Subclasses do the actual injection."""

    def __init__(self):
        self.keys = set()
        self.buttons = set()

    def key(self, code, value):
        (self.keys.add if value else self.keys.discard)(code)
        self.inject_key(code, value)

    def button(self, code, value):
        (self.buttons.add if value else self.buttons.discard)(code)
        self.inject_button(code, value)

    def release_all(self):
        for code in list(self.buttons):
            self.button(code, 0)
        for code in list(self.keys):
            self.key(code, 0)

    def enter(self, edge, fraction):
        """Put the cursor just inside an edge, at this height (0 = top)."""

    def position(self):
        """(x, left, right) of the cursor on the whole desktop, or None."""
        return None


class DryRun(Backend):
    def enter(self, edge, fraction):
        print("enter", edge, round(fraction, 2), flush=True)

    def inject_key(self, code, value):
        print("key", code, value, flush=True)

    def inject_button(self, code, value):
        print("button", code, value, flush=True)

    def move(self, dx, dy):
        print("move", dx, dy, flush=True)

    def wheel(self, x, y):
        print("wheel", x, y, flush=True)


def make_backend(args):
    if args.dry_run:
        return DryRun()
    if sys.platform == "darwin":
        from mac import Mac
        return Mac(swap_ctrl_cmd=args.swap_ctrl_cmd, invert_scroll=args.invert_scroll)
    if sys.platform == "win32":
        from windows import Windows
        return Windows(invert_scroll=args.invert_scroll)
    sys.exit("The client supports macOS and Windows. Use --dry-run to test elsewhere.")


class EdgeDetector:
    def __init__(self, edge):
        self.edge = edge
        self.push = 0

    def moved(self, dx, position):
        """True once the cursor has been pushed hard enough past the edge."""
        if not self.edge or not position:
            return False
        x, left, right = position
        outward = -dx if self.edge == "left" else dx
        at_edge = x <= left + 1 if self.edge == "left" else x >= right - 2
        self.push = self.push + outward if at_edge and outward > 0 else 0
        if self.push >= EDGE_PUSH:
            self.push = 0
            return True
        return False


def session(sock, args, token, backend):
    reader = sock.makefile("rb")

    def read():
        line = reader.readline(protocol.MAX_LINE)
        if not line:
            raise ConnectionError("server closed the connection")
        return protocol.decode(line)

    nonce = secrets.token_hex(16)
    challenge = read()
    sock.sendall(protocol.encode({
        "t": "hello", "name": args.name, "nonce": nonce,
        "mac": protocol.sign(token, "client", challenge["nonce"], args.name)}))
    welcome = read()
    # refuse to take input from anything that does not know the token
    if not secrets.compare_digest(str(welcome.get("mac", "")),
                                  protocol.sign(token, "server", nonce)):
        raise ConnectionError("server failed authentication")
    print("connected as", args.name, flush=True)

    # the server knows the screen layout; --return-edge overrides it
    edge = EdgeDetector(args.return_edge or welcome.get("edge"))
    while True:
        msg = read()
        kind = msg.get("t")
        if kind == "m":
            dx, dy = msg["x"] * args.speed, msg["y"] * args.speed
            backend.move(dx, dy)
            if not backend.buttons and edge.moved(dx, backend.position()):
                sock.sendall(protocol.encode({"t": "edge"}))
        elif kind == "k":
            backend.key(int(msg["c"]), int(msg["v"]))
        elif kind == "b":
            backend.button(int(msg["c"]), int(msg["v"]))
        elif kind == "w":
            backend.wheel(int(msg["x"]), int(msg["y"]))
        elif kind == "enter":
            edge.push = 0
            backend.enter(edge.edge or msg["edge"], float(msg["y"]))
        elif kind == "release":
            backend.release_all()
        elif kind == "ping":
            sock.sendall(protocol.encode({"t": "pong"}))


def load_token():
    token = os.environ.get("EASYMOUSE_TOKEN")
    if token:
        return token.strip()
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    token = getpass.getpass("Paste the token from the Linux machine: ").strip()
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def load_server(given):
    if given:
        return given
    if SERVER_FILE.exists():
        address = SERVER_FILE.read_text().strip()
        print(f"connecting to {address}  (to change it, delete {SERVER_FILE})", flush=True)
        return address
    address = ""
    while not address:
        address = input("Type the address shown on the Linux computer: ").strip()
    SERVER_FILE.write_text(address + "\n")
    return address


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("server", nargs="?", help="address of the Linux machine")
    p.add_argument("--name", default="mac" if sys.platform == "darwin" else "pc")
    p.add_argument("--port", type=int, default=protocol.PORT)
    p.add_argument("--return-edge", choices=["left", "right"],
                   help="push the cursor past this edge to go back (default: set by the server)")
    p.add_argument("--speed", type=float, default=1.0, help="pointer speed multiplier")
    p.add_argument("--invert-scroll", action="store_true")
    p.add_argument("--swap-ctrl-cmd", action="store_true",
                   help="macOS: make the Ctrl key act as Command (and Super act as Control)")
    p.add_argument("--dry-run", action="store_true", help="print events instead of injecting")
    args = p.parse_args()

    backend = make_backend(args)
    args.server = load_server(args.server)
    token = load_token()
    last_error = None
    while True:
        try:
            with socket.create_connection((args.server, args.port), timeout=5) as sock:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(10)
                last_error = None
                session(sock, args, token, backend)
        except KeyboardInterrupt:
            break
        except (OSError, ValueError, KeyError) as err:
            if str(err) != last_error:
                print("not connected:", err, "- retrying", flush=True)
                last_error = str(err)
        finally:
            backend.release_all()
        try:
            time.sleep(2)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":
    main()
