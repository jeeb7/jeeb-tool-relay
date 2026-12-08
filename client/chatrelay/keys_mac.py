"""macOS key listener. Runs in its own process (see keys.py) and puts events on a queue.

Uses a listen-only Quartz event tap, which needs Input Monitoring permission
(System Settings > Privacy & Security > Input Monitoring). It can only observe keys,
never change or block them. macOS hides password fields (Secure Input) from it.

A key only counts as Roblox typing when:
  - the front normal window belongs to the Roblox player app (checked by its bundle id, not its name), and
  - the key is going to Roblox. The tap sits at the annotated session location, where macOS has already
    worked out which process gets the key (kCGEventTargetUnixProcessID). That process must be Roblox.
    If macOS leaves it at 0, the active app (NSWorkspace frontmostApplication) must be Roblox instead.
    This stops Spotlight, Raycast, Alfred and similar pop-ups that sit over Roblox from being read.

The key in the US "/" position (kVK_ANSI_Slash, a physical key) opens Roblox chat on every layout.
It is sent as ("slash", <what it typed>) so the chat box text stays right on other layouts.
"""

import os
import time

# Decisions only (which app was in front, why a key was used or ignored). Never the keys or text typed.
DEBUG_LOG = os.path.expanduser("~/Library/Logs/RobloxChatRelay/keys-debug.log")

ROBLOX_BUNDLE_ID = "com.roblox.RobloxPlayer"
KEY_RETURN, KEY_ENTER, KEY_ESC, KEY_BACKSPACE, KEY_SLASH = 36, 76, 53, 51, 44
# arrows, Home, End, Page Up/Down, forward Delete: they move the cursor, so we lose track of the text
CURSOR_KEYS = {123, 124, 125, 126, 115, 119, 116, 121, 117}
FRONT_CACHE_SECONDS = 0.3
BUNDLE_CACHE_SECONDS = 30


