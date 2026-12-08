"""The overlay's decisions, kept free of any window code so they can be unit-tested anywhere.

The overlay is a set of windows owned by THIS app that float above the Roblox window: a chat panel
over the spot where Roblox's own chat box sits, and chat bubbles at the bottom-right. The
platform backends (overlay_mac.py, overlay_win.py) only create our own windows and read where the
Roblox window is and whether it is in front. Everything else (what to show, where, when, fades,
dedupe) lives here.

Safety rules every backend follows (and this module never asks them to break):
  * never inject into, hook, read the memory of, send input to, or draw inside the Roblox process;
    no DLL or graphics hooks, no accessibility automation, no screen capture;
  * Roblox's window is only located through normal window-listing APIs (bounds, owner, front-most);
  * our overlay windows never take the mouse or the keyboard and never become the active/key
    window, so the player's typing keeps going to Roblox (and to our key capture's front-window check);
  * our windows are honest about what they are: titled "Jeeb Tool Relay overlay", sized to their
    content (never a full-screen sheet over the game) and NEVER hidden from screen capture
    (no SetWindowDisplayAffinity / WDA_EXCLUDEFROMCAPTURE, no NSWindowSharingNone): hiding an
    overlay from capture is a classic cheat trait and must not be added.

This module must not import tkinter, AppKit, Quartz or ctypes.
"""

import collections
import math
import re
import sys
import time
import zlib
from dataclasses import dataclass, field

# ---------------------------------------------------------------- constants

FADE_IN = 0.15
HOLD = 15.0  # Roblox TextChatService BubbleChatConfiguration.BubbleDuration default
FADE_OUT = 0.6
EVICT_FADE = 0.2
STALE_SECONDS = 120  # older messages go to the panel but never pop up as a bubble
MAX_NAME = 40
MAX_TEXT = 200
PANEL_LINES = 150  # kept for all tabs together
PANEL_SHOW = 50  # drawn for the selected tab
PANEL_BG_HOLD = 10.0  # the panel's background fades out after this long without a new message ...
PANEL_BG_FADE = 1.0  # ... over this long (the text stays; it has its own shadow)
PANEL_BG_ALPHA = 0.5  # background alpha at full opacity (times the player's opacity setting)
PANEL_FONT = 14
TAB_FONT = 12
TAB_H = 20
TAB_PAD_X = 8
TAB_GAP = 4
TAB_ROW_GAP = 3
TAB_TOP = 6
TAB_LEFT = 6
TAB_BOTTOM = 4
BADGE_H = 14
BADGE_GAP = 4
BRAND_W = 92  # room for the "Jeeb Tool Relay" tag at the right end of the tab row
BRAND_FONT = 10
IDLE_TICK_MS = 200
ANIM_TICK_MS = 40
NUDGE = 0.01
RESIZE = 0.02
MIN_PANEL_W = 200
MIN_PANEL_H = 100
BUBBLE_MAX_W = 320
BUBBLE_MIN_W = 160
AVATAR = 40
MARGIN = 16
GAP = 8
BOTTOM_RESERVE = 24
BUBBLE_TOP_LIMIT = 0.35
DEFAULT_REGION = (0.005, 0.07, 0.30, 0.33)
REGION_MIN = 0.10
REGION_MAX = 0.80
SEEN_KEYS_MAX = 500
MAC_TITLEBAR = 28
TYPED_IDLE = 60.0  # matches capture.IDLE_RESET_SECONDS: a chat box left this long is treated as closed
CLICK_IDLE = 8.0  # a click on the panel's spot that isn't followed by typing
CLOCK_SAMPLES = 50

# Config defaults live here so config.py can import them without an import cycle.
DEFAULT_ENABLED = False
DEFAULT_PANEL = True
DEFAULT_BUBBLES = True
DEFAULT_MAX_BUBBLES = 3
MIN_BUBBLES, MAX_BUBBLES = 1, 6
DEFAULT_OPACITY = 0.85
MIN_OPACITY, MAX_OPACITY = 0.3, 1.0

BRAND = "Jeeb Tool Relay"
BRAND_COLOR = "#3b82c4"  # the "Jeeb Tool Relay" tag: coloured and bold so it never reads as Roblox's own text
WINDOW_TITLE = "Jeeb Tool Relay overlay"
EDIT_LABEL = "Jeeb Tool Relay panel - adjust it with the arrows in the app"

# Roblox's classic chat name colours, in Roblox's order: its default colour for a username indexes
# this list (roblox_name_color), used when a player hasn't picked a colour.
NAME_COLORS = ("#FD2943", "#01A2FF", "#02B857", "#6B327C", "#DA8541", "#F5CD30", "#E8BAC8", "#D7C59A")
# The colours a player can pick: the 8 text colours Discord can show (in ansi code blocks), as Discord
# draws them, so the app, the overlay and Discord all show the same shade. Keys match the relay's.
COLOR_KEYS = ("red", "yellow", "green", "cyan", "blue", "pink", "white", "gray")
COLOR_HEX = dict(zip(COLOR_KEYS, ("#DC322F", "#B58900", "#859900", "#2AA198", "#268BD2", "#D33682", "#FFFFFF", "#4F545C")))

TAB_ALL = "all"
TAB_SERVER = "server"
TAB_LOBBY = "lobby:"

PALETTE = ("#e5533d", "#e3962b", "#c9b52a", "#3fa34d", "#2a9d8f", "#3b82c4", "#7b5cc4", "#c4508f")

STATUS_WAITING = "Overlay: waiting for Roblox"
STATUS_ON = "Overlay: on"
STATUS_HIDDEN = "Overlay: hidden (Roblox not in front)"
STATUS_OFF = "Overlay: off"
STATUS_EDIT = "Overlay: adjusting panel"


