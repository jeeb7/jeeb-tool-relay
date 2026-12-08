"""Look and feel of the app window: Roblox-style dark colours, fonts, rounded buttons and cards.

Only tkinter is needed. Pillow is used when it is there (smoother logo and a round profile picture),
and everything still works without it.
"""

import base64
import io
import math
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

# ---------- colours (Roblox desktop app, dark) ----------

BG = "#111216"  # window
SIDEBAR = "#191A1F"  # left rail, chat log
SURFACE = "#232428"  # cards
RAISED = "#2D2F35"  # raised / hover / secondary buttons
BORDER = "#393B3D"
TEXT = "#F7F7F8"
MUTED = "#A6A9AF"
FAINT = "#6F727A"  # other scenes in the chat log
PRIMARY = "#335FFF"
PRIMARY_HOVER = "#4A71FF"
SUCCESS = "#00B06F"
SUCCESS_HOVER = "#14C482"
DANGER = "#E5434D"
DANGER_HOVER = "#F05A63"
DANGER_TEXT = "#FF6B73"  # error text, readable on the dark background
WARNING_TEXT = "#F5B83D"

WINDOW_SIZE = (860, 620)
SIDEBAR_WIDTH = 180

# (normal, hover, pressed, text) for each button variant; disabled is shared.
VARIANTS = {
    "primary": (PRIMARY, PRIMARY_HOVER, "#2A50D9", TEXT),
    "success": (SUCCESS, SUCCESS_HOVER, "#00975F", TEXT),
    "secondary": (RAISED, "#393B42", "#25272C", TEXT),
    "danger": (DANGER, DANGER_HOVER, "#C9363F", TEXT),
    "ghost": (SURFACE, RAISED, "#1E1F23", TEXT),
    "chip": (RAISED, "#393B42", "#25272C", TEXT),
    "chip_on": (TEXT, "#FFFFFF", "#DADBDE", BG),
    "nav": (SIDEBAR, SURFACE, "#202126", MUTED),
    "nav_on": (RAISED, RAISED, RAISED, TEXT),
}
DISABLED = ("#2A2B30", "#6A6D74")


def _bg_of(widget):
    """A widget's background colour (tk widgets have one; ttk widgets get it from their style)."""
    try:
        return widget.cget("background")
    except tk.TclError:
        pass
    try:
        style = widget.cget("style") or widget.winfo_class()
        return ttk.Style(widget).lookup(style, "background") or BG
    except tk.TclError:
        return BG


def rounded_rect(canvas, x1, y1, x2, y2, r, **kw):
    """A rounded rectangle as one polygon with real quarter-circle corners (Tk has none of its own)."""
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = []
    steps = max(2, int(r / 1.5))
    for cx, cy, start in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for i in range(steps + 1):
            a = math.radians(start + 90 * i / steps)
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    return canvas.create_polygon(pts, **kw)


# ---------- fonts and ttk theme ----------


def make_fonts(root):
    """Named fonts in pixels (negative sizes), so they look the same size on macOS and Windows."""
    family = tkfont.nametofont("TkDefaultFont", root=root).actual("family")
    mono = "Menlo" if root.tk.call("tk", "windowingsystem") == "aqua" else "Consolas"

    def f(size, weight="normal", fam=family):
        return tkfont.Font(root=root, family=fam, size=-size, weight=weight)

    return {
        "title": f(17, "bold"),
        "h2": f(15, "bold"),
        "body": f(13),
        "body_bold": f(13, "bold"),
        "small": f(12),
        "chat": f(14),
        "chat_bold": f(14, "bold"),
        "brand": f(15, "bold"),
        "nav": f(14, "bold"),
        "mono": f(22, "bold", mono),
        "glyph": f(16),
    }


