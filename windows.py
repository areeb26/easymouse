"""Inject input on Windows with SendInput. Key codes in are Linux evdev codes."""
import ctypes
from ctypes import wintypes

from client import Backend

# Linux codes 1..88 are the same numbers as PC scancodes (set 1).
# These are the keys that differ: code -> (scancode, extended)
SPECIAL = {
    69: (0x45, True),  96: (0x1C, True),  97: (0x1D, True),  98: (0x35, True),
    99: (0x37, True),  100: (0x38, True), 102: (0x47, True), 103: (0x48, True),
    104: (0x49, True), 105: (0x4B, True), 106: (0x4D, True), 107: (0x4F, True),
    108: (0x50, True), 109: (0x51, True), 110: (0x52, True), 111: (0x53, True),
    113: (0x20, True), 114: (0x2E, True), 115: (0x30, True),
    125: (0x5B, True), 126: (0x5C, True), 127: (0x5D, True),
}

# button code -> (down flag, up flag, mouseData)
BUTTONS = {
    0x110: (0x0002, 0x0004, 0), 0x111: (0x0008, 0x0010, 0), 0x112: (0x0020, 0x0040, 0),
    0x113: (0x0080, 0x0100, 1), 0x114: (0x0080, 0x0100, 2),
}


def scancode(code):
    """(scancode, extended) for an evdev key code, or None if unsupported."""
    if code in SPECIAL:
        return SPECIAL[code]
    if 1 <= code <= 83 or 86 <= code <= 88:
        return code, False
    return None


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]


class Windows(Backend):
    def __init__(self, invert_scroll=False):
        super().__init__()
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.SetProcessDPIAware()
        self.sign = -1 if invert_scroll else 1
        self.rest_x = self.rest_y = 0.0

    def _send(self, item):
        self.user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))

    def _mouse(self, flags, dx=0, dy=0, data=0):
        item = INPUT(type=0)
        item.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
        self._send(item)

    def inject_key(self, code, value):
        up = 0 if value else 0x0002
        item = INPUT(type=1)
        if code == 119:  # Pause has no single scancode
            item.ki = KEYBDINPUT(0x13, 0, up, 0, 0)
        else:
            found = scancode(code)
            if not found:
                return
            scan, extended = found
            item.ki = KEYBDINPUT(0, scan, 0x0008 | up | (0x0001 if extended else 0), 0, 0)
        self._send(item)

    def inject_button(self, code, value):
        if code in BUTTONS:
            down, up, data = BUTTONS[code]
            self._mouse(down if value else up, data=data)

    def move(self, dx, dy):
        self.rest_x += dx
        self.rest_y += dy
        x, y = int(self.rest_x), int(self.rest_y)
        self.rest_x -= x
        self.rest_y -= y
        if x or y:
            self._mouse(0x0001, x, y)

    def wheel(self, x, y):
        if y:
            self._mouse(0x0800, data=y * self.sign)
        if x:
            self._mouse(0x1000, data=x * self.sign)

    def enter(self, edge, fraction):
        metric = self.user32.GetSystemMetrics
        left, top, width, height = metric(76), metric(77), metric(78), metric(79)
        x = left + 3 if edge == "left" else left + width - 4
        self.user32.SetCursorPos(x, top + int(fraction * (height - 1)))

    def position(self):
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            return None
        left = self.user32.GetSystemMetrics(76)   # virtual screen (all monitors)
        width = self.user32.GetSystemMetrics(78)
        return point.x, left, left + width