# ---------------------------------------------------------------- data types


@dataclass(frozen=True)
class Rect:
    """Top-left origin, in the backend's units (points on a Mac, pixels on Windows)."""

    x: float
    y: float
    w: float
    h: float

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    def contains(self, other):
        eps = 1e-6
        return (
            other.x >= self.x - eps
            and other.y >= self.y - eps
            and other.right <= self.right + eps
            and other.bottom <= self.bottom + eps
        )


@dataclass(frozen=True)
class RobloxWindow:
    game: Rect  # the game view, without the title bar or borders
    front: bool  # Roblox is the window in front
    scale: float  # backend units per design pixel (DPI scale on Windows, 1.0 on a Mac)


@dataclass
class Bubble:
    key: object
    msg: dict
    name: str
    text: str
    created: float
    evict_at: float = None
    handle: object = None
    tag: str = ""
    size: tuple = None
    size_key: tuple = None
    shown_alpha: float = -1.0


# ---------------------------------------------------------------- pure helpers


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clamp_region(r):
    """[x, y, w, h] fractions of the game view, kept inside it. Bad input gives the default."""
    try:
        vals = list(r)
    except TypeError:
        return DEFAULT_REGION
    if len(vals) != 4 or not all(_is_number(v) for v in vals):
        return DEFAULT_REGION
    x, y, w, h = (float(v) for v in vals)
    w = min(max(w, REGION_MIN), REGION_MAX)
    h = min(max(h, REGION_MIN), REGION_MAX)
    x = min(max(x, 0.0), 1.0 - w)
    y = min(max(y, 0.0), 1.0 - h)
    return tuple(round(v, 4) for v in (x, y, w, h))


def nudge_region(r, dx, dy):
    x, y, w, h = clamp_region(r)
    return clamp_region((x + dx, y + dy, w, h))


def resize_region(r, dw, dh):
    """Grow or shrink, keeping the top-left corner where it is (as far as the edges allow)."""
    x, y, w, h = clamp_region(r)
    return clamp_region((x, y, w + dw, h + dh))


def panel_rect(game, region, scale):
    fx, fy, fw, fh = clamp_region(region)
    w = max(fw * game.w, MIN_PANEL_W * scale)
    h = max(fh * game.h, MIN_PANEL_H * scale)
    w = min(w, game.w)
    h = min(h, game.h)
    x = game.x + fx * game.w
    y = game.y + fy * game.h
    x = min(max(x, game.x), game.right - w)
    y = min(max(y, game.y), game.bottom - h)
    return Rect(x, y, w, h)


def bubble_max_width(game, scale):
    return max(BUBBLE_MIN_W * scale, min(BUBBLE_MAX_W * scale, 0.45 * game.w))


def bubble_layout(game, sizes_newest_first, scale):
    """Rects for bubbles (same order as given), stacked upward from the bottom-right; None for
    any bubble that would reach above the top limit, and for every bubble older than it."""
    out = []
    right = game.right - MARGIN * scale
    y = game.bottom - BOTTOM_RESERVE * scale
    limit = game.y + BUBBLE_TOP_LIMIT * game.h
    full = False
    for w, h in sizes_newest_first:
        top = y - h
        if full or top < limit:
            full = True
            out.append(None)
            continue
        out.append(Rect(right - w, top, w, h))
        y = top - GAP * scale
    return out


def bubble_alpha(age, evict_age=None):
    if age < 0:
        a = 0.0
    elif age < FADE_IN:
        a = age / FADE_IN
    elif age <= HOLD:
        a = 1.0
    elif age < HOLD + FADE_OUT:
        a = 1.0 - (age - HOLD) / FADE_OUT
    else:
        a = 0.0
    if evict_age is not None:
        a = min(a, 1.0 - (age - evict_age) / EVICT_FADE)
    return max(0.0, min(1.0, a))


def bubble_done(age, evict_age=None):
    if age >= HOLD + FADE_OUT:
        return True
    return evict_age is not None and age - evict_age >= EVICT_FADE


def _one_line(text):
    text = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    return " ".join(text.split())


def _truncate(text, limit):
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# RP names that could pass as Roblox itself or its staff, shown in the spot where Roblox's own chat
# and notices appear. Such a name is dropped and the sender's real Roblox username is shown instead.
_OFFICIAL = re.compile(r"roblox|rbx|system|server|moderat|admin|official|staff|support|security|hyperion|anticheat")
_MOD_WORD = re.compile(r"(^|[^a-z])mods?($|[^a-z])")
_LEET = (str.maketrans("013457$@!|", "oleastsail"), str.maketrans("013457$@!|", "oieastsaii"))
_URL = re.compile(
    r"(?i)\b(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|gg|io|xyz|ru|me|co|link|ly|app|site|online|info|biz|cc|tk)\b(?:/\S*)?"
)


def looks_official(rp_name):
    low = str(rp_name or "").lower()
    if _MOD_WORD.search(low):
        return True
    flat = re.sub(r"[^a-z0-9$@!|]", "", low)
    return any(_OFFICIAL.search(v) for v in (flat, *(flat.translate(t) for t in _LEET)))


def display_name(msg):
    """'RPname (RobloxUsername)'. An RP name that could pass as Roblox/staff is replaced by the
    username alone (usernames are real Roblox accounts, so they can't be faked this way)."""
    name = _one_line(msg.get("name"))
    if name.endswith(")") and " (" in name:
        rp, user = name[:-1].rsplit(" (", 1)
        if user and looks_official(rp):
            name = user
    return _truncate(name or "?", MAX_NAME)