def setup_theme(root):
    """Dark Roblox-like styling for every ttk widget we use, plus tk option defaults. Returns the fonts."""
    fonts = make_fonts(root)
    root.configure(bg=BG)
    root.option_add("*Font", fonts["body"])
    root.option_add("*TCombobox*Listbox.background", SURFACE)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", PRIMARY)
    root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    root.option_add("*TCombobox*Listbox.font", fonts["body"])
    root.option_add("*Listbox.background", SURFACE)
    root.option_add("*Listbox.foreground", TEXT)
    root.option_add("*Listbox.selectBackground", PRIMARY)
    root.option_add("*Listbox.selectForeground", TEXT)
    root.option_add("*Listbox.highlightThickness", 0)
    root.option_add("*Listbox.borderWidth", 0)

    s = ttk.Style(root)
    try:
        s.theme_use("clam")
    except tk.TclError:
        pass
    s.configure(".", background=BG, foreground=TEXT, font=fonts["body"], bordercolor=BORDER,
                lightcolor=BORDER, darkcolor=BORDER, troughcolor=SIDEBAR, focuscolor=PRIMARY,
                selectbackground=PRIMARY, selectforeground=TEXT, insertcolor=TEXT, fieldbackground=SIDEBAR)
    s.configure("TFrame", background=BG)
    s.configure("Card.TFrame", background=SURFACE)
    s.configure("TLabel", background=BG, foreground=TEXT)
    s.configure("Card.TLabel", background=SURFACE, foreground=TEXT)

    field = dict(fieldbackground=SIDEBAR, foreground=TEXT, insertcolor=TEXT, bordercolor=BORDER,
                 lightcolor=SIDEBAR, darkcolor=SIDEBAR, padding=(10, 7), selectbackground=PRIMARY,
                 selectforeground=TEXT)
    s.configure("TEntry", **field)
    s.map("TEntry", bordercolor=[("focus", PRIMARY)], lightcolor=[("focus", SIDEBAR)])
    s.configure("TCombobox", **field, background=RAISED, arrowcolor=TEXT, arrowsize=14)
    s.map(
        "TCombobox",
        fieldbackground=[("readonly", SIDEBAR), ("disabled", SURFACE)],
        foreground=[("disabled", MUTED)],
        background=[("active", "#393B42"), ("pressed", RAISED)],
        bordercolor=[("focus", PRIMARY)],
        arrowcolor=[("disabled", MUTED)],
    )

    for name, bg in (("TCheckbutton", BG), ("Card.TCheckbutton", SURFACE)):
        s.configure(name, background=bg, foreground=TEXT, font=fonts["body"], padding=(0, 4),
                    indicatorbackground=SIDEBAR, indicatorforeground=TEXT, indicatormargin=(0, 0, 8, 0),
                    indicatorsize=16, upperbordercolor=BORDER, lowerbordercolor=BORDER, focuscolor=bg)
        s.map(
            name,
            background=[("active", bg)],
            foreground=[("disabled", MUTED)],
            indicatorbackground=[("selected", PRIMARY), ("active", RAISED)],
            upperbordercolor=[("selected", PRIMARY)],
            lowerbordercolor=[("selected", PRIMARY)],
        )

    _checkbox_images(root, s)

    # A slim scrollbar with no arrows, like Roblox's.
    s.layout("Dark.Vertical.TScrollbar", [
        ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    s.configure("Dark.Vertical.TScrollbar", troughcolor=SIDEBAR, background=RAISED, bordercolor=SIDEBAR,
                lightcolor=RAISED, darkcolor=RAISED, gripcount=0, arrowsize=10, width=10)
    s.map("Dark.Vertical.TScrollbar", background=[("active", "#4A4C52"), ("pressed", "#4A4C52")])
    return fonts


def _checkbox_png(size, on, bg):
    """A rounded checkbox, drawn 4x bigger and shrunk so the edges are smooth. None without Pillow."""
    pil = _pillow()
    if not pil:
        return None
    Image, ImageDraw = pil
    k = 4
    big = Image.new("RGBA", (size * k, size * k), bg)
    d = ImageDraw.Draw(big)
    box = (k, k, size * k - k - 1, size * k - k - 1)
    if on:
        d.rounded_rectangle(box, radius=4 * k, fill=PRIMARY)
        pts = [(0.27, 0.52), (0.44, 0.68), (0.74, 0.34)]
        d.line([(x * size * k, y * size * k) for x, y in pts], fill=TEXT, width=int(2.2 * k), joint="curve")
    else:
        d.rounded_rectangle(box, radius=4 * k, fill=SIDEBAR, outline="#5A5D64", width=int(1.5 * k))
    img = big.resize((size, size), Image.LANCZOS).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _checkbox_images(root, style):
    """Roblox-like checkboxes (blue with a white tick) for TCheckbutton and Card.TCheckbutton. Without
    Pillow the clam theme's own (dark-coloured) indicator stays."""
    keep = []
    for name, bg in (("TCheckbutton", BG), ("Card.TCheckbutton", SURFACE)):
        off, on = _checkbox_png(18, False, bg), _checkbox_png(18, True, bg)
        if not off or not on:
            return
        try:
            img_off = tk.PhotoImage(master=root, data=off)
            img_on = tk.PhotoImage(master=root, data=on)
            element = name.replace(".", "_") + "_box"
            style.element_create(element, "image", img_off, ("selected", img_on), width=26, sticky="w")
            style.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                (element, {"side": "left", "sticky": ""}),
                ("Checkbutton.label", {"side": "left", "sticky": "nswe"})]})])
            style.configure(name, padding=(0, 4, 0, 4))
            keep += [img_off, img_on]
        except tk.TclError:
            return
    root._jtr_checkbox_images = keep  # Tk frees images nothing in Python refers to


