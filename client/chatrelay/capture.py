"""Turns key events (only ones that happened while Roblox was in front) into chat messages.

Events fed in:
    ("slash", "/")       the key in the / position (US layout) without Shift: the key that opens Roblox
                         chat. The text is what that key types on the current layout ("/" on US/UK,
                         "-" on a German Mac), which is what lands in the chat box if it's already open.
    ("char", "a")        any other printable character
    ("enter",)           Return / Enter
    ("esc",)             Escape
    ("backspace",)       Backspace
    ("word_backspace",)  Option/Ctrl + Backspace
    ("cancel",)          anything that makes the typed text unreliable: Roblox lost focus,
                         a mouse click, a Cmd/Ctrl shortcut such as paste, arrow keys
    ("cancel", "click", x, y)  a mouse click, with its screen position (used by the overlay only)

Pressing that key opens Roblox's chat box. Everything typed after that, up to Enter, is the message.
Nothing typed outside the chat box is kept.
"""

import time

MAX_LEN = 200  # Roblox's chat limit
IDLE_RESET_SECONDS = 60  # a chat box left open this long without typing is treated as closed


class ChatCapture:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.active = False
        self.buffer = []
        self.last_key = 0.0

    def feed(self, event):
        """Returns the finished message when Enter sends one, otherwise None."""
        kind = event[0]
        now = self.clock()
        if self.active and now - self.last_key > IDLE_RESET_SECONDS:
            self._reset()
        self.last_key = now

        if not self.active:
            if kind == "slash":
                self.active = True
                self.buffer = []
            return None

        if kind == "slash":
            kind, event = "char", ("char", event[1] if len(event) > 1 else "/")
        if kind == "char":
            room = MAX_LEN - len(self.buffer)
            if room > 0:
                self.buffer.extend(list(event[1])[:room])
        elif kind == "backspace":
            if self.buffer:
                self.buffer.pop()
        elif kind == "word_backspace":
            while self.buffer and self.buffer[-1] == " ":
                self.buffer.pop()
            while self.buffer and self.buffer[-1] != " ":
                self.buffer.pop()
        elif kind == "enter":
            text = "".join(self.buffer).strip()
            self._reset()
            # "/e dance", "/w name hi" and other chat commands are not messages.
            if text and not text.startswith("/"):
                return text
        elif kind in ("esc", "cancel"):
            self._reset()
        return None

    def _reset(self):
        self.active = False
        self.buffer = []