def bubble_text(msg):
    """The message for the overlay: one line, and links shown as [link] (the overlay sits where
    players expect Roblox's own filtered chat, so it never shows a clickable-looking address)."""
    return _truncate(_URL.sub("[link]", _one_line(msg.get("text"))), MAX_TEXT)


def channel_tag(msg):
    if msg.get("channel") != "lobby":
        return ""
    lobby = _one_line(msg.get("lobby")) or "?"
    also = msg.get("_also") or []
    return f"Lobby {lobby}" + "".join(f" + Lobby {_one_line(c)}" for c in also if c)


def panel_line(msg, show_tag=True):
    """(tag, name, text, name colour). The tag ("Lobby AB12") is only wanted on the All tab."""
    return (channel_tag(msg) if show_tag else "", display_name(msg), bubble_text(msg), readable_on_dark(name_color(msg)))


# ---------------------------------------------------------------- name colours

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,20}$")


def roblox_username(name):
    """The Roblox username from a feed name: "RpName (username)" or just "username"."""
    name = _one_line(name)
    if name.endswith(")") and " (" in name:
        user = name[:-1].rsplit(" (", 1)[1]
        if _USERNAME_RE.match(user):
            return user
    return name


def roblox_name_color(username):
    """Roblox's own default chat colour for a username (legacy ChatService GetNameValue)."""
    data = str(username or "").encode("utf-8")
    n = len(data)
    value = 0
    for i, c in enumerate(data, 1):
        reverse = n - i + 1
        if n % 2 == 1:
            reverse -= 1
        if reverse % 4 >= 2:
            c = -c
        value += c
    return NAME_COLORS[value % len(NAME_COLORS)]  # Python's % floors, like Lua's


def name_color(msg):
    """The colour the player picked (the feed's "color"), else Roblox's default for their username."""
    c = msg.get("color")
    if isinstance(c, str) and _HEX_RE.match(c):
        return c.upper()
    return roblox_name_color(roblox_username(msg.get("name")))


def _rgb(hex_color):
    h = hex_color.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))


def readable_on_light(hex_color):
    """The colour darkened enough to read on a white background (light ones: yellow, pink, tan)."""
    try:
        r, g, b = _rgb(hex_color)
    except (ValueError, AttributeError):
        return "#333333"
    lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255
    if lum <= 0.6:
        return "#%02X%02X%02X" % (r, g, b)
    k = 0.55
    return "#%02X%02X%02X" % (int(r * k), int(g * k), int(b * k))


def readable_on_dark(hex_color):
    """The colour lightened enough to read on the dark panel (Roblox's purple is too dark otherwise)."""
    try:
        r, g, b = _rgb(hex_color)
    except (ValueError, AttributeError):
        return "#DDDDDD"
    lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255
    if lum >= 0.35:
        return "#%02X%02X%02X" % (r, g, b)
    k = 0.45  # mix this much white in
    return "#%02X%02X%02X" % tuple(int(v + (255 - v) * k) for v in (r, g, b))


# ---------------------------------------------------------------- chat tabs (All / Server / Lobby X)


def lobby_tab(code):
    return TAB_LOBBY + str(code)


def tab_ids(lobbies):
    return [TAB_ALL, TAB_SERVER] + [lobby_tab(c) for c in lobbies or ()]


def tab_label(tab):
    if tab == TAB_ALL:
        return "All"
    if tab == TAB_SERVER:
        return "Server"
    return "Lobby " + str(tab)[len(TAB_LOBBY) :]


def valid_tab(tab, lobbies):
    return tab if isinstance(tab, str) and tab in tab_ids(lobbies) else TAB_ALL


def msg_tabs(msg):
    """Every tab a message shows on. One post sent to the server and lobbies arrives as one message
    with the other places in "_also" (lobby codes) and "_server" (a server copy was folded in)."""
    tabs = {TAB_ALL}
    if msg.get("channel") == "lobby":
        if msg.get("lobby"):
            tabs.add(lobby_tab(_one_line(msg.get("lobby"))))
        if msg.get("_server"):
            tabs.add(TAB_SERVER)
    else:
        tabs.add(TAB_SERVER)
    for c in msg.get("_also") or ():
        if c:
            tabs.add(lobby_tab(_one_line(c)))
    return tabs


def badge_text(n):
    return str(n) if n < 100 else "99+"


def text_width(text, size):
    """A generous guess at a system-UI-font text width (the tab pills are sized from this, and the
    same rects are used for drawing and for hit-testing, so they always agree)."""
    w = 0.0
    for ch in str(text):
        if ch == " ":
            w += 0.30
        elif ch.isupper() or ch.isdigit():
            w += 0.66
        elif ch in "ijl.,:;|!'":
            w += 0.28
        elif ch in "mwMW":
            w += 0.85
        else:
            w += 0.52
    return w * size


@dataclass(frozen=True)
class TabView:
    id: str
    label: str
    unread: int
    selected: bool
    rect: Rect  # relative to the panel's top-left corner
    badge: Rect = None  # the unread count's spot, None when there is nothing unread


@dataclass(frozen=True)
class PanelView:
    """Everything a backend needs to draw the panel. Rects are relative to the panel's corner."""

    lines: tuple  # panel_line tuples, oldest first
    tabs: tuple = ()  # TabView
    brand: Rect = None
    header_h: float = 0.0
    bg: float = 1.0  # 0..1: how much of the background is showing (it fades when the chat is quiet)
    scale: float = 1.0


def _short_label(label):
    return label[len("Lobby ") :] if label.startswith("Lobby ") else label


