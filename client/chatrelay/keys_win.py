"""Windows key listener (pynput low-level hook). Puts events on a queue.

pynput works out each key's character from Shift/Ctrl/Alt only, so Caps Lock is applied here
(a-z letters only), and numpad digits get their character from the key code when pynput gives none.
"""

import ctypes
import ctypes.wintypes as wt
import os
import time

FRONT_CACHE_SECONDS = 0.3
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
VK_OEM_2 = 0xBF  # the / ? key on US and UK keyboards
VK_CAPITAL = 0x14  # Caps Lock
VK_NUMPAD0, VK_NUMPAD9 = 0x60, 0x69
ASCII_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

# Handles are pointer-sized; without these, 64-bit Windows would cut them in half.
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.GetWindowTextW.restype = ctypes.c_int
_kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
_user32.GetKeyState.argtypes = [ctypes.c_int]
_user32.GetKeyState.restype = ctypes.c_short


def _caps_lock_on():
    return bool(_user32.GetKeyState(VK_CAPITAL) & 1)


# Numpad keys pynput can't turn into text (VK_MULTIPLY, ADD, SUBTRACT, DECIMAL, DIVIDE).
NUMPAD_SYMBOLS = {0x6A: "*", 0x6B: "+", 0x6D: "-", 0x6E: ".", 0x6F: "/"}


def key_text(char, vk, caps_lock):
    """What a key press types, or None. char is pynput's (already reflects Shift), vk its key code."""
    if char is None:
        if vk is not None and VK_NUMPAD0 <= vk <= VK_NUMPAD9:
            return str(vk - VK_NUMPAD0)
        return NUMPAD_SYMBOLS.get(vk)
    if caps_lock and len(char) == 1 and char.isalpha() and len(char.swapcase()) == 1:
        return char.swapcase()  # Caps Lock + Shift gives lower case; works for ä, é, ø too
    return char


def _front_window_is_roblox():
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False
    pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    exe = ""
    if handle:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(len(buf))
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                exe = os.path.basename(buf.value).lower()
        finally:
            _kernel32.CloseHandle(handle)
    if exe == "robloxplayerbeta.exe":
        return True
    if exe in ("windows10universal.exe", "applicationframehost.exe"):  # Microsoft Store version
        title = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, title, 256)
        return title.value.strip().lower() == "roblox"
    return False


def run(queue):
    from pynput import keyboard, mouse

    front = {"at": 0.0, "roblox": False}
    held = set()
    Key = keyboard.Key
    CTRL = {Key.ctrl, Key.ctrl_l, Key.ctrl_r}
    ALT = {Key.alt, Key.alt_l, Key.alt_r, Key.alt_gr}
    SHIFT = {Key.shift, Key.shift_l, Key.shift_r}
    # They move the cursor or delete forwards, so we lose track of the text.
    CURSOR = {Key.left, Key.right, Key.up, Key.down, Key.home, Key.end, Key.page_up, Key.page_down, Key.delete, Key.insert}

    def roblox_in_front():
        now = time.monotonic()
        if now - front["at"] > FRONT_CACHE_SECONDS:
            front["at"] = now
            front["roblox"] = _front_window_is_roblox()
        return front["roblox"]

    def on_press(key):
        if key in CTRL or key in ALT or key in SHIFT:
            held.add(key)
            return
        if not roblox_in_front():
            queue.put(("cancel",))
            return
        ctrl = bool(held & CTRL)
        altgr = Key.alt_gr in held or (ctrl and bool(held & ALT))  # AltGr arrives as Ctrl+Alt
        if key == Key.enter:
            queue.put(("enter",))
        elif key == Key.esc:
            queue.put(("esc",))
        elif key == Key.backspace:
            queue.put(("word_backspace",) if ctrl else ("backspace",))
        elif key in CURSOR:
            queue.put(("cancel",))
        elif key == Key.space:
            queue.put(("char", " "))
        elif getattr(key, "vk", None) == VK_OEM_2 and not (held & SHIFT) and not ctrl and not (held & ALT):
            # The / key that opens Roblox chat; send what it types on this layout for when chat is open.
            char = getattr(key, "char", None)
            queue.put(("slash", char if char and char.isprintable() else "/"))
        elif hasattr(key, "vk") or hasattr(key, "char"):  # a KeyCode, not a special Key
            if ctrl and not altgr:
                queue.put(("cancel",))  # Ctrl+V etc.
                return
            text = key_text(getattr(key, "char", None), getattr(key, "vk", None), _caps_lock_on())
            if text and text.isprintable():
                queue.put(("char", text))

    def on_release(key):
        held.discard(key)

    def on_click(x, y, button, pressed, *_):
        if pressed:
            # The position (physical pixels) lets the overlay tell a click on Roblox's chat bar under
            # its panel from a click anywhere else.
            queue.put(("cancel", "click", x, y))

    keyboard.Listener(on_press=on_press, on_release=on_release).start()
    mouse.Listener(on_click=on_click).start()
    queue.put(("ready",))
