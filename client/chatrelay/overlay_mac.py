"""macOS overlay backend: one borderless, click-through, non-activating NSPanel of our own.

It lives in this (Tk) process and is driven from the Tk main thread. Safety:
  * Roblox is only located with CGWindowListCopyWindowInfo (owner pid, layer, bounds). That needs
    no Screen Recording permission; window titles (kCGWindowName) are never read.
  * Nothing is sent to, read from or drawn inside the Roblox process. Our panel is a separate
    window floating above it, like a sticky note.
  * The panel ignores the mouse for good, can never become key or main, is shown with
    orderFrontRegardless (which does not activate our app), and sits at NSStatusWindowLevel, never
    layer 0. So Roblox stays the key, front layer-0 window and keys_mac.py's check still works.
"""

import dataclasses
import os
import time

import AppKit
import Foundation
import objc  # noqa: F401  (pyobjc runtime; imported so PyInstaller bundles it)
import Quartz

from .overlay_core import (
    AVATAR,
    BRAND,
    BRAND_COLOR,
    BRAND_FONT,
    EDIT_LABEL,
    PANEL_BG_ALPHA,
    PANEL_FONT,
    TAB_FONT,
    TAB_PAD_X,
    WINDOW_TITLE,
    Rect,
    RobloxWindow,
    badge_text,
    cg_to_cocoa,
    readable_on_light,
    titlebar_inset,
)

ROBLOX_BUNDLE_ID = "com.roblox.RobloxPlayer"
OVERLAY_LEVEL = AppKit.NSStatusWindowLevel  # 25: above normal (0) and floating (3) windows
MIN_ROBLOX_W, MIN_ROBLOX_H = 200, 150
WINDOW_LIST_TTL = 0.05

PAD = 8
GAP_AV = 8
PAD_R = 10


class ChatRelayOverlayPanel(AppKit.NSPanel):
    """Never key, never main: the keyboard stays with Roblox."""

    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class ChatRelayFlippedView(AppKit.NSView):
    """Top-left origin, so the controller's rects map straight on."""

    def isFlipped(self):
        return True


def _color(hex_or_rgb, alpha=1.0):
    if isinstance(hex_or_rgb, str):
        h = hex_or_rgb.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    else:
        r, g, b = hex_or_rgb
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, alpha)


def _font(size, bold=False):
    return AppKit.NSFont.boldSystemFontOfSize_(size) if bold else AppKit.NSFont.systemFontOfSize_(size)


_SHADOW = None


def _text_shadow():
    """A soft dark shadow under the panel's text, so it reads on any game scene once the panel's
    background has faded (Roblox's own chat text does the same)."""
    global _SHADOW
    if _SHADOW is None:
        sh = AppKit.NSShadow.alloc().init()
        sh.setShadowOffset_(Foundation.NSMakeSize(0.0, -1.0))
        sh.setShadowBlurRadius_(2.0)
        sh.setShadowColor_(AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0, 0, 0, 0.95))
        _SHADOW = sh
    return _SHADOW


def _attr(text, size, color, bold=False, shadow=False, para=None):
    attrs = {AppKit.NSFontAttributeName: _font(size, bold), AppKit.NSForegroundColorAttributeName: color}
    if shadow:
        attrs[AppKit.NSShadowAttributeName] = _text_shadow()
    if para is not None:
        attrs[AppKit.NSParagraphStyleAttributeName] = para
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(text, attrs)


def _centered():
    para = AppKit.NSMutableParagraphStyle.alloc().init()
    para.setAlignment_(AppKit.NSTextAlignmentCenter)
    return para


def _view(frame, flipped=True):
    cls = ChatRelayFlippedView if flipped else AppKit.NSView
    v = cls.alloc().initWithFrame_(frame)
    v.setWantsLayer_(True)
    return v


def _label(attributed, wrap=False):
    if wrap:
        f = AppKit.NSTextField.wrappingLabelWithString_("")
    else:
        f = AppKit.NSTextField.labelWithString_("")
        f.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    f.setAttributedStringValue_(attributed)
    f.setEditable_(False)
    f.setSelectable_(False)
    f.setDrawsBackground_(False)
    f.setBezeled_(False)
    return f


