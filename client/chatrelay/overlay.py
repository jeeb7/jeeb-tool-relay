"""Picks the overlay backend for this computer.

Both backends only create windows owned by this app and read where the Roblox window is. They
never touch the Roblox process (see overlay_core.py for the full safety rules).
"""

import os
import sys


class OverlayUnavailable(Exception):
    pass


def make_backend(root):
    if sys.platform == "darwin":
        try:
            from . import overlay_mac
        except ImportError:
            raise OverlayUnavailable("needs pyobjc AppKit") from None
        return overlay_mac.MacOverlayBackend(root)
    if sys.platform == "win32":
        try:
            from . import overlay_win
        except ImportError as e:
            raise OverlayUnavailable(f"could not load ({e})") from None
        return overlay_win.WinOverlayBackend(root)
    raise OverlayUnavailable("only Windows and macOS")


def app_in_front():
    """Windows: our own process owns the foreground window. The Windows overlay windows are created
    (mapped once by Tk) only then, so that can never take focus from Roblox. Other platforms: True
    (the macOS panel is never mapped through Tk and is shown with orderFrontRegardless)."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        import ctypes.wintypes as wt

        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wt.HWND
        user32.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return False