# ---------- widgets ----------


class RoundButton(getattr(tk, "Canvas", object)):
    """A rounded button drawn on a canvas (ttk buttons ignore colours on macOS).

    Variants: primary, success, secondary, danger, ghost, chip, chip_on, nav, nav_on.
    Supports .configure/.config/.cget for text, command, state ("normal"/"disabled"), variant and badge,
    like a Tk button, plus .invoke()."""

    OWN = ("text", "command", "state", "variant", "badge")

    def __init__(self, master, text="", command=None, variant="primary", width=None, height=34, radius=8,
                 font=None, padx=16, anchor="center", bg=None, badge=0, min_width=0, icon="", icon_font=None):
        self._text = str(text)
        self._command = command
        self._state = "normal"
        self._variant = variant if variant in VARIANTS else "primary"
        self._badge = badge or 0
        self._fixed_width = width
        self._min_width = min_width
        self._h = height
        self._radius = radius
        self._padx = padx
        self._anchor = anchor
        self._icon = icon
        self._icon_font = icon_font or font
        self._font = font or tkfont.nametofont("TkDefaultFont")
        self._hover = False
        self._pressed = False
        super().__init__(master, width=self._wanted_width(), height=height, bg=bg or _bg_of(master),
                         highlightthickness=0, bd=0, cursor="hand2", takefocus=0)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    # --- Tk-like API ---

    def configure(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        if not kw:
            return super().configure()
        redraw = False
        if "text" in kw:
            self._text = str(kw.pop("text"))
            redraw = True
        if "command" in kw:
            self._command = kw.pop("command")
        if "state" in kw:
            state = str(kw.pop("state"))
            self._state = "disabled" if state == "disabled" else "normal"
            redraw = True
        if "variant" in kw:
            v = kw.pop("variant")
            self._variant = v if v in VARIANTS else self._variant
            redraw = True
        if "badge" in kw:
            self._badge = kw.pop("badge") or 0
            redraw = True
        if kw:
            super().configure(**kw)
        if redraw:
            w = self._wanted_width()
            if int(float(super().cget("width"))) != w:
                super().configure(width=w)
            self._draw()
        return None

    config = configure

    def cget(self, key):
        if key == "text":
            return self._text
        if key == "command":
            return self._command
        if key == "state":
            return self._state
        if key == "variant":
            return self._variant
        if key == "badge":
            return self._badge
        return super().cget(key)

    __getitem__ = cget

    def __setitem__(self, key, value):
        self.configure({key: value})

    def invoke(self):
        if self._state != "disabled" and self._command:
            return self._command()
        return None

    # --- drawing ---

    def _badge_text(self):
        n = self._badge
        if not n:
            return ""
        return str(n) if not isinstance(n, int) or n < 100 else "99+"

    def _badge_width(self):
        t = self._badge_text()
        return max(20, self._font.measure(t) + 12) if t else 0

    def _wanted_width(self):
        if self._fixed_width:
            return self._fixed_width
        w = self._font.measure(self._text) + 2 * self._padx
        if self._badge_text():
            w += self._badge_width() + 6
        return max(w, self._min_width)

    def _colors(self):
        if self._state == "disabled":
            return DISABLED
        normal, hover, pressed, fg = VARIANTS[self._variant]
        if self._pressed and self._hover:
            return pressed, fg
        if self._hover:
            return hover, fg
        return normal, fg

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        if w <= 1:
            w = int(float(super().cget("width")))
        h = self._h
        fill, fg = self._colors()
        if fill != _bg_of_canvas(self):
            rounded_rect(self, 0, 0, w, h, self._radius, fill=fill, outline=fill)
        bw = self._badge_width()
        if self._icon:  # a glyph in a fixed-width column, so labels line up whatever the glyph's width
            self.create_text(self._padx + 10, h / 2, text=self._icon, fill=fg, font=self._icon_font, anchor="center")
        if self._anchor == "w":
            x = self._padx + (32 if self._icon else 0)
            self.create_text(x, h / 2, text=self._text, fill=fg, font=self._font, anchor="w")
        else:
            cx = (w - (bw + 6 if bw else 0)) / 2
            self.create_text(cx, h / 2, text=self._text, fill=fg, font=self._font, anchor="center")
        if bw:
            bh = 20
            x2 = w - (self._padx if self._anchor == "w" else self._padx - 4)
            x1 = x2 - bw
            y1 = (h - bh) / 2
            rounded_rect(self, x1, y1, x2, y1 + bh, bh / 2, fill=PRIMARY, outline=PRIMARY)
            self.create_text((x1 + x2) / 2, h / 2, text=self._badge_text(), fill=TEXT, font=self._font)
        super().configure(cursor="arrow" if self._state == "disabled" else "hand2")

    # --- mouse ---

    def _on_enter(self, _e):
        self._hover = True
        self._draw()

    def _on_leave(self, _e):
        self._hover = False
        self._draw()

    def _on_press(self, _e):
        self._pressed = True
        self._draw()

    def _on_release(self, e):
        was = self._pressed
        self._pressed = False
        self._draw()
        inside = 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height()
        if was and inside:
            self.invoke()


def _bg_of_canvas(canvas):
    return tk.Canvas.cget(canvas, "background")


class Card(getattr(tk, "Canvas", object)):
    """A rounded panel. Put children in .body. Pack/grid the card with fill="x" (it then grows to fit
    its content's height) or, with fill_height=True, let it fill the space it is given."""

    def __init__(self, master, bg=SURFACE, border=BORDER, radius=12, pad=16, fill_height=False, outer_bg=None):
        super().__init__(master, bg=outer_bg or _bg_of(master), highlightthickness=0, bd=0, width=1, height=1)
        self.card_bg, self.border, self.radius, self.pad = bg, border, radius, pad
        self.fill_height = fill_height
        self.body = tk.Frame(self, bg=bg)
        self._win = self.create_window(pad, pad, window=self.body, anchor="nw")
        self.bind("<Configure>", self._on_resize)
        if not fill_height:
            self.body.bind("<Configure>", self._fit_height, add="+")
            self.bind("<Map>", self._fit_height, add="+")
            self.after_idle(self._fit_height)

    def set_border(self, color):
        self.border = color
        self.itemconfigure("frame", outline=color)

    def _fit_height(self, _e=None):
        """Grows or shrinks the card to its content, once things have settled."""
        if not getattr(self, "_fit_pending", False):
            self._fit_pending = True
            self.after_idle(self._do_fit)

    def _do_fit(self):
        self._fit_pending = False
        if not self.winfo_exists():
            return
        h = self.body.winfo_reqheight() + 2 * self.pad
        if int(float(self.cget("height"))) != h:
            self.configure(height=h)

    def _on_resize(self, e):
        w, h = e.width, e.height
        self.itemconfigure(self._win, width=max(1, w - 2 * self.pad))
        if self.fill_height:
            self.itemconfigure(self._win, height=max(1, h - 2 * self.pad))
        self.delete("frame")
        rounded_rect(self, 0.5, 0.5, w - 1.5, h - 1.5, self.radius, fill=self.card_bg, outline=self.border,
                     tags=("frame",))
        self.tag_lower("frame")


class Swatch(getattr(tk, "Canvas", object)):
    """A round colour choice with a ring when selected."""

    def __init__(self, master, color, command, size=34):
        super().__init__(master, width=size, height=size, bg=_bg_of(master), highlightthickness=0, bd=0,
                         cursor="hand2", takefocus=0)
        self.size = size
        self.create_oval(2, 2, size - 2, size - 2, outline=_bg_of(master), width=2, tags=("ring",))
        self.create_oval(7, 7, size - 7, size - 7, fill=color, outline=color, tags=("dot",))
        self.bind("<Button-1>", lambda e: command())

    def set_selected(self, on):
        self.itemconfigure("ring", outline=TEXT if on else _bg_of_canvas(self))


# ---------- pictures ----------


def _pillow():
    try:
        from PIL import Image, ImageDraw

        return Image, ImageDraw
    except Exception:
        return None


def round_picture_png(png, size, bg):
    """The picture cut to a smooth circle on `bg`, as PNG bytes, or None without Pillow."""
    pil = _pillow()
    if not pil:
        return None
    Image, ImageDraw = pil
    try:
        img = Image.open(io.BytesIO(png)).convert("RGBA")
        side = min(img.size)
        left, top = (img.width - side) // 2, (img.height - side) // 2
        img = img.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
        big = size * 4
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, big - 1, big - 1), fill=255)
        mask = mask.resize((size, size), Image.LANCZOS)
        out = Image.new("RGBA", (size, size), bg)
        ring = Image.new("RGBA", (size, size), RAISED)
        out.paste(ring, (0, 0), mask)
        out.paste(img, (0, 0), Image.composite(img.getchannel("A"), Image.new("L", img.size, 0), mask))
        buf = io.BytesIO()
        out.convert("RGB").save(buf, "PNG")
        return buf.getvalue()
    except Exception:
        return None