def _clip(view):
    view.layer().setMasksToBounds_(True)
    if hasattr(view, "setClipsToBounds_"):
        view.setClipsToBounds_(True)


def _rect(x, y, w, h):
    return Foundation.NSMakeRect(float(x), float(y), float(w), float(h))


class _BubbleHandle:
    def __init__(self, view, avatar_slot, frame_size):
        self.view = view
        self.avatar_slot = avatar_slot
        self.size = frame_size
        self.last = None


class MacOverlayBackend:
    def __init__(self, root):
        self.root = root
        self._pid = os.getpid()
        self._shown = False
        self._game = None
        self._wins = (0.0, [])
        self._panel_state = None
        self._lines = None

        screen = AppKit.NSScreen.screens()[0].frame()
        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        p = ChatRelayOverlayPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            _rect(0, 0, screen.size.width, screen.size.height), style, AppKit.NSBackingStoreBuffered, False
        )
        p.setFloatingPanel_(True)  # this resets the level to 3 ...
        p.setLevel_(OVERLAY_LEVEL)  # ... so the level is set after it
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(False)
        p.setIgnoresMouseEvents_(True)  # permanent: clicks always go through to Roblox
        p.setHidesOnDeactivate_(False)
        p.setBecomesKeyOnlyIfNeeded_(True)
        p.setReleasedWhenClosed_(False)
        p.setExcludedFromWindowsMenu_(True)
        p.setTitle_(WINDOW_TITLE)  # says what it is to anyone listing windows; never hidden from capture
        p.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
        )
        self.panel = p
        self.content = _view(_rect(0, 0, screen.size.width, screen.size.height))
        p.setContentView_(self.content)

        # chat panel
        self.chat = _view(_rect(0, 0, 300, 200))
        self.chat.layer().setCornerRadius_(8)
        _clip(self.chat)
        para = AppKit.NSMutableParagraphStyle.alloc().init()
        para.setAlignment_(AppKit.NSTextAlignmentRight)
        self.header = _label(_attr(BRAND, BRAND_FONT, _color(BRAND_COLOR), bold=True, shadow=True, para=para))
        self.chat.addSubview_(self.header)
        self.tab_holder = _view(_rect(0, 0, 10, 10))
        self.chat.addSubview_(self.tab_holder)
        self._tab_pills = []  # (pill view, TabView)
        self.edit_label = _label(_attr(EDIT_LABEL, 11, _color("#ffcc00"), bold=True), wrap=True)
        self.chat.addSubview_(self.edit_label)
        self.clip = _view(_rect(0, 0, 10, 10))
        _clip(self.clip)
        self.chat.addSubview_(self.clip)
        self.text = _label(_attr("", 13, _color("#f0f0f0")), wrap=True)
        self.clip.addSubview_(self.text)
        self.chat.setHidden_(True)
        self.content.addSubview_(self.chat)

    # ---------- finding Roblox (window list only) ----------

    def _window_list(self):
        at, wins = self._wins
        now = time.monotonic()
        if now - at > WINDOW_LIST_TTL:
            wins = (
                Quartz.CGWindowListCopyWindowInfo(
                    Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                    Quartz.kCGNullWindowID,
                )
                or []
            )
            self._wins = (now, wins)
        return wins

    @staticmethod
    def _front_pid(wins):
        for w in wins:
            if w.get("kCGWindowLayer", 1) != 0:
                continue
            pid = w.get("kCGWindowOwnerPID")
            return int(pid) if pid is not None else None
        return None

    def _primary_h(self):
        return AppKit.NSScreen.screens()[0].frame().size.height

    def _screen_frames_cg(self):
        ph = self._primary_h()
        out = []
        for s in AppKit.NSScreen.screens():
            f = s.frame()
            out.append(Rect(f.origin.x, ph - f.origin.y - f.size.height, f.size.width, f.size.height))
        return out

    def find_roblox(self):
        apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(ROBLOX_BUNDLE_ID) or []
        pids = {int(a.processIdentifier()) for a in apps}
        if not pids:
            return None
        wins = self._window_list()
        best = None
        for w in wins:
            if w.get("kCGWindowLayer", 1) != 0 or int(w.get("kCGWindowOwnerPID", -1)) not in pids:
                continue
            b = w.get("kCGWindowBounds") or {}
            r = Rect(float(b.get("X", 0)), float(b.get("Y", 0)), float(b.get("Width", 0)), float(b.get("Height", 0)))
            if r.w < MIN_ROBLOX_W or r.h < MIN_ROBLOX_H:
                continue
            if best is None or r.w * r.h > best.w * best.h:
                best = r
        if best is None:
            return None
        inset = titlebar_inset(best, self._screen_frames_cg())
        game = Rect(best.x, best.y + inset, best.w, best.h - inset)
        return RobloxWindow(game=game, front=self._front_pid(wins) in pids, scale=1.0)

    def own_app_front(self):
        return self._front_pid(self._window_list()) == self._pid

    # ---------- our panel ----------

    def show(self, visible):
        if visible == self._shown:
            return
        self._shown = visible
        if visible:
            self.panel.orderFrontRegardless()  # shows without activating our app
        else:
            self.panel.orderOut_(None)

    def set_game_rect(self, game):
        if game == self._game:
            return
        self._game = game
        c = cg_to_cocoa(game, self._primary_h())
        self.panel.setFrame_display_(_rect(c.x, c.y, c.w, c.h), True)

    def _local(self, r):
        g = self._game or Rect(0, 0, 0, 0)
        return _rect(r.x - g.x, r.y - g.y, r.w, r.h)

    def set_panel(self, rect, view, edit_mode, opacity):
        if rect is None or view is None:
            if self._panel_state is not None:
                self.chat.setHidden_(True)
                self._panel_state = None
            return
        state = (rect, self._game, edit_mode, opacity, view)
        if state == self._panel_state:
            return
        prev, self._panel_state = self._panel_state, state
        if prev is not None and prev[:4] == state[:4] and dataclasses.replace(prev[4], bg=view.bg) == view:
            self._apply_bg(view, opacity)  # only the background fade moved on
            return
        s = view.scale
        w, h = rect.w, rect.h
        self.chat.setFrame_(self._local(rect))
        layer = self.chat.layer()
        if edit_mode:
            layer.setBorderWidth_(2)
            layer.setBorderColor_(_color("#ffcc00").CGColor())
        else:
            layer.setBorderWidth_(0)

        # brand tag, right end of the tab row
        b = view.brand
        fit = self.header.fittingSize()
        bw = max(b.w, fit.width + 2)  # right-aligned: never cut the brand tag short
        self.header.setFrame_(_rect(b.right - bw, b.y + (b.h - fit.height) / 2, bw, fit.height))

        # tab pills
        self.tab_holder.setFrame_(_rect(0, 0, w, view.header_h))
        for pill, _ in self._tab_pills:
            pill.removeFromSuperview()
        self._tab_pills = []
        for t in view.tabs:
            pill = _view(_rect(t.rect.x, t.rect.y, t.rect.w, t.rect.h))
            pill.layer().setCornerRadius_(t.rect.h / 2)
            text_w = (t.badge.x - t.rect.x if t.badge else t.rect.w) - (TAB_PAD_X * s if t.badge else 0)
            color = _color("#ffffff") if t.selected else _color("#d2d2d2")
            lab = _label(_attr(t.label, TAB_FONT * s, color, bold=t.selected, shadow=True, para=_centered()))
            lh = lab.fittingSize().height
            lab.setFrame_(_rect(0 if not t.badge else TAB_PAD_X * s * 0.5, (t.rect.h - lh) / 2, text_w, lh))
            pill.addSubview_(lab)
            if t.badge:
                bd = t.badge
                badge = _view(_rect(bd.x - t.rect.x, bd.y - t.rect.y, bd.w, bd.h))
                badge.layer().setCornerRadius_(bd.h / 2)
                badge.layer().setBackgroundColor_(_color("#E8453C").CGColor())
                num = _label(_attr(badge_text(t.unread), 10 * s, _color("#ffffff"), bold=True, para=_centered()))
                nh = num.fittingSize().height
                num.setFrame_(_rect(0, (bd.h - nh) / 2, bd.w, nh))
                badge.addSubview_(num)
                pill.addSubview_(badge)
            self.tab_holder.addSubview_(pill)
            self._tab_pills.append((pill, t))

        top = view.header_h
        self.edit_label.setHidden_(not edit_mode)
        if edit_mode:
            eh = self.edit_label.cell().cellSizeForBounds_(_rect(0, 0, w - 16, 1e6)).height
            self.edit_label.setFrame_(_rect(8, top, w - 16, eh))
            top += eh + 2
        clip_h = max(0, h - top - 6)
        self.clip.setFrame_(_rect(8, top, w - 16, clip_h))
        self._fade_top(w - 16, clip_h, 14 * s)
        self.text.setAttributedStringValue_(self._lines_string(view.lines, s))
        size = self.text.cell().cellSizeForBounds_(_rect(0, 0, w - 16, 1e6))
        th = size.height
        self.text.setFrame_(_rect(0, clip_h - th, w - 16, th))  # newest at the bottom; old lines clip at the top
        self._apply_bg(view, opacity)
        self.chat.setHidden_(False)

    def _fade_top(self, w, h, fade):
        """Old lines fade out under the tab row instead of being cut through the middle."""
        mask = self.clip.layer().mask()
        if mask is None:
            mask = Quartz.CAGradientLayer.layer()
            clear = AppKit.NSColor.clearColor().CGColor()
            solid = AppKit.NSColor.blackColor().CGColor()
            mask.setColors_([clear, solid])
            self.clip.layer().setMask_(mask)
        mask.setFrame_(_rect(0, 0, w, h))
        stop = min(1.0, fade / h) if h > 0 else 1.0
        # the clip view is flipped, so its layer's y = 0 is the top edge
        mask.setStartPoint_(Foundation.NSMakePoint(0.5, 0.0))
        mask.setEndPoint_(Foundation.NSMakePoint(0.5, stop))

    def _apply_bg(self, view, opacity):
        """Roblox-style: a dark see-through background that fades out when the chat goes quiet."""
        k = max(0.0, min(1.0, view.bg))
        self.chat.layer().setBackgroundColor_(_color((25 / 255, 27 / 255, 29 / 255), PANEL_BG_ALPHA * opacity * k).CGColor())
        for pill, t in self._tab_pills:
            a = (0.34 if t.selected else 0.14) * k
            pill.layer().setBackgroundColor_(_color((1.0, 1.0, 1.0), a).CGColor())

    @staticmethod
    def _lines_string(lines, scale=1.0):
        para = AppKit.NSMutableParagraphStyle.alloc().init()
        para.setParagraphSpacing_(3.0)
        size = PANEL_FONT * scale
        s = AppKit.NSMutableAttributedString.alloc().init()
        grey, white = _color("#c8c8c8"), _color("#ffffff")
        for i, (tag, name, text, color) in enumerate(lines):
            if i:
                s.appendAttributedString_(_attr("\n", size, white, para=para))
            if tag:
                s.appendAttributedString_(_attr(f"[{tag}] ", size - 2, grey, shadow=True, para=para))
            s.appendAttributedString_(_attr(f"{name}:", size, _color(color), bold=True, shadow=True, para=para))
            s.appendAttributedString_(_attr(" " + text, size, white, shadow=True, para=para))
        return s

    # ---------- bubbles ----------

    def _bubble_labels(self, name, tag, text, max_w, color="#1a1a1a"):
        tmax = max(40.0, max_w - PAD - AVATAR - GAP_AV - PAD_R)
        head = AppKit.NSMutableAttributedString.alloc().init()
        head.appendAttributedString_(_attr(name, 12, _color(readable_on_light(color)), bold=True))
        head.appendAttributedString_(_attr("  " + BRAND + (f" · {tag}" if tag else ""), 10, _color(BRAND_COLOR), bold=True))
        name_l = _label(head)
        text_l = _label(_attr(text, 14, _color("#1a1a1a")), wrap=True)
        text_l.setPreferredMaxLayoutWidth_(tmax)
        ns, ts = name_l.fittingSize(), text_l.fittingSize()
        name_w = min(ns.width, tmax)
        text_w = min(ts.width, tmax)
        content_w = max(name_w, text_w)
        w = min(max_w, PAD + AVATAR + GAP_AV + content_w + PAD_R)
        content_h = ns.height + 2 + ts.height
        h = max(AVATAR, content_h) + 2 * PAD
        return name_l, text_l, (float(w), float(h)), (ns.height, ts.height, w - (PAD + AVATAR + GAP_AV + PAD_R))

    def measure_bubble(self, name, tag, text, max_w):
        _, _, size, _ = self._bubble_labels(name, tag, text, max_w)
        return size

    def create_bubble(self, name, tag, text, avatar_png, initials, color, max_w):
        name_l, text_l, (w, h), (nh, th, cw) = self._bubble_labels(name, tag, text, max_w, color)
        v = _view(_rect(0, 0, w, h))
        v.layer().setCornerRadius_(12)
        v.layer().setBackgroundColor_(_color("#ffffff", 0.92).CGColor())
        slot = _view(_rect(PAD, (h - AVATAR) / 2, AVATAR, AVATAR))
        slot.layer().setCornerRadius_(AVATAR / 2)
        _clip(slot)
        v.addSubview_(slot)
        x = PAD + AVATAR + GAP_AV
        top = (h - (nh + 2 + th)) / 2
        name_l.setFrame_(_rect(x, top, cw, nh))
        text_l.setFrame_(_rect(x, top + nh + 2, cw, th))
        v.addSubview_(name_l)
        v.addSubview_(text_l)
        handle = _BubbleHandle(v, slot, (w, h))
        self._set_initials(handle, initials, color)
        if avatar_png:
            self.set_bubble_avatar(handle, avatar_png)
        v.setHidden_(True)
        self.content.addSubview_(v)
        return handle

    def _set_initials(self, handle, initials, color):
        slot = handle.avatar_slot
        slot.layer().setBackgroundColor_(_color(color).CGColor())
        para = AppKit.NSMutableParagraphStyle.alloc().init()
        para.setAlignment_(AppKit.NSTextAlignmentCenter)
        text = AppKit.NSAttributedString.alloc().initWithString_attributes_(
            initials,
            {
                AppKit.NSFontAttributeName: _font(15, True),
                AppKit.NSForegroundColorAttributeName: _color("#ffffff"),
                AppKit.NSParagraphStyleAttributeName: para,
            },
        )
        lab = _label(text)
        ls = lab.fittingSize()
        lab.setFrame_(_rect(0, (AVATAR - ls.height) / 2, AVATAR, ls.height))
        slot.addSubview_(lab)

    def set_bubble_avatar(self, handle, png):
        img = AppKit.NSImage.alloc().initWithData_(Foundation.NSData.dataWithBytes_length_(png, len(png)))
        if img is None:
            return  # not a picture after all: keep the initials
        iv = AppKit.NSImageView.alloc().initWithFrame_(_rect(0, 0, AVATAR, AVATAR))
        iv.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        iv.setImage_(img)
        slot = handle.avatar_slot
        for sub in list(slot.subviews()):
            sub.removeFromSuperview()
        slot.layer().setBackgroundColor_(_color("#e3e3e3").CGColor())
        slot.addSubview_(iv)

    def place_bubble(self, handle, rect, alpha):
        state = (rect, self._game, alpha)
        if state == handle.last:
            return
        handle.last = state
        if rect is None or alpha <= 0:
            handle.view.setHidden_(True)
            return
        handle.view.setFrame_(self._local(rect))
        handle.view.setAlphaValue_(float(alpha))
        handle.view.setHidden_(False)

    def remove_bubble(self, handle):
        handle.view.removeFromSuperview()

    def keep_on_top(self):
        pass  # the window level does this on a Mac

    def destroy(self):
        self.panel.orderOut_(None)
        self.panel.close()
        self._shown = False

    # ---------- for the demo / checks ----------

    def window_number(self):
        return int(self.panel.windowNumber())