def run(queue):
    import AppKit
    import Quartz

    bundles = {"at": time.monotonic(), "map": {}}

    def bundle_of(pid):
        now = time.monotonic()
        if now - bundles["at"] > BUNDLE_CACHE_SECONDS:  # pids get reused, so forget old ones
            bundles["at"], bundles["map"] = now, {}
        if pid not in bundles["map"]:
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            bundles["map"][pid] = str(app.bundleIdentifier() or "") if app else ""
        return bundles["map"][pid]

    front = {"at": 0.0, "pid": None}

    def roblox_window_pid():
        """Pid of Roblox if its window is the front normal window, else None."""
        now = time.monotonic()
        if now - front["at"] > FRONT_CACHE_SECONDS:
            front["at"] = now
            pid = _front_window_pid(Quartz)
            front["pid"] = pid if pid is not None and bundle_of(pid) == ROBLOX_BUNDLE_ID else None
        return front["pid"]

    workspace = AppKit.NSWorkspace.sharedWorkspace()

    def roblox_is_active_app():
        app = workspace.frontmostApplication()
        return bool(app) and str(app.bundleIdentifier() or "") == ROBLOX_BUNDLE_ID

    stats = {"roblox": 0, "ignored": 0, "reason": "", "sent_at": 0.0, "last_line": ""}

    def debug(line):
        if line == stats["last_line"]:
            return  # only log when the decision changes
        stats["last_line"] = line
        try:
            os.makedirs(os.path.dirname(DEBUG_LOG), exist_ok=True)
            with open(DEBUG_LOG, "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + line + "\n")
        except OSError:
            pass

    def front_bundle():
        pid = _front_window_pid(Quartz)
        return bundle_of(pid) if pid is not None else "(none)"

    def is_roblox_key(event):
        """(True, "") when the key is for Roblox, else (False, reason)."""
        roblox_pid = roblox_window_pid()
        if roblox_pid is None:
            return False, f"front window is {front_bundle()}"
        target = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventTargetUnixProcessID)
        if target == 0:
            if roblox_is_active_app():
                return True, ""
            app = workspace.frontmostApplication()
            return False, f"no target pid; active app is {app.bundleIdentifier() if app else None}"
        if target == roblox_pid or bundle_of(target) == ROBLOX_BUNDLE_ID:
            return True, ""
        return False, f"key goes to {bundle_of(target) or target}"

    def count(ok, reason):
        if ok:
            stats["roblox"] += 1
        else:
            stats["ignored"] += 1
            stats["reason"] = reason
        debug("roblox key" if ok else "ignored: " + reason)
        now = time.monotonic()
        if now - stats["sent_at"] > 1.0:
            stats["sent_at"] = now
            queue.put(("stats", stats["roblox"], stats["ignored"], stats["reason"]))

    tap_ref = {}

    def callback(proxy, etype, event, refcon):
        if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            Quartz.CGEventTapEnable(tap_ref["tap"], True)
            queue.put(("cancel",))  # we may have missed keys while disabled
            return event
        if etype in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown):
            # Where the click was (global screen points, from our own listen-only tap), so the overlay
            # can tell a click on Roblox's chat bar under its panel from a click anywhere else.
            try:
                loc = Quartz.CGEventGetLocation(event)
                queue.put(("cancel", "click", float(loc.x), float(loc.y)))
            except Exception:
                queue.put(("cancel",))
            return event
        if etype != Quartz.kCGEventKeyDown:
            return event
        ok, reason = is_roblox_key(event)
        count(ok, reason)
        if not ok:
            queue.put(("cancel",))
            return event

        flags = Quartz.CGEventGetFlags(event)
        code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
        if flags & (Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskControl):
            queue.put(("cancel",))  # shortcuts like Cmd+V: we can't see what they do to the text
        elif code in (KEY_RETURN, KEY_ENTER):
            queue.put(("enter",))
        elif code == KEY_ESC:
            queue.put(("esc",))
        elif code == KEY_BACKSPACE:
            queue.put(("word_backspace",) if flags & Quartz.kCGEventFlagMaskAlternate else ("backspace",))
        elif code in CURSOR_KEYS:
            queue.put(("cancel",))
        elif code == KEY_SLASH and not flags & (Quartz.kCGEventFlagMaskShift | Quartz.kCGEventFlagMaskAlternate):
            text = _typed_text(Quartz, event)
            queue.put(("slash", text if text and text.isprintable() else "/"))
        else:
            text = _typed_text(Quartz, event)
            if text and text.isprintable():
                queue.put(("char", text))
        return event

    mask = (
        Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
        | Quartz.CGEventMaskBit(Quartz.kCGEventLeftMouseDown)
        | Quartz.CGEventMaskBit(Quartz.kCGEventRightMouseDown)
    )
    # A rebuilt app can lose its Input Monitoring permission while the switch still looks on;
    # the tap is then created but never gets a key. Ask macOS directly.
    allowed = bool(Quartz.CGPreflightListenEventAccess())
    debug(f"start: input monitoring allowed={allowed}")
    if not allowed:
        Quartz.CGRequestListenEventAccess()  # shows the system prompt / adds the app to the list
        queue.put(("error", "no-permission"))
        return
    tap = Quartz.CGEventTapCreate(
        Quartz.kCGAnnotatedSessionEventTap,  # here macOS has filled in which process gets each key
        Quartz.kCGHeadInsertEventTap,
        Quartz.kCGEventTapOptionListenOnly,
        mask,
        callback,
        None,
    )
    if tap is None:
        queue.put(("error", "no-permission"))
        return
    tap_ref["tap"] = tap
    queue.put(("ready",))
    source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
    Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), source, Quartz.kCFRunLoopCommonModes)
    Quartz.CGEventTapEnable(tap, True)
    Quartz.CFRunLoopRun()


def _typed_text(Quartz, event):
    """The characters this key press types on the current keyboard layout."""
    _, text = Quartz.CGEventKeyboardGetUnicodeString(event, 8, None, None)
    return text


def _front_window_pid(Quartz):
    """Process id of the frontmost normal (layer 0) window, or None."""
    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    for w in windows or []:
        if w.get("kCGWindowLayer", 1) != 0:
            continue  # menu bar, dock, overlays
        pid = w.get("kCGWindowOwnerPID")
        return int(pid) if pid is not None else None
    return None