def tab_layout(panel_w, tabs, scale):
    """Pills for [(id, label, unread, selected)] laid out left to right at the top of a panel this
    wide. When they don't fit on one row, lobby tabs drop the word "Lobby" ("AB12"); if they still
    don't fit they wrap onto more rows. Returns (TabViews, brand rect, header height)."""
    views, brand, header_h, rows = _tab_rows(panel_w, tabs, scale)
    if rows > 1:
        short = [(tid, _short_label(label), unread, sel) for tid, label, unread, sel in tabs]
        views, brand, header_h, rows = _tab_rows(panel_w, short, scale)
    return views, brand, header_h


def _tab_rows(panel_w, tabs, scale):
    s = scale
    brand = Rect(round(panel_w - (BRAND_W + TAB_LEFT) * s, 1), round(TAB_TOP * s, 1), round(BRAND_W * s, 1), round(TAB_H * s, 1))
    left = TAB_LEFT * s
    right = max(left + 40 * s, brand.x - TAB_GAP * s)
    x, y = left, TAB_TOP * s
    rows = 1
    out = []
    for tid, label, unread, selected in tabs:
        w = 2 * TAB_PAD_X * s + text_width(label, TAB_FONT) * s
        bw = 0.0
        if unread:
            bw = max(BADGE_H, text_width(badge_text(unread), 10) + 8) * s
            w += BADGE_GAP * s + bw
        if x > left and x + w > right:
            x = left
            y += (TAB_H + TAB_ROW_GAP) * s
            rows += 1
        r = Rect(round(x, 1), round(y, 1), round(w, 1), round(TAB_H * s, 1))
        badge = None
        if unread:
            bh = BADGE_H * s
            badge = Rect(
                round(r.right - TAB_PAD_X * s * 0.6 - bw, 1), round(r.y + (r.h - bh) / 2, 1), round(bw, 1), round(bh, 1)
            )
        out.append(TabView(tid, label, int(unread), bool(selected), r, badge))
        x += w + TAB_GAP * s
    header_h = round(y + (TAB_H + TAB_BOTTOM) * s, 1)
    return tuple(out), brand, header_h, rows


def tab_at(tabs, panel, x, y):
    """The id of the tab pill under a screen point, given the panel's screen rect; else None."""
    if panel is None:
        return None
    for t in tabs:
        r = t.rect
        if panel.x + r.x <= x <= panel.x + r.right and panel.y + r.y <= y <= panel.y + r.bottom:
            return t.id
    return None


def panel_bg(idle_seconds):
    """1 while the chat is active, then fades to 0 (like Roblox's chat window background)."""
    if idle_seconds is None:
        return 0.0
    if idle_seconds <= PANEL_BG_HOLD:
        return 1.0
    return max(0.0, 1.0 - (idle_seconds - PANEL_BG_HOLD) / PANEL_BG_FADE)


class TabState:
    """Which chat tab is selected and how many messages each other tab got since it was last looked at."""

    def __init__(self, selected=TAB_ALL, lobbies=()):
        self.lobbies = [str(c) for c in lobbies or ()]
        self.selected = valid_tab(selected, self.lobbies)
        self.unread = {}

    def ids(self):
        return tab_ids(self.lobbies)

    def set_lobbies(self, lobbies):
        """Returns True when the selected tab had to change (its lobby is gone)."""
        self.lobbies = [str(c) for c in lobbies or ()]
        ids = set(self.ids())
        self.unread = {t: n for t, n in self.unread.items() if t in ids}
        new = valid_tab(self.selected, self.lobbies)
        changed = new != self.selected
        self.selected = new
        return changed

    def select(self, tab):
        """Returns True if this is a tab we have (it is then selected and its unread count cleared)."""
        if tab not in self.ids():
            return False
        self.selected = tab
        self.unread.pop(tab, None)
        return True

    def count(self, msgs):
        """Adds new messages to the unread counts of the tabs they show on (except the selected one)."""
        ids = set(self.ids())
        changed = False
        for m in msgs:
            for t in msg_tabs(m) & ids:
                if t != self.selected:
                    self.unread[t] = self.unread.get(t, 0) + 1
                    changed = True
        return changed

    def clear(self):
        changed = bool(self.unread)
        self.unread = {}
        return changed

    def shows(self, msg):
        return self.selected in msg_tabs(msg)

    def items(self):
        """[(id, label, unread, selected)] in tab order."""
        return [(t, tab_label(t), self.unread.get(t, 0), t == self.selected) for t in self.ids()]


def initials(name):
    rp = str(name or "").split(" (", 1)[0]
    letters = [w[0].upper() for w in rp.split() if w and w[0].isalnum()]
    return "".join(letters[:2]) or "?"


def initials_color(user_id):
    return PALETTE[zlib.crc32(str(user_id or "").encode("utf-8")) % len(PALETTE)]


def msg_age_seconds(msg, now_wall):
    """How old a message is. "at" may be epoch ms or s; unknown means brand new."""
    at = msg.get("at")
    if not _is_number(at):
        return 0.0
    at = at / 1000.0 if at > 1e11 else float(at)
    return now_wall - at


def overlay_visible(enabled, win, edit_mode, own_app_front):
    return bool(win is not None and enabled and (win.front or (edit_mode and own_app_front)))


def panel_visible(visible, panel_on, typing, edit_mode):
    return bool(visible and panel_on and (edit_mode or not typing))


def bubbles_visible(visible, bubbles_on, edit_mode):
    return bool(visible and bubbles_on)