def photo_from_png(master, png, size=None, round_bg=None):
    """A tk.PhotoImage from PNG bytes: round and smooth with Pillow, else shrunk by Tk to about `size`."""
    if round_bg is not None and size:
        rounded = round_picture_png(png, size, round_bg)
        if rounded:
            png = rounded
    try:
        img = tk.PhotoImage(master=master, data=base64.b64encode(png).decode("ascii"))
    except tk.TclError:
        return None
    if size:
        factor = max(1, round(max(img.width(), img.height()) / size))
        if factor > 1:
            img = img.subsample(factor)
    return img


def photo_from_file(master, path, size):
    """A square picture file at `size` pixels (smooth with Pillow, else Tk's subsample)."""
    pil = _pillow()
    if pil:
        try:
            Image = pil[0]
            img = Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "PNG")
            return tk.PhotoImage(master=master, data=base64.b64encode(buf.getvalue()).decode("ascii"))
        except Exception:
            pass
    try:
        img = tk.PhotoImage(master=master, file=path)
    except tk.TclError:
        return None
    factor = max(1, round(img.width() / size))
    return img.subsample(factor) if factor > 1 else img


def placeholder_avatar(master, size, bg, fill=RAISED):
    """A plain grey circle, drawn pixel by pixel (no Pillow needed)."""
    img = tk.PhotoImage(master=master, width=size, height=size)
    r = size / 2
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            inside = (x + 0.5 - r) ** 2 + (y + 0.5 - r) ** 2 <= r * r
            row.append(fill if inside else bg)
        rows.append("{" + " ".join(row) + "}")
    img.put(" ".join(rows))
    return img
