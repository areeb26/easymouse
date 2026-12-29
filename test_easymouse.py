"""Tests that never touch your real keyboard or mouse.

    python3 -m unittest -v                      logic only
    EASYMOUSE_UINPUT=1 python3 -m unittest -v     also a full run with a virtual keyboard
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest

from evdev import InputEvent, ecodes as e

import client
import server


class Fake:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


class NoDeviceServer(server.Server):
    def __init__(self):
        super().__init__("token", ["mac", "pc"], {"right": "mac", "left": "pc"})
        self.clients = {"mac": Fake(), "pc": Fake()}
        self.is_grabbed = False

    def grab(self):
        self.is_grabbed = True

    def ungrab(self):
        self.is_grabbed = False

    def press(self, code, value):
        self.handle("kb", InputEvent(0, 0, e.EV_KEY, code, value))

    def chord(self, digit):
        for code in (e.KEY_LEFTCTRL, e.KEY_LEFTALT, digit):
            self.press(code, 1)
        for code in (digit, e.KEY_LEFTALT, e.KEY_LEFTCTRL):
            self.press(code, 0)

    def keys(self, name):
        return [(m["c"], m["v"]) for m in self.clients[name].sent if m["t"] == "k"]


class ServerTests(unittest.TestCase):
    def test_switch_waits_for_release(self):
        s = NoDeviceServer()
        for code in (e.KEY_LEFTCTRL, e.KEY_LEFTALT, e.KEY_2):
            s.press(code, 1)
        self.assertIsNone(s.active)
        self.assertFalse(s.is_grabbed)
        for code in (e.KEY_2, e.KEY_LEFTALT, e.KEY_LEFTCTRL):
            s.press(code, 0)
        self.assertEqual(s.active, "mac")
        self.assertTrue(s.is_grabbed)
        self.assertEqual(s.keys("mac"), [])

    def test_forwarding_and_return(self):
        s = NoDeviceServer()
        s.press(e.KEY_A, 1)
        s.press(e.KEY_A, 0)
        s.chord(e.KEY_3)
        s.press(e.KEY_B, 1)
        s.press(e.KEY_B, 0)
        self.assertEqual(s.keys("pc"), [(e.KEY_B, 1), (e.KEY_B, 0)])
        s.chord(e.KEY_1)
        self.assertIsNone(s.active)
        self.assertFalse(s.is_grabbed)
        self.assertIn({"t": "release"}, s.clients["pc"].sent)

    def test_panic_is_immediate(self):
        s = NoDeviceServer()
        s.chord(e.KEY_2)
        for code in (e.KEY_LEFTCTRL, e.KEY_LEFTALT, e.KEY_ESC):
            s.press(code, 1)
        self.assertIsNone(s.active)
        self.assertFalse(s.is_grabbed)

    def test_cannot_switch_to_missing_client(self):
        s = NoDeviceServer()
        del s.clients["mac"]
        s.chord(e.KEY_2)
        self.assertIsNone(s.active)
        self.assertFalse(s.is_grabbed)

    def test_mouse_motion_and_wheel(self):
        s = NoDeviceServer()
        s.chord(e.KEY_2)
        s.clients["mac"].sent.clear()
        for type_, code, value in [(e.EV_REL, e.REL_X, 5), (e.EV_REL, e.REL_Y, -3),
                                   (e.EV_REL, e.REL_WHEEL_HI_RES, 120),
                                   (e.EV_REL, e.REL_WHEEL, 1), (e.EV_SYN, e.SYN_REPORT, 0)]:
            s.handle("mouse", InputEvent(0, 0, type_, code, value))
        self.assertEqual(s.clients["mac"].sent,
                         [{"t": "m", "x": 5, "y": -3}, {"t": "w", "x": 0, "y": 120}])

    def test_push_past_edge(self):
        s = NoDeviceServer()
        s.local_motion(500)             # pointer not at an edge yet
        self.assertIsNone(s.active)
        s.edge_changed("right", 0.25)
        s.local_motion(60)
        s.local_motion(-5)              # pulling back starts over
        s.local_motion(60)
        self.assertIsNone(s.active)
        s.local_motion(60)
        self.assertEqual(s.active, "mac")
        self.assertIn({"t": "enter", "edge": "left", "y": 0.25}, s.clients["mac"].sent)
        self.assertEqual(s.return_edge("mac"), "left")
        self.assertEqual(s.return_edge("pc"), "right")

    def test_no_edge_switch_while_dragging(self):
        s = NoDeviceServer()
        s.edge_changed("left", 0.5)
        s.press(e.BTN_LEFT, 1)
        s.local_motion(-500)
        s.press(e.BTN_LEFT, 0)
        self.assertIsNone(s.active)

    def test_touchpad_tap(self):
        pad = server.Touchpad(30, 30)
        key = lambda code, v: InputEvent(0, 0, e.EV_KEY, code, v)
        pad.feed(key(e.BTN_TOUCH, 1), 1.0)
        pad.feed(key(e.BTN_TOOL_FINGER, 1), 1.0)
        self.assertEqual(pad.feed(key(e.BTN_TOUCH, 0), 1.05),
                         [("button", e.BTN_LEFT, 1), ("button", e.BTN_LEFT, 0)])


class EdgeTests(unittest.TestCase):
    def test_needs_a_push(self):
        edge = client.EdgeDetector("left")
        self.assertFalse(edge.moved(-60, (500, 0, 1920)))
        self.assertFalse(edge.moved(-60, (0, 0, 1920)))
        self.assertTrue(edge.moved(-60, (0, 0, 1920)))


class KeymapTests(unittest.TestCase):
    def test_every_laptop_key_is_mapped(self):
        import mac
        import windows
        names = "A B C D E F G H I J K L M N O P Q R S T U V W X Y Z 0 1 2 3 4 5 6 7 8 9 " \
                "ENTER ESC BACKSPACE TAB SPACE MINUS EQUAL LEFTBRACE RIGHTBRACE BACKSLASH " \
                "SEMICOLON APOSTROPHE GRAVE COMMA DOT SLASH CAPSLOCK F1 F12 HOME END PAGEUP " \
                "PAGEDOWN DELETE UP DOWN LEFT RIGHT LEFTCTRL LEFTSHIFT LEFTALT LEFTMETA " \
                "RIGHTCTRL RIGHTSHIFT RIGHTALT"
        for name in names.split():
            code = getattr(e, "KEY_" + name)
            self.assertIn(code, mac.KEYS, name)
            self.assertIsNotNone(windows.scancode(code), name)


@unittest.skipUnless(os.environ.get("EASYMOUSE_UINPUT"), "set EASYMOUSE_UINPUT=1 to run")
class EndToEnd(unittest.TestCase):
    """Real server, real grab, real sockets; only a virtual keyboard is used."""

    def test_keystrokes_reach_client(self):
        from evdev import UInput
        name, port = "easymouse-test-keyboard", "24861"
        virtual_name = "virtual test " + name
        keyboard = UInput(name=virtual_name)
        self.addCleanup(keyboard.close)
        here = os.path.dirname(os.path.abspath(__file__))
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home, PYTHONUNBUFFERED="1")
            logs = [open(os.path.join(home, n), "w+") for n in ("server.log", "client.log")]
            srv = subprocess.Popen(
                [sys.executable, "server.py", "--bind", "127.0.0.1", "--port", port,
                 "--only-device", virtual_name], cwd=here, env=env,
                stdout=logs[0], stderr=subprocess.STDOUT)
            cli = None

            def wait_for(log, text):
                for _ in range(100):
                    log.seek(0)
                    content = log.read()
                    if text in content:
                        return content
                    time.sleep(0.05)
                self.fail(f"never saw {text!r} in:\n{content}")

            def tap(code, value):
                keyboard.write(e.EV_KEY, code, value)
                keyboard.syn()
                time.sleep(0.02)

            def chord(digit):
                for code in (e.KEY_LEFTCTRL, e.KEY_LEFTALT, digit):
                    tap(code, 1)
                for code in (digit, e.KEY_LEFTALT, e.KEY_LEFTCTRL):
                    tap(code, 0)

            try:
                wait_for(logs[0], "using keyboard")
                with open(os.path.join(home, ".config/easymouse/token")) as f:
                    env["EASYMOUSE_TOKEN"] = f.read().strip()
                cli = subprocess.Popen(
                    [sys.executable, "client.py", "127.0.0.1", "--port", port, "--name", "mac",
                     "--dry-run"], cwd=here, env=env, stdout=logs[1], stderr=subprocess.STDOUT)
                wait_for(logs[1], "connected as mac")
                chord(e.KEY_2)
                wait_for(logs[0], "now controlling: mac")
                tap(e.KEY_H, 1)
                tap(e.KEY_H, 0)
                wait_for(logs[1], f"key {e.KEY_H} 0")
                chord(e.KEY_1)
                wait_for(logs[0], "now controlling: this computer")
            finally:
                for proc in (cli, srv):
                    if proc:
                        proc.terminate()
                        proc.wait(5)
                for log in logs:
                    log.close()


if __name__ == "__main__":
    unittest.main()