def titlebar_inset(bounds, screen_frames_cg):
    """macOS: 0 when the Roblox window fills a whole screen (fullscreen), else the title bar height."""
    for s in screen_frames_cg:
        if all(abs(a - b) <= 1 for a, b in ((bounds.x, s.x), (bounds.y, s.y), (bounds.w, s.w), (bounds.h, s.h))):
            return 0
    return MAC_TITLEBAR


def cg_to_cocoa(rect, primary_h):
    """CG global rect (top-left origin of the primary display, y down) to Cocoa (y up)."""
    return Rect(rect.x, primary_h - rect.y - rect.h, rect.w, rect.h)


class ChatBoxState:
    """Whether Roblox's chat box is probably open, so the panel can step aside while the player types.

    It is opened by the chat key ("slash") or by a click on the panel's spot (Roblox's chat bar is
    under it, and clicks go straight through our window to Roblox). It is closed by Enter, Esc or a
    click anywhere else (Roblox drops the chat box's focus then). Other "cancel" events (a shortcut,
    an arrow key, another app's key) leave it as it is. It also closes on its own after a while
    without typing, so the panel always comes back.
    """

    def __init__(self):
        self.open = False
        self.typed = False
        self.last = 0.0

    def feed(self, ev, now, click_in_panel=False):
        kind = ev[0] if ev else None
        if kind == "slash":
            if not self.open:
                self.open, self.typed = True, True
            self.last = now
        elif kind in ("char", "backspace", "word_backspace"):
            if self.open:
                self.typed = True
                self.last = now
        elif kind in ("enter", "esc"):
            self.open = False
        elif kind == "cancel" and len(ev) >= 2 and ev[1] == "click":
            if click_in_panel:
                if not self.open:
                    self.typed = False
                self.open = True
                self.last = now
            else:
                self.open = False
        elif kind == "cancel" and self.open:
            self.last = now  # arrow keys etc. while editing: still in the chat box

    def force(self, is_open, now):
        self.open, self.typed, self.last = bool(is_open), bool(is_open), now

    def is_open(self, now):
        if self.open and now - self.last >= (TYPED_IDLE if self.typed else CLICK_IDLE):
            self.open = False
        return self.open


# ---------------------------------------------------------------- controller

BACKEND_PROTOCOL = """
A backend owns our overlay windows on one platform. All calls happen on the Tk thread.

  find_roblox() -> RobloxWindow | None     None when no on-screen, non-minimised Roblox window
  own_app_front() -> bool                  our own app window is the one in front
  show(visible: bool)                      show/hide everything, never activating our app
  set_game_rect(game: Rect)                mac: moves the panel window; win: just stores it
  set_panel(rect | None, view, edit_mode, opacity)
                                           None hides it; view is a PanelView (lines are panel_line
                                           tuples, oldest first; tab pills; background fade 0..1)
  measure_bubble(name, tag, text, max_w) -> (w, h)
  create_bubble(name, tag, text, avatar_png | None, initials, color, max_w) -> handle
                                           color: the sender's name colour (name + initials circle)
  place_bubble(handle, rect | None, alpha) None hides it
  set_bubble_avatar(handle, png_bytes)
  remove_bubble(handle)
  keep_on_top()                            periodic; Windows re-asserts topmost, mac does nothing
  click_point(x, y) -> (x, y)              optional: a mouse position from the key listener in
                                           backend units (Windows converts physical -> logical)
  destroy()
"""


def _safe(default=None):
    """Public controller methods never raise into app code: a broken overlay must not break chat."""

    def wrap(fn):
        def inner(self, *a, **kw):
            try:
                return fn(self, *a, **kw)
            except Exception as e:
                print(f"overlay {fn.__name__} failed: {e!r}", file=sys.stderr)
                return default

        inner.__name__ = fn.__name__
        inner.__doc__ = fn.__doc__
        return inner

    return wrap


