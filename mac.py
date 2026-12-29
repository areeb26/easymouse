"""Inject input on macOS with Quartz events. Key codes in are Linux evdev codes."""
import ctypes
import time
from ctypes import c_bool, c_int32, c_int64, c_uint16, c_uint32, c_uint64, c_void_p

from client import Backend

# evdev code -> macOS virtual key code
KEYS = {
    1: 53, 2: 18, 3: 19, 4: 20, 5: 21, 6: 23, 7: 22, 8: 26, 9: 28, 10: 25, 11: 29,
    12: 27, 13: 24, 14: 51, 15: 48,
    16: 12, 17: 13, 18: 14, 19: 15, 20: 17, 21: 16, 22: 32, 23: 34, 24: 31, 25: 35,
    26: 33, 27: 30, 28: 36, 29: 59,
    30: 0, 31: 1, 32: 2, 33: 3, 34: 5, 35: 4, 36: 38, 37: 40, 38: 37,
    39: 41, 40: 39, 41: 50, 42: 56, 43: 42,
    44: 6, 45: 7, 46: 8, 47: 9, 48: 11, 49: 45, 50: 46, 51: 43, 52: 47, 53: 44, 54: 60,
    55: 67, 56: 58, 57: 49, 58: 57,
    59: 122, 60: 120, 61: 99, 62: 118, 63: 96, 64: 97, 65: 98, 66: 100, 67: 101, 68: 109,
    69: 71,
    71: 89, 72: 91, 73: 92, 74: 78, 75: 86, 76: 87, 77: 88, 78: 69, 79: 83, 80: 84,
    81: 85, 82: 82, 83: 65, 86: 10, 87: 103, 88: 111,
    96: 76, 97: 62, 98: 75, 99: 105, 100: 61, 102: 115, 103: 126, 104: 116, 105: 123,
    106: 124, 107: 119, 108: 125, 109: 121, 110: 114, 111: 117,
    113: 74, 114: 73, 115: 72,
    125: 55, 126: 54, 127: 110,
}
SWAP = {29: 125, 125: 29, 97: 126, 126: 97}
# modifier key -> event flag
FLAGS = {42: 0x20000, 54: 0x20000, 29: 0x40000, 97: 0x40000, 56: 0x80000, 100: 0x80000,
         125: 0x100000, 126: 0x100000}
ARROWS = {103, 105, 106, 108}
# button -> (down, up, dragged, CGMouseButton)
BUTTONS = {0x110: (1, 2, 6, 0), 0x111: (3, 4, 7, 1), 0x112: (25, 26, 27, 2),
           0x113: (25, 26, 27, 3), 0x114: (25, 26, 27, 4)}
CLICK_STATE, BUTTON_NUMBER, DELTA_X, DELTA_Y, AUTOREPEAT = 1, 3, 4, 5, 8


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGPoint)]


def _load():
    base = "/System/Library/Frameworks/"
    cg = ctypes.CDLL(base + "ApplicationServices.framework/ApplicationServices")
    cf = ctypes.CDLL(base + "CoreFoundation.framework/CoreFoundation")
    signatures = {
        "CGEventCreate": (c_void_p, [c_void_p]),
        "CGEventGetLocation": (CGPoint, [c_void_p]),
        "CGEventCreateKeyboardEvent": (c_void_p, [c_void_p, c_uint16, c_bool]),
        "CGEventCreateMouseEvent": (c_void_p, [c_void_p, c_uint32, CGPoint, c_uint32]),
        "CGEventCreateScrollWheelEvent2":
            (c_void_p, [c_void_p, c_uint32, c_uint32, c_int32, c_int32, c_int32]),
        "CGEventSetFlags": (None, [c_void_p, c_uint64]),
        "CGEventSetIntegerValueField": (None, [c_void_p, c_uint32, c_int64]),
        "CGEventPost": (None, [c_uint32, c_void_p]),
        "CGGetActiveDisplayList":
            (c_int32, [c_uint32, ctypes.POINTER(c_uint32), ctypes.POINTER(c_uint32)]),
        "CGDisplayBounds": (CGRect, [c_uint32]),
        "AXIsProcessTrusted": (c_bool, []),
    }
    for name, (restype, argtypes) in signatures.items():
        fn = getattr(cg, name)
        fn.restype, fn.argtypes = restype, argtypes
    cf.CFRelease.argtypes = [c_void_p]
    return cg, cf


