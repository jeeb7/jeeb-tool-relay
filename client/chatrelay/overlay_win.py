"""Windows overlay backend: our own Tk windows kept above Roblox with plain window-manager calls.

Safety (Windows):
  * Roblox is found with EnumWindows plus a Toolhelp process snapshot (pid -> exe name). We never
    call OpenProcess, ReadProcessMemory, SetWindowsHookEx, SendInput/PostMessage, inject a DLL,
    hook DirectX, use UI Automation, or capture the screen. Only user32/kernel32 window queries.
  * Our windows are WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED |
    WS_EX_TRANSPARENT, always. TRANSPARENT on a layered window means every click falls through to
    Roblox; NOACTIVATE means they never become the foreground window, so keys_win.py's
    GetForegroundWindow check still sees Roblox. Nothing here ever takes mouse or keyboard input
    (edit mode is driven from buttons in the app window), so no WM_MOUSEACTIVATE handling is needed.
  * Our windows are titled "Jeeb Tool Relay overlay" and are sized to the panel and each bubble,
    never the whole game. They are never hidden from screen capture (no SetWindowDisplayAffinity).
  * The backend is only created while our own process owns the foreground window (it refuses
    otherwise), so Tk's one-time first map of each window can never take focus from Roblox.
  * After a window is set up once (while our own app is in front), it is only shown with
    ShowWindow(SW_SHOWNA), moved with SetWindowPos(..., SWP_NOACTIVATE) and faded with Tk's -alpha.
    No lift(), focus, -topmost or deiconify after that.

DPI: the process DPI awareness is NOT changed (that would restyle the main window). If we are DPI
unaware, Windows virtualises coordinates so positions still line up; text may be a little soft at
125-150%. Follow-up: per-monitor-v2 awareness for crisp text.
"""

import base64
import ctypes
import ctypes.wintypes as wt
import os
import time
import tkinter as tk

from .overlay import OverlayUnavailable, app_in_front
from .overlay_core import (
    AVATAR,
    BRAND,
    BRAND_COLOR,
    BRAND_FONT,
    EDIT_LABEL,
    MAX_BUBBLES,
    PANEL_BG_ALPHA,
    PANEL_FONT,
    TAB_FONT,
    TAB_PAD_X,
    WINDOW_TITLE,
    Rect,
    RobloxWindow,
    badge_text,
    readable_on_light,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LONG_PTR = ctypes.c_ssize_t
HWND = wt.HWND

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
OVERLAY_EX = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST

HWND_TOPMOST = HWND(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_NOOWNERZORDER = 0x0200
SW_HIDE = 0
SW_SHOWNA = 8
GW_OWNER = 4
GA_ROOT = 2
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

KEY = "#ff00fe"  # bubble + panel background windows: pixels of exactly this colour are see-through
# The panel's text window: see-through where it is exactly this near-black, so the anti-aliased edges
# of its white text blend towards black and give the text a thin dark outline over the game.
TEXT_KEY = "#020202"
PANEL_FG = "#ffffff"
PANEL_DIM = "#d2d2d2"
BADGE_BG = "#e8453c"
POOL = 2 * MAX_BUBBLES  # room for a full stack plus a full stack of pushed-out bubbles still fading
ALPHA_MAX = 0.99  # Tk drops WS_EX_LAYERED (and rebuilds the window) at alpha 1.0: never go there


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),  # ULONG_PTR
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, HWND, wt.LPARAM)


def _proto(fn, restype, *argtypes):
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