class OverlayController:
    __doc__ = "Drives an overlay backend from the relay feed.\n" + BACKEND_PROTOCOL

    def __init__(
        self,
        cfg,
        save_cfg,
        schedule,
        backend_factory,
        avatars,
        is_copy,
        line_filter,
        on_status,
        clock=time.monotonic,
        wall=time.time,
        on_tabs=None,
    ):
        self.cfg = cfg
        self.save_cfg = save_cfg
        self.schedule = schedule
        self.backend_factory = backend_factory
        self.avatars = avatars
        self.is_copy = is_copy
        self.line_filter = line_filter
        self.on_status = on_status
        self.on_tabs = on_tabs  # on_tabs(selection_changed): the tabs or their unread counts changed
        self.clock = clock
        self.wall = wall

        self.enabled = False
        self.edit_mode = False
        self.typing = False
        self.chatbox = ChatBoxState()
        self.backend = None
        self.bubbles = []  # newest last
        self.seen_keys = collections.OrderedDict()
        self.panel_msgs = collections.deque(maxlen=PANEL_LINES)
        self.failures = 0
        self.last_win = None
        self.last_seen_win = None  # edit mode only: where Roblox was (fullscreen Space / other screen)
        self.last_own_front = False
        self.last_rect_poll = None
        self.panel_screen = None  # where the panel is on screen right now (None when not shown)
        self.clock_offsets = collections.deque(maxlen=CLOCK_SAMPLES)
        self._last_keep = None
        self._loop_gen = 0
        self._status_text = None
        self._panel_version = 0
        self._lines_cache = (None, ())
        self.tabs = TabState(getattr(cfg, "chat_tab", TAB_ALL), getattr(cfg, "lobbies", ()))
        self.panel_tabs = ()  # TabViews of the panel as drawn now (empty when it isn't shown)
        self.panel_wake = None  # clock time of the last new message (the panel background shows then)

    # ---------- small helpers ----------

    def _status(self, text, error=False):
        if text != self._status_text:
            self._status_text = text
            try:
                self.on_status(text, error)
            except Exception as e:
                print(f"overlay status failed: {e!r}", file=sys.stderr)

    def _save(self):
        try:
            self.save_cfg()
        except Exception as e:
            print(f"overlay settings not saved: {e!r}", file=sys.stderr)

    def _remember(self, key):
        self.seen_keys[key] = True
        self.seen_keys.move_to_end(key)
        while len(self.seen_keys) > SEEN_KEYS_MAX:
            self.seen_keys.popitem(last=False)

    def _drop_bubble(self, b):
        if b in self.bubbles:
            self.bubbles.remove(b)
        if b.handle is not None and self.backend is not None:
            try:
                self.backend.remove_bubble(b.handle)
            except Exception as e:
                print(f"overlay remove_bubble failed: {e!r}", file=sys.stderr)
        b.handle = None

    def _clear_bubbles(self):
        for b in list(self.bubbles):
            self._drop_bubble(b)
        self.bubbles = []

    def _teardown(self):
        self._loop_gen += 1  # stops any scheduled tick
        self._clear_bubbles()
        backend, self.backend = self.backend, None
        if backend is not None:
            try:
                backend.show(False)
            except Exception:
                pass
            try:
                backend.destroy()
            except Exception as e:
                print(f"overlay destroy failed: {e!r}", file=sys.stderr)
        self.enabled = False
        self.edit_mode = False
        self.last_win = None
        self.last_seen_win = None
        self.panel_screen = None
        self.last_rect_poll = None
        self._last_keep = None

    def _start_loop(self):
        self._loop_gen += 1
        gen = self._loop_gen
        self.schedule(0, lambda: self._loop(gen))

    def _loop(self, gen):
        if gen != self._loop_gen or not self.enabled:
            return
        delay = self.tick()
        if delay is not None and gen == self._loop_gen and self.enabled:
            self.schedule(delay, lambda: self._loop(gen))

    def _start_loop_soon(self):
        self._loop_gen += 1
        gen = self._loop_gen
        self.schedule(ANIM_TICK_MS, lambda: self._loop(gen))

    def _relayout(self):
        """Apply a change now instead of waiting for the next tick."""
        if self.enabled and self.backend is not None:
            self._step(force_poll=False)

    def _clock_skew(self):
        """How far this computer's clock seems to be ahead of the relay's: the smallest apparent age
        of recent live messages (live ones are only seconds old). 0 until we have seen one, so a
        clock that runs fast loses at most the first bubble instead of all of them."""
        return min(self.clock_offsets) if self.clock_offsets else 0.0

    def _bubble_ok(self, m, skew=0.0):
        if not (self.enabled and self.cfg.overlay_bubbles):
            return False
        if msg_age_seconds(m, self.wall()) - skew > STALE_SECONDS:
            return False
        for b in self.bubbles:
            try:
                if self.is_copy(m, b.msg):
                    return False
            except Exception:
                pass
        return True

    def _lines(self):
        key = (self._panel_version, self.tabs.selected)
        ver, lines = self._lines_cache
        if ver != key:
            show_tag = self.tabs.selected == TAB_ALL
            shown = [m for m in self.panel_msgs if self.tabs.shows(m)][-PANEL_SHOW:]
            lines = tuple(panel_line(m, show_tag) for m in shown)
            self._lines_cache = (key, lines)
        return lines

    def _tabs_changed(self, selection_changed):
        if self.on_tabs is not None:
            try:
                self.on_tabs(selection_changed)
            except Exception as e:
                print(f"overlay on_tabs failed: {e!r}", file=sys.stderr)

    def _wake_panel(self):
        self.panel_wake = self.clock()

    # ---------- public API (called by App on the Tk thread) ----------

    @_safe(default=False)
    def set_enabled(self, on):
        if not on:
            self.cfg.overlay_enabled = False
            self._save()
            self._teardown()
            self._status(STATUS_OFF)
            return False
        self.cfg.overlay_enabled = True
        self._save()
        if self.backend is None:
            try:
                self.backend = self.backend_factory()
            except Exception as e:  # OverlayUnavailable, or any platform failure
                self.backend = None
                self.enabled = False  # in memory only: the next launch tries again
                reason = str(e) or e.__class__.__name__
                self._status(f"Overlay unavailable: {reason}", error=True)
                return False
        self.enabled = True
        self.failures = 0
        self.last_rect_poll = None
        self._wake_panel()
        self._status(STATUS_WAITING)
        self._start_loop()
        return True

    @_safe()
    def set_edit(self, on):
        self.edit_mode = bool(on) and self.enabled
        self.last_rect_poll = None
        self._relayout()

    def _set_region(self, region):
        self.cfg.overlay_region = list(region)
        self._save()
        self._relayout()

    @_safe()
    def nudge(self, dx_steps, dy_steps):
        self._set_region(nudge_region(self.cfg.overlay_region, dx_steps * NUDGE, dy_steps * NUDGE))

    @_safe()
    def grow(self, dw_steps, dh_steps):
        self._set_region(resize_region(self.cfg.overlay_region, dw_steps * RESIZE, dh_steps * RESIZE))

    @_safe()
    def reset_region(self):
        self._set_region(DEFAULT_REGION)

    @_safe()
    def set_panel_on(self, on):
        self.cfg.overlay_panel = bool(on)
        self._save()
        self._relayout()

    @_safe()
    def set_bubbles_on(self, on):
        self.cfg.overlay_bubbles = bool(on)
        self._save()
        if not on:
            self._clear_bubbles()
        self._relayout()

    @_safe()
    def set_max_bubbles(self, n):
        if isinstance(n, int) and not isinstance(n, bool):
            self.cfg.overlay_max_bubbles = min(max(n, MIN_BUBBLES), MAX_BUBBLES)
            self._save()

    @_safe(default=False)
    def select_tab(self, tab):
        """Show one chat tab (from a click on its pill, or from the app window). Remembered in config."""
        if not self.tabs.select(tab):
            return False
        if getattr(self.cfg, "chat_tab", None) != self.tabs.selected:
            self.cfg.chat_tab = self.tabs.selected
            self._save()
        self._wake_panel()
        self._tabs_changed(True)
        self._relayout()
        return True

    @_safe()
    def set_lobbies(self, lobbies):
        """The joined lobbies changed: one tab each. A selected lobby that is gone falls back to All."""
        before = (self.tabs.selected, list(self.tabs.lobbies))
        changed = self.tabs.set_lobbies(lobbies)
        if changed:
            self.cfg.chat_tab = self.tabs.selected
            self._save()
        if (self.tabs.selected, self.tabs.lobbies) != before:
            self._tabs_changed(changed)
            self._relayout()

    @_safe()
    def set_typing(self, typing):
        """Force the chat-box state (pause, tests). Normal play goes through on_key."""
        self.chatbox.force(typing, self.clock())
        typing = bool(typing)
        if typing != self.typing:
            self.typing = typing
            self._relayout()

    @_safe()
    def on_key(self, ev):
        """Every key/click event from the key listener (the same ones ChatCapture gets)."""
        now = self.clock()
        in_panel = False
        if ev and ev[0] == "cancel" and len(ev) >= 4 and ev[1] == "click":
            r = self.panel_screen
            if r is not None and self.backend is not None and _is_number(ev[2]) and _is_number(ev[3]):
                conv = getattr(self.backend, "click_point", None)
                x, y = conv(ev[2], ev[3]) if conv else (ev[2], ev[3])
                tab = tab_at(self.panel_tabs, r, x, y)
                if tab is not None:
                    # A click on a tab pill (top of the panel, nowhere near Roblox's chat bar at the
                    # bottom of its chat): switch tab; it does not open Roblox's chat box.
                    self.chatbox.feed(ev, now, False)
                    self.typing = self.chatbox.is_open(now)
                    self.select_tab(tab)
                    return
                in_panel = r.x <= x <= r.right and r.y <= y <= r.bottom
        self.chatbox.feed(ev, now, in_panel)
        typing = self.chatbox.is_open(now)
        if typing != self.typing:
            self.typing = typing
            self._relayout()

    @_safe()
    def load_history(self, all_msgs):
        """A fresh feed: old messages fill the panel, never bubbles."""
        self._clear_bubbles()
        self.panel_msgs.clear()
        for m in all_msgs:
            self._remember(m.get("id"))
            if self.line_filter(m):
                self.panel_msgs.append(m)
        self._panel_version += 1
        if self.tabs.clear():
            self._tabs_changed(False)
        if self.panel_msgs:
            self._wake_panel()
        self._relayout()

    @_safe()
    def on_new(self, msgs):
        """New messages (already deduped by App)."""
        skew = self._clock_skew()
        wall = self.wall()
        for m in msgs:
            if m.get("id") not in self.seen_keys and _is_number(m.get("at")):
                self.clock_offsets.append(msg_age_seconds(m, wall))
        candidates = []
        fresh = []
        for m in msgs:
            key = m.get("id")
            if key in self.seen_keys:
                continue
            self._remember(key)
            if not self.line_filter(m):
                continue
            self.panel_msgs.append(m)
            fresh.append(m)
            if self._bubble_ok(m, skew) and not any(self.is_copy(m, c) for c in candidates):
                candidates.append(m)
        self._panel_version += 1  # also picks up "+ Lobby X" added to an earlier message
        if fresh:
            self._wake_panel()
            if self.tabs.count(fresh):
                self._tabs_changed(False)
            if not candidates:
                self._relayout()  # the background comes back even when no bubble pops up
        cap = self.cfg.overlay_max_bubbles
        candidates = candidates[-cap:]
        now = self.clock()
        for m in candidates:
            b = Bubble(
                key=m.get("id"),
                msg=m,
                name=display_name(m),
                text=bubble_text(m),
                created=now,
                tag=channel_tag(m),
            )
            self.bubbles.append(b)
            if self.avatars is not None:
                self.avatars.get(m.get("avatarUrl"))
        live = [b for b in self.bubbles if b.evict_at is None]
        for b in live[: max(0, len(live) - cap)]:
            b.evict_at = now
        if candidates and self.enabled and self.backend is not None:
            # Restart the loop at the animation rate so the fade-in is actually drawn (an idle
            # loop could be up to IDLE_TICK_MS away, past the whole FADE_IN).
            self._relayout()
            self._start_loop_soon()

    @_safe()
    def refresh_panel(self, all_msgs):
        self.panel_msgs.clear()
        for m in all_msgs:
            if self.line_filter(m):
                self.panel_msgs.append(m)
        self._panel_version += 1
        self._relayout()

    @_safe()
    def reset(self):
        self._clear_bubbles()
        self.panel_msgs.clear()
        self.seen_keys.clear()
        self._panel_version += 1
        if self.tabs.clear():
            self._tabs_changed(False)
        self._relayout()

    @_safe()
    def on_avatar(self, url, png):
        if self.backend is None or not png:
            return
        for b in self.bubbles:
            if b.handle is not None and b.msg.get("avatarUrl") == url:
                self.backend.set_bubble_avatar(b.handle, png)

    @_safe()
    def shutdown(self):
        self._teardown()

    # ---------- the loop ----------

    def tick(self):
        """One frame. Returns the delay in ms until the next one, or None to stop."""
        if not self.enabled or self.backend is None:
            return None
        try:
            delay = self._step(force_poll=False)
            self.failures = 0
            return delay
        except Exception as e:
            self.failures += 1
            print(f"overlay tick failed ({self.failures}): {e!r}", file=sys.stderr)
            if self.failures >= 3:
                self._teardown()
                self._status(f"Overlay stopped: {e}. The rest of the app still works.", error=True)
                return None
            return IDLE_TICK_MS

    def _step(self, force_poll):
        be = self.backend
        now = self.clock()
        if force_poll or self.last_rect_poll is None or (now - self.last_rect_poll) * 1000 >= IDLE_TICK_MS:
            self.last_rect_poll = now
            self.last_win = be.find_roblox()
            self.last_own_front = bool(be.own_app_front()) if self.edit_mode else False
            if self.last_win is not None:
                self.last_seen_win = self.last_win
        win = self.last_win
        if win is None and self.edit_mode and self.last_own_front and self.last_seen_win is not None:
            # Roblox is on another Space (macOS fullscreen) or off screen: adjust over its last spot.
            last = self.last_seen_win
            win = RobloxWindow(game=last.game, front=False, scale=last.scale)
        vis = overlay_visible(self.enabled, win, self.edit_mode, self.last_own_front)
        be.show(vis)

        if win is None:
            self._status(STATUS_WAITING)
        elif not vis:
            self._status(STATUS_HIDDEN)
        elif self.edit_mode:
            self._status(STATUS_EDIT)
        else:
            self._status(STATUS_ON)

        scale = win.scale if win is not None else 1.0
        self.typing = self.chatbox.is_open(now)
        self.panel_screen = None
        self.panel_tabs = ()
        fading = False
        if vis:
            be.set_game_rect(win.game)
            rect = panel_rect(win.game, self.cfg.overlay_region, scale)
            if self.cfg.overlay_panel and not self.edit_mode:
                self.panel_screen = rect  # also while it steps aside, for clicks on Roblox's chat there
            if panel_visible(vis, self.cfg.overlay_panel, self.typing, self.edit_mode):
                view = self._panel_view(rect, scale, now)
                fading = 0.0 < view.bg < 1.0
                if not self.edit_mode:
                    self.panel_tabs = view.tabs
                be.set_panel(rect, view, self.edit_mode, self.cfg.overlay_opacity)
            else:
                be.set_panel(None, None, self.edit_mode, self.cfg.overlay_opacity)
        else:
            be.set_panel(None, None, self.edit_mode, self.cfg.overlay_opacity)

        animating = self._step_bubbles(be, win, vis, now, scale) or fading

        if self._last_keep is None or now - self._last_keep >= 1.0:
            self._last_keep = now
            be.keep_on_top()
        return ANIM_TICK_MS if animating else IDLE_TICK_MS

    def _panel_view(self, rect, scale, now):
        tabs, brand, header_h = tab_layout(rect.w, self.tabs.items(), scale)
        if self.edit_mode:
            bg = 1.0
        else:
            bg = round(panel_bg(None if self.panel_wake is None else now - self.panel_wake), 2)
        return PanelView(lines=self._lines(), tabs=tabs, brand=brand, header_h=header_h, bg=bg, scale=scale)

    def _step_bubbles(self, be, win, vis, now, scale):
        # finished bubbles go first
        for b in list(self.bubbles):
            age = now - b.created
            evict_age = None if b.evict_at is None else b.evict_at - b.created
            if bubble_done(age, evict_age):
                self._drop_bubble(b)
        if not self.bubbles:
            return False
        show = bubbles_visible(vis, self.cfg.overlay_bubbles, self.edit_mode)
        if not show or win is None:
            for b in self.bubbles:
                if b.handle is not None and b.shown_alpha != 0.0:
                    be.place_bubble(b.handle, None, 0.0)
                    b.shown_alpha = 0.0
            return False

        max_w = bubble_max_width(win.game, scale)
        for b in self.bubbles:  # oldest first
            key = (b.name, b.tag, b.text, round(max_w, 1))
            if b.size_key != key:
                b.size = tuple(be.measure_bubble(b.name, b.tag, b.text, max_w))
                b.size_key = key
                if b.handle is not None:  # the width limit changed: rebuild at the new size
                    be.remove_bubble(b.handle)
                    b.handle = None
            if b.handle is None:
                png = self.avatars.get(b.msg.get("avatarUrl")) if self.avatars is not None else None
                b.handle = be.create_bubble(
                    b.name,
                    b.tag,
                    b.text,
                    png,
                    initials(b.name),
                    name_color(b.msg),
                    max_w,
                )
                b.shown_alpha = -1.0

        newest_first = list(reversed(self.bubbles))
        rects = bubble_layout(win.game, [b.size for b in newest_first], scale)
        animating = False
        for b, rect in zip(newest_first, rects):
            age = now - b.created
            if rect is None:
                if b.evict_at is None:
                    b.evict_at = now  # no room: let it go
                be.place_bubble(b.handle, None, 0.0)
                b.shown_alpha = 0.0
                continue
            evict_age = None if b.evict_at is None else b.evict_at - b.created
            a = round(bubble_alpha(age, evict_age), 3)
            be.place_bubble(b.handle, rect, a)
            b.shown_alpha = a
            if age < FADE_IN or 0.0 < a < 1.0 or b.evict_at is not None:
                animating = True
        return animating