class Mac(Backend):
    def __init__(self, swap_ctrl_cmd=False, invert_scroll=False):
        super().__init__()
        self.cg, self.cf = _load()
        self.swap = swap_ctrl_cmd
        self.sign = -1 if invert_scroll else 1
        self.pos = None
        self.last_move = 0.0
        self.clicks = 0
        self.last_click = (0.0, None, 0.0, 0.0)
        self.scroll_rest = [0.0, 0.0]
        if not self.cg.AXIsProcessTrusted():
            print("macOS is blocking input. Open System Settings > Privacy & Security >\n"
                  "Accessibility, allow your terminal app, then run this again.", flush=True)

    def _post(self, event, flags=True):
        if flags:
            value = 0
            for code in self.keys:
                value |= FLAGS.get(self._mapped(code), 0)
            self.cg.CGEventSetFlags(event, value)
        self.cg.CGEventPost(0, event)
        self.cf.CFRelease(event)

    def _mapped(self, code):
        return SWAP.get(code, code) if self.swap else code

    def inject_key(self, code, value):
        mapped = self._mapped(code)
        if mapped not in KEYS:
            return
        event = self.cg.CGEventCreateKeyboardEvent(None, KEYS[mapped], bool(value))
        if value == 2:
            self.cg.CGEventSetIntegerValueField(event, AUTOREPEAT, 1)
        flags = 0
        for held in self.keys:
            flags |= FLAGS.get(self._mapped(held), 0)
        if mapped in ARROWS:
            flags |= 0xA00000  # fn + keypad, needed for Ctrl+arrow (Spaces)
        self.cg.CGEventSetFlags(event, flags)
        self._post(event, flags=False)

    def _cursor(self):
        # re-read the real position after a pause, in case the Mac's own trackpad moved it
        now = time.monotonic()
        if self.pos is None or now - self.last_move > 0.15:
            event = self.cg.CGEventCreate(None)
            point = self.cg.CGEventGetLocation(event)
            self.cf.CFRelease(event)
            self.pos = [point.x, point.y]
        self.last_move = now
        return self.pos

    def _displays(self):
        ids = (c_uint32 * 16)()
        count = c_uint32()
        self.cg.CGGetActiveDisplayList(16, ids, ctypes.byref(count))
        return [self.cg.CGDisplayBounds(ids[i]) for i in range(count.value)]

    def _clamp(self, x, y):
        best = None
        for r in self._displays():
            cx = min(max(x, r.origin.x), r.origin.x + r.size.x - 1)
            cy = min(max(y, r.origin.y), r.origin.y + r.size.y - 1)
            distance = (cx - x) ** 2 + (cy - y) ** 2
            if best is None or distance < best[0]:
                best = (distance, cx, cy)
        return [best[1], best[2]] if best else [x, y]

    def move(self, dx, dy):
        x, y = self._cursor()
        self.pos = self._clamp(x + dx, y + dy)
        kind, button = 5, 0  # mouse moved
        for code in self.buttons:
            if code in BUTTONS:
                kind, button = BUTTONS[code][2], BUTTONS[code][3]
                break
        event = self.cg.CGEventCreateMouseEvent(None, kind, CGPoint(*self.pos), button)
        self.cg.CGEventSetIntegerValueField(event, DELTA_X, int(dx))
        self.cg.CGEventSetIntegerValueField(event, DELTA_Y, int(dy))
        self._post(event)

    def enter(self, edge, fraction):
        rects = self._displays()
        if not rects:
            return
        if edge == "left":
            r = min(rects, key=lambda r: r.origin.x)
            x = r.origin.x + 3
        else:
            r = max(rects, key=lambda r: r.origin.x + r.size.x)
            x = r.origin.x + r.size.x - 4
        self.pos = [x, r.origin.y + fraction * (r.size.y - 1)]
        self.last_move = time.monotonic()
        event = self.cg.CGEventCreateMouseEvent(None, 5, CGPoint(*self.pos), 0)
        self._post(event)

    def inject_button(self, code, value):
        if code not in BUTTONS:
            return
        down, up, _, number = BUTTONS[code]
        x, y = self._cursor()
        if value:
            when, button, last_x, last_y = self.last_click
            again = (button == code and time.monotonic() - when < 0.4
                     and abs(x - last_x) < 5 and abs(y - last_y) < 5)
            self.clicks = self.clicks + 1 if again else 1
            self.last_click = (time.monotonic(), code, x, y)
        event = self.cg.CGEventCreateMouseEvent(None, down if value else up, CGPoint(x, y), number)
        self.cg.CGEventSetIntegerValueField(event, CLICK_STATE, self.clicks or 1)
        self.cg.CGEventSetIntegerValueField(event, BUTTON_NUMBER, number)
        self._post(event)

    def wheel(self, x, y):
        pixels = []
        for i, value in enumerate((y, -x)):  # macOS: positive horizontal scrolls left
            self.scroll_rest[i] += value * self.sign * 50 / 120
            whole = int(self.scroll_rest[i])
            self.scroll_rest[i] -= whole
            pixels.append(whole)
        if any(pixels):
            self._post(self.cg.CGEventCreateScrollWheelEvent2(None, 0, 2, pixels[0], pixels[1], 0))

    def position(self):
        rects = self._displays()
        if not rects or self.pos is None:
            return None
        return (self.pos[0], min(r.origin.x for r in rects),
                max(r.origin.x + r.size.x for r in rects))