_GetWLP = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
_SetWLP = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
_proto(_GetWLP, LONG_PTR, HWND, ctypes.c_int)
_proto(_SetWLP, LONG_PTR, HWND, ctypes.c_int, LONG_PTR)
_proto(user32.EnumWindows, wt.BOOL, WNDENUMPROC, wt.LPARAM)
_proto(user32.GetWindow, HWND, HWND, wt.UINT)
_proto(user32.IsWindow, wt.BOOL, HWND)
_proto(user32.IsWindowVisible, wt.BOOL, HWND)
_proto(user32.IsIconic, wt.BOOL, HWND)
_proto(user32.GetWindowThreadProcessId, wt.DWORD, HWND, ctypes.POINTER(wt.DWORD))
_proto(user32.GetClassNameW, ctypes.c_int, HWND, wt.LPWSTR, ctypes.c_int)
_proto(user32.GetWindowTextW, ctypes.c_int, HWND, wt.LPWSTR, ctypes.c_int)
_proto(user32.GetClientRect, wt.BOOL, HWND, ctypes.POINTER(RECT))
_proto(user32.GetWindowRect, wt.BOOL, HWND, ctypes.POINTER(RECT))
_proto(user32.ClientToScreen, wt.BOOL, HWND, ctypes.POINTER(wt.POINT))
_proto(user32.FindWindowExW, HWND, HWND, HWND, wt.LPCWSTR, wt.LPCWSTR)
_proto(user32.GetForegroundWindow, HWND)
_proto(user32.GetAncestor, HWND, HWND, wt.UINT)
_proto(user32.SetWindowPos, wt.BOOL, HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
_proto(user32.ShowWindow, wt.BOOL, HWND, ctypes.c_int)
_proto(kernel32.CreateToolhelp32Snapshot, wt.HANDLE, wt.DWORD, wt.DWORD)
_proto(kernel32.Process32FirstW, wt.BOOL, wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
_proto(kernel32.Process32NextW, wt.BOOL, wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
_proto(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)

_GetDpiForWindow = getattr(user32, "GetDpiForWindow", None)  # Windows 10 1607+
if _GetDpiForWindow is not None:
    _proto(_GetDpiForWindow, wt.UINT, HWND)
_GetThreadDpiCtx = getattr(user32, "GetThreadDpiAwarenessContext", None)
_GetAwareness = getattr(user32, "GetAwarenessFromDpiAwarenessContext", None)
if _GetThreadDpiCtx is not None and _GetAwareness is not None:
    _proto(_GetThreadDpiCtx, ctypes.c_void_p)
    _proto(_GetAwareness, ctypes.c_int, ctypes.c_void_p)
_PhysToLogical = getattr(user32, "PhysicalToLogicalPointForPerMonitorDPI", None)  # Windows 8.1+
if _PhysToLogical is not None:
    _proto(_PhysToLogical, wt.BOOL, HWND, ctypes.POINTER(wt.POINT))


def _h(v):
    """HWND as a plain int (ctypes gives None for NULL)."""
    return int(v or 0)


# ---------------------------------------------------------------- finding Roblox (read-only)

_exe_cache = {"at": -1e9, "map": {}}


def pid_exe_names(max_age=2.0):
    """{pid: exe name, lowercased} from a Toolhelp snapshot. No process handle is ever opened."""
    now = time.monotonic()
    if now - _exe_cache["at"] < max_age:
        return _exe_cache["map"]
    out = {}
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap and snap != INVALID_HANDLE_VALUE:
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out[int(entry.th32ProcessID)] = entry.szExeFile.lower()
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
    _exe_cache.update(at=now, map=out)
    return out


def _class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd):
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _client_rect(hwnd):
    r = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    origin = wt.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    if r.right <= 0 or r.bottom <= 0:
        return None
    return Rect(float(origin.x), float(origin.y), float(r.right), float(r.bottom))


def _game_rect(hwnd, kind):
    if kind == "store":
        # Microsoft Store build: the game draws in the frame's CoreWindow child.
        child = user32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
        if child:
            r = RECT()
            if user32.GetWindowRect(child, ctypes.byref(r)) and r.right > r.left and r.bottom > r.top:
                return Rect(float(r.left), float(r.top), float(r.right - r.left), float(r.bottom - r.top))
    return _client_rect(hwnd)


def _foreground_root():
    fg = _h(user32.GetForegroundWindow())
    if not fg:
        return 0
    return _h(user32.GetAncestor(fg, GA_ROOT)) or fg


def _dpi_aware():
    if _GetThreadDpiCtx is None or _GetAwareness is None:
        return False
    try:
        return _GetAwareness(_GetThreadDpiCtx()) > 0
    except Exception:
        return False


# ---------------------------------------------------------------- our own windows


def _wrapper_hwnd(top):
    """The real top-level HWND Tk wraps a Toplevel in."""
    try:
        h = int(top.wm_frame(), 16)
        if h and user32.IsWindow(h):
            return h
    except (ValueError, TypeError, tk.TclError):
        pass
    return _h(user32.GetAncestor(top.winfo_id(), GA_ROOT))


def _apply_styles(hwnd):
    """Our ex-styles (always click-through). Returns True if they had to be (re)applied."""
    cur = int(_GetWLP(hwnd, GWL_EXSTYLE))
    want = (cur | OVERLAY_EX) & ~WS_EX_APPWINDOW
    if want == cur:
        return False
    _SetWLP(hwnd, GWL_EXSTYLE, want)
    user32.SetWindowPos(
        hwnd, HWND_TOPMOST, 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_NOOWNERZORDER,
    )
    return True


def _keep_topmost(hwnd):
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER)


def _move(hwnd, r):
    user32.SetWindowPos(
        hwnd, HWND_TOPMOST, int(round(r.x)), int(round(r.y)), max(1, int(round(r.w))), max(1, int(round(r.h))),
        SWP_NOACTIVATE | SWP_NOOWNERZORDER,
    )


def _show(hwnd, visible):
    user32.ShowWindow(hwnd, SW_SHOWNA if visible else SW_HIDE)


def _make_window(root, alpha, colorkey=None):
    """Everything that could make Tk rebuild or activate the window happens here, once, before it is
    first shown (and while our own app is in front)."""
    top = tk.Toplevel(root)
    top.withdraw()
    top.title(WINDOW_TITLE)  # says what it is to anyone (or anything) listing windows
    top.overrideredirect(True)
    top.attributes("-topmost", True)
    top.attributes("-alpha", min(ALPHA_MAX, max(0.05, alpha)))
    if colorkey:
        top.attributes("-transparentcolor", colorkey)
    top.geometry("1x1+-32000+-32000")
    top.pack_propagate(False)  # we size the window ourselves (SetWindowPos); Tk must never resize it
    top.deiconify()
    top.update_idletasks()
    hwnd = _wrapper_hwnd(top)
    _apply_styles(hwnd)
    _show(hwnd, False)
    return top, hwnd


def _rounded_rect(canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
           x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


class _Slot:
    def __init__(self, top, hwnd, canvas):
        self.top = top
        self.hwnd = hwnd
        self.canvas = canvas
        self.owner = None  # the _BubbleHandle using this window now
        self.used_at = 0.0
        self.alpha = None
        self.rect = None
        self.shown = False
        self.image = None  # keep a reference, or Tk frees the picture


class _BubbleHandle:
    def __init__(self, slot, layout):
        self.slot = slot
        self.layout = layout


class WinOverlayBackend:
    def __init__(self, root):
        self.root = root
        self.scale = 1.0
        self._game = None
        self._shown = False
        self._roblox = 0
        self._panel_state = None
        self._panel_lines = None
        self._bg_alpha = None
        self._bg_shown = False
        self._img_cache = {}  # (png id, px) -> PhotoImage
        if not app_in_front():
            # Tk maps each window once below; only do that while we, not Roblox, are in front.
            raise OverlayUnavailable("bring the Jeeb Tool Relay window to the front, then click Show overlay")

        # Panel: two windows of ours. Underneath, a dark rounded background (and the tab pills) whose
        # alpha fades when the chat goes quiet; on top, the text (tabs' labels, lines, brand tag) at
        # full strength on a see-through colour key, so it stays readable when the background is gone.
        self.bg_top, self.bg_hwnd = _make_window(root, 0.4, colorkey=KEY)
        self.bg_canvas = tk.Canvas(self.bg_top, bg=KEY, highlightthickness=0, bd=0, takefocus=0)
        self.bg_canvas.pack(fill="both", expand=True)
        self.panel_top, self.panel_hwnd = _make_window(root, ALPHA_MAX, colorkey=TEXT_KEY)
        self.panel_frame = tk.Frame(self.panel_top, bg=TEXT_KEY, highlightthickness=0, takefocus=0)
        self.panel_frame.pack(fill="both", expand=True)
        self.tabs_canvas = tk.Canvas(self.panel_frame, bg=TEXT_KEY, highlightthickness=0, bd=0, takefocus=0, height=30)
        self.tabs_canvas.pack(fill="x")
        self.edit_label = tk.Label(self.panel_frame, text=EDIT_LABEL, bg=TEXT_KEY, fg="#ffcc00", anchor="w", takefocus=0)
        self.text = tk.Text(
            self.panel_frame, state="disabled", wrap="word", bg=TEXT_KEY, fg=PANEL_FG, bd=0,
            highlightthickness=0, insertwidth=0, takefocus=0, cursor="", padx=8, pady=4, spacing3=2,
        )
        self.text.pack(fill="both", expand=True)
        self._style_panel_fonts()

        # Bubbles: a fixed pool, created now so showing one later never needs Tk to map a window.
        self.slots = []
        for _ in range(POOL):
            top, hwnd = _make_window(root, 0.5, colorkey=KEY)
            c = tk.Canvas(top, bg=KEY, highlightthickness=0, bd=0, takefocus=0)
            c.pack(fill="both", expand=True)
            self.slots.append(_Slot(top, hwnd, c))
        self.scratch = tk.Canvas(self.panel_top, takefocus=0)  # never packed: measuring only

    # ---------- fonts ----------

    def _px(self, n):
        return -max(1, int(round(n * self.scale)))

    def _style_panel_fonts(self):
        self.edit_label.configure(font=("Segoe UI", self._px(11), "bold"))
        self.text.configure(font=("Segoe UI", self._px(PANEL_FONT)))
        self.text.tag_configure("tag", foreground="#c8c8c8", font=("Segoe UI", self._px(PANEL_FONT - 2)))

    # ---------- finding Roblox ----------

    def find_roblox(self):
        exes = pid_exe_names()
        found = []

        @WNDENUMPROC
        def cb(hwnd, _lparam):
            h = _h(hwnd)
            if not user32.IsWindowVisible(h) or user32.GetWindow(h, GW_OWNER) or user32.IsIconic(h):
                return True
            exe = exes.get(_pid(h), "")
            if exe == "robloxplayerbeta.exe":
                found.append((h, "win32", _class_name(h) == "WINDOWSCLIENT"))
            elif exe == "applicationframehost.exe" and _title(h).strip().lower() == "roblox":
                found.append((h, "store", False))
            return True

        user32.EnumWindows(cb, 0)
        if not found:
            self._roblox = 0
            return None
        fg = _foreground_root()
        best = None
        for h, kind, is_client_class in found:
            rect = _game_rect(h, kind)
            if rect is None:
                continue
            rank = (h == fg, is_client_class, rect.w * rect.h)
            if best is None or rank > best[0]:
                best = (rank, h, rect)
        if best is None:
            self._roblox = 0
            return None
        _, hwnd, game = best
        self._roblox = hwnd
        scale = 1.0
        if _dpi_aware() and _GetDpiForWindow is not None:
            scale = max(1.0, (_GetDpiForWindow(hwnd) or 96) / 96.0)
        if scale != self.scale:
            self.scale = scale
            self._style_panel_fonts()
            self._panel_state = None
        return RobloxWindow(game=game, front=fg == hwnd, scale=scale)

    def click_point(self, x, y):
        """A click from the mouse listener (physical pixels) in the same units as our windows."""
        if _PhysToLogical is None:
            return x, y
        try:
            pt = wt.POINT(int(x), int(y))
            if _PhysToLogical(self.panel_hwnd, ctypes.byref(pt)):
                return pt.x, pt.y
        except Exception:
            pass
        return x, y

    def own_app_front(self):
        fg = _h(user32.GetForegroundWindow())
        return bool(fg) and _pid(fg) == os.getpid()

    # ---------- show / panel ----------

    def _all_hwnds(self):
        # Order matters for keep_on_top: each one goes on top of the ones before it, so the panel's
        # text window stays above its background window.
        return [self.bg_hwnd, self.panel_hwnd] + [s.hwnd for s in self.slots]

    def show(self, visible):
        if visible == self._shown:
            return
        self._shown = visible
        if not visible:
            for h in self._all_hwnds():
                _show(h, False)
            for s in self.slots:
                s.shown = False
            self._bg_shown = False
            self._panel_state = ("hidden",)
        # showing happens per window in set_panel / place_bubble

    def set_game_rect(self, game):
        self._game = game

    def set_panel(self, rect, view, edit_mode, opacity):
        if rect is None or view is None or not self._shown:
            if self._panel_state is not None:
                _show(self.panel_hwnd, False)
                self._show_bg(False)
                self._panel_state = None
            return
        state = (rect, edit_mode, view.tabs, view.header_h, view.brand, view.scale)
        if state != self._panel_state:
            first = self._panel_state is None or self._panel_state == ("hidden",)
            _move(self.bg_hwnd, rect)
            _move(self.panel_hwnd, rect)  # after the background, so the text is on top of it
            self._draw_bg(rect, view, edit_mode)
            self._draw_tabs(rect, view)
            if edit_mode and not self.edit_label.winfo_ismapped():
                self.edit_label.pack(fill="x", padx=8, before=self.text)
            elif not edit_mode:
                self.edit_label.pack_forget()
            if first:
                _show(self.panel_hwnd, True)
            self._panel_state = state
            self._panel_lines = None  # the text area may have changed size: lay the lines out again
        self._set_bg_alpha(PANEL_BG_ALPHA * float(opacity) * max(0.0, min(1.0, view.bg)))
        if view.lines is not self._panel_lines and view.lines != self._panel_lines:
            self._panel_lines = view.lines
            self._fill_text(view.lines)

    def _show_bg(self, visible):
        if visible != self._bg_shown:
            self._bg_shown = visible
            _show(self.bg_hwnd, visible)
            if visible:
                _keep_topmost(self.panel_hwnd)  # keep the text above the background

    def _set_bg_alpha(self, a):
        if a < 0.03:
            self._show_bg(False)
            return
        a = round(min(ALPHA_MAX, max(0.05, a)), 2)
        if a != self._bg_alpha:
            self._bg_alpha = a
            self.bg_top.attributes("-alpha", a)
        self._show_bg(True)

    def _draw_bg(self, rect, view, edit_mode):
        """The background window: a dark rounded panel and the tab pills (all faded together by the
        window's alpha). Never uses KEY's colour, so nothing in it is see-through by accident."""
        c = self.bg_canvas
        s = view.scale
        w, h = int(round(rect.w)), int(round(rect.h))
        c.configure(width=w, height=h)
        c.delete("all")
        _rounded_rect(c, 0, 0, w - 1, h - 1, int(8 * s), fill="#191B1D",
                      outline="#ffcc00" if edit_mode else "", width=2 if edit_mode else 0)
        for t in view.tabs:
            r = t.rect
            _rounded_rect(c, r.x, r.y, r.right, r.bottom, r.h / 2, fill="#9a9a9a" if t.selected else "#4a4a4a", outline="")

    def _draw_tabs(self, rect, view):
        """The text window's header: tab labels, unread counts and the "Jeeb Tool Relay" brand tag."""
        c = self.tabs_canvas
        s = view.scale
        c.configure(width=int(round(rect.w)), height=max(1, int(round(view.header_h))))
        c.delete("all")
        for t in view.tabs:
            r = t.rect
            text_right = (t.badge.x - TAB_PAD_X * s * 0.4) if t.badge else r.right
            text_left = r.x + (TAB_PAD_X * s * 0.5 if t.badge else 0)
            c.create_text(
                (text_left + text_right) / 2, r.y + r.h / 2, text=t.label, fill=PANEL_FG if t.selected else PANEL_DIM,
                font=("Segoe UI", self._px(TAB_FONT), "bold" if t.selected else "normal"),
            )
            if t.badge:
                b = t.badge
                _rounded_rect(c, b.x, b.y, b.right, b.bottom, b.h / 2, fill=BADGE_BG, outline="")
                c.create_text(b.x + b.w / 2, b.y + b.h / 2, text=badge_text(t.unread), fill="#ffffff",
                              font=("Segoe UI", self._px(10), "bold"))
        if view.brand is not None:
            b = view.brand
            c.create_text(b.right, b.y + b.h / 2, anchor="e", text=BRAND, fill=BRAND_COLOR,
                          font=("Segoe UI", self._px(BRAND_FONT), "bold"))

    def _fill_text(self, lines):
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        for i, (tag, name, text, color) in enumerate(lines):
            if i:
                t.insert("end", "\n")
            if tag:
                t.insert("end", f"[{tag}] ", ("tag",))
            tname = "n" + color.lstrip("#")
            t.tag_configure(tname, foreground=color, font=("Segoe UI", self._px(PANEL_FONT), "bold"))
            t.insert("end", f"{name}:", (tname,))
            t.insert("end", " " + text)
        self._bottom_align()
        t.configure(state="disabled")
        t.see("end")

    def _bottom_align(self):
        """Newest line at the bottom, like Roblox: pad above the first line when there are few lines."""
        t = self.text
        t.tag_configure("lead", spacing1=0)
        try:
            t.tag_add("lead", "1.0", "1.end")
            t.update_idletasks()
            used = t.count("1.0", "end", "ypixels")
            used = used[0] if isinstance(used, tuple) else int(used or 0)
            room = t.winfo_height() - 2 * int(t.cget("pady")) - 4
            t.tag_configure("lead", spacing1=max(0, room - used))
        except (tk.TclError, TypeError, ValueError):
            pass

    # ---------- bubbles ----------

    def _draw_bubble(self, c, name, tag, text, max_w, image=None, initials="?", color="#888888"):
        """Draws on canvas c; returns (w, h). Bubble colours never touch KEY."""
        s = self.scale
        pad, av, gap = int(10 * s), int(AVATAR * s), int(8 * s)
        tx = pad + av + gap
        tmax = max(40, int(max_w) - tx - pad)
        name_id = c.create_text(tx, pad, anchor="nw", text=name, fill=readable_on_light(color),
                                font=("Segoe UI", self._px(12), "bold"))
        nb = c.bbox(name_id)
        brand = BRAND + (f" · {tag}" if tag else "")
        brand_id = c.create_text(nb[2] + int(6 * s), nb[3], anchor="sw", text=brand, fill=BRAND_COLOR,
                                 font=("Segoe UI", self._px(10), "bold"))
        bb = c.bbox(brand_id)
        name_h = nb[3] - nb[1]
        text_id = c.create_text(tx, pad + name_h + int(2 * s), anchor="nw", text=text, fill="#1a1a1a",
                                font=("Segoe UI", self._px(14)), width=tmax)
        tb = c.bbox(text_id)
        content_w = max(bb[2], tb[2]) - tx
        w = min(int(max_w), tx + content_w + pad)
        h = max(av, name_h + int(2 * s) + (tb[3] - tb[1])) + 2 * pad
        bg = _rounded_rect(c, 0, 0, w - 1, h - 1, int(12 * s), fill="#ffffff", outline="#d0d0d0")
        c.tag_lower(bg)
        ay = (h - av) // 2
        if image is not None:
            c.create_image(pad + av // 2, ay + av // 2, image=image)
        else:
            c.create_oval(pad, ay, pad + av, ay + av, fill=color, outline="")
            c.create_text(pad + av // 2, ay + av // 2, text=initials, fill="#ffffff",
                          font=("Segoe UI", self._px(15), "bold"))
        return w, h

    def measure_bubble(self, name, tag, text, max_w):
        c = self.scratch
        try:
            return self._draw_bubble(c, name, tag, text, max_w)
        finally:
            c.delete("all")

    def _round_image(self, png):
        px = int(AVATAR * self.scale)
        key = (hash(png), len(png), px)
        img = self._img_cache.get(key)
        if img is not None:
            return img
        try:
            src = tk.PhotoImage(master=self.root, data=base64.b64encode(png).decode("ascii"))
        except tk.TclError:
            return None
        factor = max(1, int(round(src.width() / max(1, px))))
        img = src.subsample(factor) if factor > 1 else src
        w, h = img.width(), img.height()
        cx, cy, r2 = (w - 1) / 2, (h - 1) / 2, (min(w, h) / 2) ** 2
        for y in range(h):
            for x in range(w):
                if (x - cx) ** 2 + (y - cy) ** 2 > r2:
                    img.transparency_set(x, y, True)
        if len(self._img_cache) > 60:
            self._img_cache.clear()
        self._img_cache[key] = img
        return img

    def _free_slot(self):
        free = [s for s in self.slots if s.owner is None]
        if free:
            return free[0]
        return min(self.slots, key=lambda s: s.used_at)  # the controller's cap should prevent this

    def create_bubble(self, name, tag, text, avatar_png, initials, color, max_w):
        slot = self._free_slot()
        image = self._round_image(avatar_png) if avatar_png else None
        slot.canvas.delete("all")
        slot.image = image
        w, h = self._draw_bubble(slot.canvas, name, tag, text, max_w, image, initials, color)
        slot.canvas.configure(width=w, height=h)
        handle = _BubbleHandle(slot, (name, tag, text, max_w, initials, color))
        slot.owner = handle
        slot.used_at = time.monotonic()
        slot.rect = None
        if slot.shown:
            _show(slot.hwnd, False)
            slot.shown = False
        return handle

    def _slot_of(self, handle):
        slot = handle.slot
        return slot if slot.owner is handle else None  # its window went to a newer bubble

    def set_bubble_avatar(self, handle, png):
        slot = self._slot_of(handle)
        if slot is None:
            return
        image = self._round_image(png)
        if image is None:
            return
        name, tag, text, max_w, initials, color = handle.layout
        slot.canvas.delete("all")
        slot.image = image
        self._draw_bubble(slot.canvas, name, tag, text, max_w, image, initials, color)

    def place_bubble(self, handle, rect, alpha):
        slot = self._slot_of(handle)
        if slot is None:
            return
        if rect is None or alpha <= 0.01 or not self._shown:
            if slot.shown:
                _show(slot.hwnd, False)
                slot.shown = False
            return
        a = round(min(ALPHA_MAX, max(0.05, alpha)), 2)
        if a != slot.alpha:
            slot.alpha = a
            slot.top.attributes("-alpha", a)
        if rect != slot.rect:
            slot.rect = rect
            _move(slot.hwnd, rect)
        if not slot.shown:
            _show(slot.hwnd, True)
            slot.shown = True

    def remove_bubble(self, handle):
        slot = self._slot_of(handle)
        if slot is None:
            return
        slot.owner = None
        slot.image = None
        slot.canvas.delete("all")
        if slot.shown:
            _show(slot.hwnd, False)
            slot.shown = False

    def keep_on_top(self):
        self.bg_hwnd = _wrapper_hwnd(self.bg_top) or self.bg_hwnd
        self.panel_hwnd = _wrapper_hwnd(self.panel_top) or self.panel_hwnd
        for s in self.slots:
            s.hwnd = _wrapper_hwnd(s.top) or s.hwnd
        for h in self._all_hwnds():
            _apply_styles(h)
            _keep_topmost(h)

    def destroy(self):
        for h in self._all_hwnds():
            try:
                _show(h, False)
            except Exception:
                pass
        for top in [self.bg_top, self.panel_top] + [s.top for s in self.slots]:
            try:
                top.destroy()
            except tk.TclError:
                pass
        self.slots = []
