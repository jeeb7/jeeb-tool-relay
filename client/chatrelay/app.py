"""The Jeeb Tool Relay window."""

import base64
import collections
import json
import queue
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.request
import webbrowser
from tkinter import filedialog, messagebox, ttk

from . import keys
from . import overlay as overlay_mod
from . import profile
from .avatars import AvatarCache, relay_host
from .capture import ChatCapture
from .config import MAX_RECENT_SCENES, Config
from .net import ssl_context
from .overlay_core import COLOR_HEX, COLOR_KEYS, OverlayController, badge_text, name_color, readable_on_light
from .relay import RelayClient, RelayError
from .robloxlog import LogWatcher, RobloxState

PRESENCE_EVERY_MS = 5 * 60_000  # the relay deletes a server's threads after 30 min with no one reporting in
NOTICE = (
    "While Roblox is the window in front, this app reads what you type into Roblox chat "
    "(from pressing / until Enter) and posts it to the group's Discord with your RP name, "
    "Roblox username and avatar.\n\n"
    "It ignores everything you type in other apps, and anything in Roblox outside the chat box. "
    "Chat commands like /e and /w are never sent.\n\n"
    "Press Pause at any time to stop it."
)


NO_SCENE = "(none)"
MAX_SCENE_LEN = 24  # code points, same as the relay
MAX_CHAT_LINES = 300
FAST_POLL_SECONDS = 3  # while people are talking
SLOW_POLL_SECONDS = 10
ACTIVE_WINDOW_SECONDS = 120  # "people are talking" = a message seen or sent this recently
IDLE_POLL_SECONDS = 30  # nobody has said anything for a while
IDLE_AFTER_SECONDS = 600
SAME_MESSAGE_SECONDS = 5  # one message posted to the server and lobbies comes back as several copies
LOBBY_CODE_RE = re.compile(r"^[A-Z0-9]{4}$")
GONE_LOBBY_REASONS = ("lobby closed", "no such lobby")


# ---------- pure logic (unit-tested without a window) ----------


def clean_scene(text):
    """The scene as the relay will store it: no control characters, trimmed, at most 24 characters."""
    text = "".join(ch for ch in str(text or "") if ch.isprintable()).strip()
    if text == NO_SCENE:
        return ""
    return text[:MAX_SCENE_LEN].strip()


def update_recent_scenes(recent, scene, limit=MAX_RECENT_SCENES):
    """Newest first, no duplicates (ignoring case), at most `limit`."""
    if not scene:
        return list(recent)[:limit]
    rest = [s for s in recent if s.casefold() != scene.casefold()]
    return [scene, *rest][:limit]


def poll_interval(now, last_activity, active, since=None):
    """Seconds until the next /feed call, or None when there is nothing to follow.

    since: when we started following the current server/lobbies (monotonic seconds)."""
    if not active:
        return None
    if last_activity is not None and now - last_activity < ACTIVE_WINDOW_SECONDS:
        return FAST_POLL_SECONDS
    quiet_from = max(last_activity or 0, since if since is not None else now)
    if now - quiet_from > IDLE_AFTER_SECONDS:
        return IDLE_POLL_SECONDS
    return SLOW_POLL_SECONDS


def copy_key(msg):
    """Messages that are copies of one post (server + lobbies) share this key."""
    return (str(msg.get("userId") or ""), msg.get("text") or "", (msg.get("scene") or "").casefold())


def is_copy_of(msg, earlier):
    try:
        close = abs(float(msg.get("at") or 0) - float(earlier.get("at") or 0)) <= SAME_MESSAGE_SECONDS * 1000
    except (TypeError, ValueError):
        close = False
    return close and copy_key(msg) == copy_key(earlier)


def poll_target(state, lobbies, paused):
    """What the chat panel follows: (server job id or "", lobby codes). Nothing while paused or not in a game,
    so idle apps don't use up the relay's daily request allowance."""
    if paused or not state.in_server:
        return ("", ())
    return (state.job_id, tuple(lobbies))


def _one_line(text):
    return " ".join(str(text or "").split())


def feed_line_parts(msg):
    """(before the name, the name, after the name) of a chat-panel line, so the name can be coloured.
    msg["_also"] lists lobby codes a copy also went to."""
    name = _one_line(msg.get("name")) or "?"
    text = _one_line(msg.get("text"))
    also = "".join(f" + Lobby {c}" for c in msg.get("_also", []))
    if msg.get("channel") == "lobby":
        return f"[Lobby {msg.get('lobby') or '?'}{also}] ", name, f": {text}"
    scene = _one_line(msg.get("scene"))
    prefix = f"*[{scene}]* " if scene else ""
    return f"[Server{also}] {prefix}", name, f": {text}"


def format_feed_line(msg):
    """One chat-panel line for a /feed message."""
    return "".join(feed_line_parts(msg))


def fold_copy(original, copy):
    """Records on the shown message where a copy of the same post also went (one post sent to the
    server and lobbies comes back once per place)."""
    if copy.get("channel") == "lobby" and copy.get("lobby"):
        also = original.setdefault("_also", [])
        if copy.get("lobby") not in also and copy.get("lobby") != original.get("lobby"):
            also.append(copy.get("lobby"))
    elif copy.get("channel") != "lobby" and original.get("channel") == "lobby":
        original["_server"] = True


def is_other_scene(msg, my_scene):
    """A server message from a different scene than mine. Lobbies span servers, so they never count."""
    if msg.get("channel") == "lobby":
        return False
    theirs = (msg.get("scene") or "").casefold()
    mine = (my_scene or "").casefold()
    return bool(theirs and mine and theirs != mine)


def is_mine(msg, my_user_id):
    return bool(my_user_id) and str(msg.get("userId") or "") == str(my_user_id)


def gone_lobbies(results):
    """Lobby codes the relay said are closed or don't exist, from a /message reply's results."""
    return [k for k, v in (results or {}).items() if k != "server" and v in GONE_LOBBY_REASONS]


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = Config.load()
        self.relay = RelayClient(self.cfg.relay_url, self.cfg.app_key)
        self.capture = ChatCapture()
        self.state = RobloxState()
        self.username = ""
        self.ui_queue = queue.Queue()  # work from background threads, run on the Tk thread
        self.send_queue = queue.Queue()
        self.keys_ok = None
        self.key_stats = ""
        self.profile = {"color": "", "avatarUrl": None, "custom": False, "loaded_for": None}
        self._profile_busy = False
        self._preview_image = None  # keep a reference, or Tk frees the picture

        # Chat feed. The poller thread reads _poll_target and _last_activity; only the Tk thread writes the target.
        self.chat_msgs = collections.deque(maxlen=MAX_CHAT_LINES)
        self.chat_ids = set()
        self._shown_lobbies = None
        self._poll_target = ("", ())
        self._poll_wake = threading.Event()
        self._last_activity = None
        self._poll_since = time.monotonic()
        self._feed_error = None

        root.title("Jeeb Tool Relay")
        root.resizable(False, False)
        self._build()

        # The overlay: our own click-through window above Roblox (never touches Roblox itself).
        self.avatars = AvatarCache(
            deliver=lambda u, b: self.ui_queue.put(lambda: self._avatar_arrived(u, b)),
            extra_hosts=[relay_host(self.cfg.relay_url)],  # custom pictures are served by the relay
        )
        self.overlay = OverlayController(
            cfg=self.cfg,
            save_cfg=self.cfg.save,
            schedule=root.after,
            backend_factory=lambda: overlay_mod.make_backend(root),
            avatars=self.avatars,
            is_copy=is_copy_of,
            line_filter=lambda m: self.show_other_var.get() or not is_other_scene(m, self.cfg.scene),
            on_status=self._overlay_status,
            on_tabs=self._on_tabs,
        )
        self._sync_overlay_ui()
        self._sync_tab_buttons()
        root.protocol("WM_DELETE_WINDOW", self._quit)
        self._refresh()
        root.after(PRESENCE_EVERY_MS, self._presence_heartbeat)

        if not self.cfg.seen_notice:
            messagebox.showinfo("What this app does", NOTICE, parent=root)
            self.cfg.seen_notice = True
            self.cfg.save()

        self.key_queue = keys.start()
        self.watcher = LogWatcher(on_change=lambda s: self.ui_queue.put(lambda: self._on_state(s)))
        self.watcher.start()
        threading.Thread(target=self._sender, daemon=True).start()
        threading.Thread(target=self._poller, daemon=True).start()
        root.after(25, self._pump)
        if self.cfg.overlay_enabled:
            # Our own window is in front at launch, so creating the overlay windows can't take focus from Roblox.
            root.after(800, self._overlay_on_at_launch)

    # ---------- layout ----------

    def _build(self):
        pad = {"padx": 12, "pady": 4}
        f = ttk.Frame(self.root, padding=10)
        f.grid(sticky="nsew")

        self.roblox_label = ttk.Label(f, text="", width=56)
        self.roblox_label.grid(row=0, column=0, columnspan=3, sticky="w", **pad)

        self.rec_label = ttk.Label(f, text="", wraplength=440)
        self.rec_label.grid(row=1, column=0, columnspan=2, sticky="w", **pad)
        self.pause_btn = ttk.Button(f, text="", command=self._toggle_pause, width=10)
        self.pause_btn.grid(row=1, column=2, sticky="e", **pad)

        ttk.Separator(f).grid(row=2, column=0, columnspan=3, sticky="ew", pady=6)

        ttk.Label(f, text="RP name").grid(row=3, column=0, sticky="w", **pad)
        self.rp_var = tk.StringVar(value=self.cfg.rp_name)
        rp_entry = ttk.Entry(f, textvariable=self.rp_var, width=24)
        rp_entry.grid(row=3, column=1, sticky="w", **pad)
        rp_entry.bind("<Return>", lambda e: self._save_rp())
        ttk.Button(f, text="Save", command=self._save_rp, width=10).grid(row=3, column=2, sticky="e", **pad)

        ttk.Label(f, text="Scene").grid(row=4, column=0, sticky="w", **pad)
        self.scene_var = tk.StringVar(value=self.cfg.scene)
        self.scene_box = ttk.Combobox(f, textvariable=self.scene_var, width=22, values=self._scene_choices())
        self.scene_box.grid(row=4, column=1, sticky="w", **pad)
        self.scene_box.bind("<Return>", lambda e: self._set_scene())
        self.scene_box.bind("<<ComboboxSelected>>", lambda e: self._set_scene())
        ttk.Button(f, text="Set", command=self._set_scene, width=10).grid(row=4, column=2, sticky="e", **pad)

        ttk.Separator(f).grid(row=5, column=0, columnspan=3, sticky="ew", pady=6)

        ttk.Label(f, text="Lobbies (your messages also go here)").grid(row=6, column=0, columnspan=3, sticky="w", **pad)
        self.lobby_list = tk.Listbox(f, height=4, width=20, exportselection=False)
        self.lobby_list.grid(row=7, column=0, rowspan=3, columnspan=2, sticky="nsew", **pad)
        ttk.Button(f, text="New lobby", command=self._create_lobby, width=10).grid(row=7, column=2, sticky="e", **pad)
        ttk.Button(f, text="Copy code", command=self._copy_code, width=10).grid(row=8, column=2, sticky="e", **pad)
        ttk.Button(f, text="Leave", command=self._leave_lobby, width=10).grid(row=9, column=2, sticky="e", **pad)

        self.join_var = tk.StringVar()
        join_entry = ttk.Entry(f, textvariable=self.join_var, width=8)
        join_entry.grid(row=10, column=0, sticky="w", **pad)
        join_entry.bind("<Return>", lambda e: self._join_lobby())
        ttk.Button(f, text="Join with code", command=self._join_lobby).grid(row=10, column=1, sticky="w", **pad)

        ttk.Separator(f).grid(row=11, column=0, columnspan=3, sticky="ew", pady=6)

        # Chat tabs: All / Server / one per lobby (the same choice as the overlay panel's tabs).
        self.tab_bar = ttk.Frame(f)
        self.tab_bar.grid(row=12, column=0, columnspan=2, sticky="w", **pad)
        self.tab_var = tk.StringVar(value=self.cfg.chat_tab)
        self._tab_buttons_key = None
        self.show_other_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            f, text="Show other scenes", variable=self.show_other_var, command=self._render_chat
        ).grid(row=12, column=1, columnspan=2, sticky="e", **pad)
        chat_frame = ttk.Frame(f)
        chat_frame.grid(row=13, column=0, columnspan=3, sticky="nsew", **pad)
        base_font = tkfont.nametofont("TkDefaultFont")
        self.bold_font = base_font.copy()
        self.bold_font.configure(weight="bold")
        self.chat = tk.Text(chat_frame, height=10, width=60, wrap="word", font=base_font, state="disabled")
        scroll = ttk.Scrollbar(chat_frame, orient="vertical", command=self.chat.yview)
        self.chat.configure(yscrollcommand=scroll.set)
        self.chat.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.chat.tag_configure("other", foreground="#999")
        self.chat.tag_configure("mine", font=self.bold_font)
        self._name_tags = set()

        self._build_overlay_ui(f, row=14, pad=pad)

        ttk.Separator(f).grid(row=18, column=0, columnspan=3, sticky="ew", pady=6)
        self.last_label = ttk.Label(f, text="", width=56, wraplength=440)
        self.last_label.grid(row=19, column=0, columnspan=3, sticky="w", **pad)

        ttk.Separator(f).grid(row=20, column=0, columnspan=3, sticky="ew", pady=6)
        self.discord_label = ttk.Label(f, text="Discord: not linked", wraplength=330)
        self.discord_label.grid(row=21, column=0, columnspan=2, sticky="w", **pad)
        self.link_btn = ttk.Button(f, text="Link Discord", command=self._link_discord, width=12)
        self.link_btn.grid(row=21, column=2, sticky="e", **pad)

        self._build_profile_ui(f, row=22, pad=pad)

    def _build_profile_ui(self, f, row, pad):
        """Name colour and picture (saved on the relay, shown in Discord, the app and the overlay)."""
        ttk.Separator(f).grid(row=row, column=0, columnspan=3, sticky="ew", pady=6)
        colour_row = ttk.Frame(f)
        colour_row.grid(row=row + 1, column=0, columnspan=3, sticky="w", **pad)
        ttk.Label(colour_row, text="Name colour").grid(row=0, column=0, padx=(0, 8))
        self.swatches = {}
        for i, key in enumerate(COLOR_KEYS):
            c = tk.Canvas(colour_row, width=22, height=22, highlightthickness=0, bd=0, cursor="hand2", takefocus=0)
            c.create_rectangle(3, 3, 20, 20, fill=COLOR_HEX[key], outline="#888888", width=1, tags=("box",))
            c.bind("<Button-1>", lambda e, k=key: self._pick_color(k))
            c.grid(row=0, column=1 + i, padx=1)
            self.swatches[key] = c
        ttk.Button(colour_row, text="Default", command=lambda: self._pick_color(""), width=8).grid(
            row=0, column=1 + len(COLOR_KEYS), padx=(8, 0)
        )

        pic_row = ttk.Frame(f)
        pic_row.grid(row=row + 2, column=0, columnspan=3, sticky="w", **pad)
        self._blank_picture = tk.PhotoImage(width=48, height=48)
        self.picture_label = tk.Label(pic_row, image=self._blank_picture, width=48, height=48, bd=0, takefocus=0)
        self.picture_label.grid(row=0, column=0, rowspan=2, padx=(0, 8))
        self.set_picture_btn = ttk.Button(pic_row, text="Set picture…", command=self._set_picture, width=13)
        self.set_picture_btn.grid(row=0, column=1, padx=(0, 4), sticky="w")
        self.roblox_picture_btn = ttk.Button(pic_row, text="Use Roblox picture", command=self._use_roblox_picture, width=17)
        self.roblox_picture_btn.grid(row=0, column=2, sticky="w")
        self.profile_label = ttk.Label(pic_row, text=profile.COLOR_NOTE, foreground="#666", wraplength=360)
        self.profile_label.grid(row=1, column=1, columnspan=2, sticky="w", pady=(2, 0))
        self._show_swatch_choice()

    def _build_overlay_ui(self, f, row, pad):
        """Overlay controls. The overlay itself never takes clicks, so it is adjusted from here."""
        ttk.Separator(f).grid(row=row, column=0, columnspan=3, sticky="ew", pady=6)
        bar = ttk.Frame(f)
        bar.grid(row=row + 1, column=0, columnspan=3, sticky="w", **pad)
        self.overlay_btn = ttk.Button(bar, text="Show overlay", command=self._toggle_overlay, width=13)
        self.overlay_btn.grid(row=0, column=0, padx=(0, 8))
        self.overlay_panel_var = tk.BooleanVar(value=self.cfg.overlay_panel)
        ttk.Checkbutton(
            bar, text="Chat panel", variable=self.overlay_panel_var,
            command=lambda: self.overlay.set_panel_on(self.overlay_panel_var.get()),
        ).grid(row=0, column=1, padx=4)
        self.overlay_bubbles_var = tk.BooleanVar(value=self.cfg.overlay_bubbles)
        ttk.Checkbutton(
            bar, text="Bubbles", variable=self.overlay_bubbles_var,
            command=lambda: self.overlay.set_bubbles_on(self.overlay_bubbles_var.get()),
        ).grid(row=0, column=2, padx=4)
        self.overlay_edit_btn = ttk.Button(bar, text="Adjust panel", command=self._toggle_overlay_edit, width=12)
        self.overlay_edit_btn.grid(row=0, column=3, padx=(8, 0))

        self.overlay_label = ttk.Label(
            f, text="Overlay: off (a separate window over Roblox; it never touches the game)",
            foreground="#666", wraplength=440,
        )
        self.overlay_label.grid(row=row + 2, column=0, columnspan=3, sticky="w", **pad)

        holder = ttk.Frame(f)
        holder.grid(row=row + 3, column=0, columnspan=3, sticky="w", **pad)
        adj = ttk.Frame(holder)
        self.overlay_adjust = adj
        adj.grid(row=0, column=0, sticky="w", pady=(0, 4))
        ttk.Label(
            holder,
            text="The chat panel covers Roblox's own chat, including Roblox safety and moderation messages: "
            "untick Chat panel to read them. The overlay also shows up in streams and screen shares.",
            foreground="#666", wraplength=440,
        ).grid(row=1, column=0, sticky="w")
        buttons = [
            ("◀", lambda: self.overlay.nudge(-1, 0)),
            ("▶", lambda: self.overlay.nudge(1, 0)),
            ("▲", lambda: self.overlay.nudge(0, -1)),
            ("▼", lambda: self.overlay.nudge(0, 1)),
            ("Wider", lambda: self.overlay.grow(1, 0)),
            ("Narrower", lambda: self.overlay.grow(-1, 0)),
            ("Taller", lambda: self.overlay.grow(0, 1)),
            ("Shorter", lambda: self.overlay.grow(0, -1)),
            ("Reset", lambda: self.overlay.reset_region()),
        ]
        for i, (text, cmd) in enumerate(buttons):
            ttk.Button(adj, text=text, command=cmd, width=3 if len(text) == 1 else 8).grid(row=0, column=i, padx=1)
        adj.grid_remove()

    def _refresh(self):
        s = self.state
        self._maybe_presence()
        who = self.username or (f"user {s.user_id}" if s.user_id else "")
        if not s.user_id and not s.in_server:
            text = "Waiting for Roblox… (join a game)"
        elif s.in_server:
            text = f"Playing as {who} · server {s.job_id[:8]}"
        else:
            text = f"{who} · not in a server"
        if self.cfg.scene:
            text += f" · scene {self.cfg.scene}"
        self.roblox_label.config(text=text)

        if self.keys_ok is False:
            self.rec_label.config(text="⚠ Can't read keys — see the message", foreground="#b00")
        elif self.cfg.paused:
            self.rec_label.config(text="○ Paused — nothing is being read", foreground="#666")
        elif self.keys_ok is None:
            self.rec_label.config(text="… Starting keyboard listener", foreground="#666")
        else:
            extra = f" · {self.key_stats}" if self.key_stats else ""
            self.rec_label.config(text="● Reading Roblox chat" + extra, foreground="#0a7a2f")
        self.pause_btn.config(text="Resume" if self.cfg.paused else "Pause")

        # Rebuilding the list clears its selection, so only do it when the lobbies really changed.
        if self._shown_lobbies != self.cfg.lobbies:
            selected = self._selected_lobby()
            self.lobby_list.delete(0, tk.END)
            for code in self.cfg.lobbies:
                self.lobby_list.insert(tk.END, code)
            if selected in self.cfg.lobbies:
                self.lobby_list.selection_set(self.cfg.lobbies.index(selected))
            self._shown_lobbies = list(self.cfg.lobbies)
            self.overlay.set_lobbies(self.cfg.lobbies)  # one chat tab per lobby
            self._sync_tab_buttons()

        target = poll_target(s, self.cfg.lobbies, self.cfg.paused)
        if target != self._poll_target:
            self._poll_target = target
            self._poll_since = time.monotonic()
            self._poll_wake.set()
            if target == ("", ()) and self.chat_msgs:
                # Left the game or paused: don't keep showing the old server's chat.
                self.chat_msgs.clear()
                self.chat_ids.clear()
                self._render_chat()
                self.overlay.reset()

    def _status(self, text, error=False):
        self.last_label.config(text=text, foreground="#b00" if error else "")

    # ---------- overlay ----------

    def _overlay_status(self, text, error=False):
        self.overlay_label.config(text=text, foreground="#b00" if error else "#666")
        if error:
            self._status(text, error=True)
        self._sync_overlay_ui()

    def _sync_overlay_ui(self):
        ov = getattr(self, "overlay", None)
        on = bool(ov and ov.enabled)
        editing = bool(ov and ov.edit_mode)
        self.overlay_btn.config(text="Hide overlay" if on else "Show overlay")
        self.overlay_edit_btn.config(text="Done" if editing else "Adjust panel")
        if editing:
            self.overlay_adjust.grid()
        else:
            self.overlay_adjust.grid_remove()

    def _toggle_overlay(self):
        self.overlay.set_enabled(not self.overlay.enabled)
        self._sync_overlay_ui()

    def _overlay_on_at_launch(self):
        if not self.cfg.overlay_enabled or self.overlay.enabled:
            return
        if not overlay_mod.app_in_front():
            # Windows: creating the overlay windows while Roblox is in front could take focus from it.
            # Wait until this window is in front again (or the player clicks Show overlay).
            self.overlay_label.config(text="Overlay: starts when this window is in front", foreground="#666")
            self.root.after(1000, self._overlay_on_at_launch)
            return
        self.overlay.set_enabled(True)
        self._sync_overlay_ui()

    def _toggle_overlay_edit(self):
        if self.overlay.edit_mode:
            self.overlay.set_edit(False)
        else:
            if not self.overlay.enabled and not self.overlay.set_enabled(True):
                self._sync_overlay_ui()
                return
            self.overlay.set_edit(True)
        self._sync_overlay_ui()

    def _quit(self):
        try:
            self.overlay.shutdown()
        except Exception:
            pass
        self.root.destroy()

    # ---------- events ----------

    def _pump(self):
        try:
            while True:
                try:
                    job = self.ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    job()
                except Exception as e:  # one bad update must not stop the app
                    print("ui update failed:", repr(e), file=sys.stderr)
            while True:
                try:
                    ev = self.key_queue.get_nowait()
                except queue.Empty:
                    break
                except (EOFError, OSError):
                    break
                try:
                    self._on_key(ev)
                except Exception as e:
                    print("key handling failed:", repr(e), file=sys.stderr)
        finally:
            self.root.after(25, self._pump)

    def _on_key(self, ev):
        if ev[0] == "ready":
            self.keys_ok = True
            self._refresh()
            return
        if ev[0] == "stats":
            _, seen, ignored, reason = ev
            self.key_stats = f"{seen} Roblox keys seen" + (f" · {ignored} ignored ({reason})" if ignored else "")
            self._refresh()
            return
        if ev[0] == "error":
            self.keys_ok = False
            self._refresh()
            self._permission_help()
            return
        if self.cfg.paused:
            self.overlay.set_typing(False)
            return
        text = self.capture.feed(ev)
        # The overlay's chat panel steps aside while the Roblox chat box is open (opened with "/" or by
        # a click on the panel's spot; a click elsewhere, Enter or Esc closes it).
        self.overlay.on_key(ev)
        if text:
            self._queue_send(text)

    def _on_state(self, s):
        new_user = s.user_id and s.user_id != self.state.user_id
        self.state = s
        self._refresh()
        if new_user:
            self._run_bg(lambda: _lookup_username(s.user_id), self._got_username)
            uid = s.user_id
            self._run_bg(lambda: self.relay.link_status(user_id=uid), self._got_link_status)
            self._load_profile(uid)

    def _got_username(self, name):
        self.username = name or ""
        self._refresh()

    def _permission_help(self):
        if sys.platform == "darwin":
            msg = (
                "macOS needs to allow this app to read the keyboard.\n\n"
                "Open System Settings → Privacy & Security → Input Monitoring, "
                "turn on Jeeb Tool Relay (or Terminal/Python if you started it from there), "
                "then quit and reopen the app."
            )
        else:
            msg = "The keyboard listener could not start. Try running the app again."
        messagebox.showwarning("Keyboard access needed", msg, parent=self.root)

    def _toggle_pause(self):
        self.cfg.paused = not self.cfg.paused
        self.capture.feed(("cancel",))
        self.overlay.set_typing(False)
        self.cfg.save()
        self._refresh()

    def _scene_choices(self):
        return [*self.cfg.recent_scenes, NO_SCENE]

    def _set_scene(self):
        scene = clean_scene(self.scene_var.get())
        self.cfg.scene = scene
        self.cfg.recent_scenes = update_recent_scenes(self.cfg.recent_scenes, scene)
        self.cfg.save()
        self.scene_var.set(scene)
        self.scene_box.config(values=self._scene_choices())
        self._refresh()
        self._render_chat()  # greying depends on my scene (also refreshes the overlay panel)
        self._status(f"Scene set: {scene}" if scene else "Scene cleared.")

    def _save_rp(self):
        self.cfg.rp_name = self.rp_var.get().strip()[:32]
        self.rp_var.set(self.cfg.rp_name)
        self.cfg.save()
        self._status(f"RP name saved: {self.cfg.rp_name or '(none, your username is used)'}")

    # ---------- sending ----------

    def _queue_send(self, text):
        s = self.state
        if not s.user_id or not s.in_server:
            self._status(f"Not sent (you're not in a Roblox server): {text}", error=True)
            return
        self.send_queue.put(
            dict(
                user_id=s.user_id,
                rp_name=self.cfg.rp_name,
                job_id=s.job_id,
                place_id=s.place_id,
                universe_id=s.universe_id,
                text=text,
                lobbies=list(self.cfg.lobbies),
                scene=self.cfg.scene,
            )
        )

    def _sender(self):
        while True:
            msg = self.send_queue.get()
            try:
                res = self.relay.send_message(**msg)
                results = res.get("results")
                results = results if isinstance(results, dict) else {}
                gone = gone_lobbies(results)
                bad = [k for k, v in results.items() if v is not True and k != "server" and k not in gone]
                ok = bool(res.get("ok"))
                went = [k for k, v in results.items() if v is True and k != "server"]
                if ok:
                    note = f"Sent: {msg['text']}"
                else:
                    note = f"Not sent to the server thread ({results.get('server', 'relay error')}): {msg['text']}"
                    if went:
                        note += f"  (it did reach lobby {', '.join(went)})"
                if bad:
                    note += f"  (lobby problem: {', '.join(f'{k}: {results[k]}' for k in bad)})"
                if ok or went:
                    self._last_activity = time.monotonic()
                    self._poll_wake.set()  # show it in the chat panel soon
                self.ui_queue.put(lambda n=note, ok=ok: self._status(n, error=not ok))
                if gone:
                    self.ui_queue.put(lambda g=gone: self._drop_lobbies(g))
            except RelayError as e:
                self.ui_queue.put(lambda e=e, t=msg["text"]: self._status(f"Not sent ({e}): {t}", error=True))
            except Exception as e:  # never let one bad reply stop all future sending
                self.ui_queue.put(lambda e=e, t=msg["text"]: self._status(f"Not sent (unexpected error: {e}): {t}", error=True))

    # ---------- lobbies ----------

    def _create_lobby(self):
        if not self.state.user_id:
            self._status("Open Roblox and join a game first, so we know who you are.", error=True)
            return
        self._status("Creating lobby…")
        uid, rp = self.state.user_id, self.cfg.rp_name
        self._run_bg(lambda: self.relay.create_lobby(user_id=uid, rp_name=rp), self._lobby_created)

    def _lobby_created(self, code):
        if isinstance(code, Exception):
            self._status(f"Couldn't create lobby: {code}", error=True)
            return
        self._add_lobby(code)
        self._copy(code)
        self._status(f"Lobby {code} created and copied — send the code to your friends.")

    def _join_lobby(self):
        code = self.join_var.get().strip().upper()
        if not LOBBY_CODE_RE.match(code):
            self._status("Lobby codes are 4 letters/numbers.", error=True)
            return
        self._status(f"Checking {code}…")
        self._run_bg(lambda: self.relay.lobby_exists(code), lambda ok: self._joined(code, ok))

    def _joined(self, code, ok):
        if isinstance(ok, Exception):
            self._status(f"Couldn't check lobby: {ok}", error=True)
        elif not ok:
            self._status(f"No lobby with code {code}.", error=True)
        else:
            self.join_var.set("")
            self._add_lobby(code)
            self._status(f"Joined lobby {code}.")

    def _drop_lobbies(self, codes):
        codes = [c for c in codes if c in self.cfg.lobbies]
        if not codes:
            return
        self.cfg.lobbies = [c for c in self.cfg.lobbies if c not in codes]
        self.cfg.save()
        self._refresh()
        self._status(f"Lobby {', '.join(codes)} is closed or gone, so it was removed from your list.", error=True)

    def _add_lobby(self, code):
        if code not in self.cfg.lobbies:
            self.cfg.lobbies.append(code)
            self.cfg.lobbies = self.cfg.lobbies[-3:]
            self.cfg.save()
        self._refresh()

    def _selected_lobby(self):
        sel = self.lobby_list.curselection()
        if not sel:
            return None
        code = self.lobby_list.get(sel[0])
        return code if code in self.cfg.lobbies else None

    def _leave_lobby(self):
        code = self._selected_lobby()
        if not code:
            self._status("Select a lobby first.", error=True)
            return
        self.cfg.lobbies.remove(code)
        self.cfg.save()
        self._refresh()
        self._status(f"Left lobby {code}.")

    def _copy_code(self):
        code = self._selected_lobby()
        if not code:
            self._status("Select a lobby first.", error=True)
            return
        self._copy(code)
        self._status(f"Copied {code}.")

    def _copy(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    # ---------- Discord linking ----------

    def _got_link_status(self, result):
        if isinstance(result, Exception):
            return  # not important enough to show an error; the button still works
        linked, name, communities, checked_in = result
        if linked:
            was_waiting = getattr(self, "_link_wait_until", 0)
            self._link_wait_until = 0
            where = ", ".join(communities[:3]) + (" …" if len(communities) > 3 else "")
            self.discord_label.config(
                text=f"Discord: linked as {name}"
                + (f" · checked in to {checked_in}" if checked_in else (f" · /checkin in {where} for server threads" if where else " · none of your servers use Jeeb Tool Relay yet")),
                foreground="#0a7a2f",
            )
            self.link_btn.config(text="Re-link")
            if not getattr(self, "_linked", False) or was_waiting:
                self._linked = True
                self._presence_sent = None  # send where we are now, so threads appear straight away
                self._maybe_presence()

    def _presence_heartbeat(self):
        """Every few minutes, tells the relay we're still in this Roblox server, so its thread isn't cleaned up."""
        try:
            if self.state.in_server:
                self._presence_sent = None
                self._maybe_presence()
        finally:
            self.root.after(PRESENCE_EVERY_MS, self._presence_heartbeat)

    def _maybe_presence(self):
        """When linked, tells the relay which Roblox server and lobbies we're in (once per change)."""
        s = self.state
        if not getattr(self, "_linked", False) or not s.user_id:
            return
        key = (s.user_id, s.job_id if s.in_server else "", tuple(self.cfg.lobbies))
        if key == getattr(self, "_presence_sent", None):
            return
        self._presence_sent = key
        uid, job, lobbies = key
        place, universe = s.place_id or "", s.universe_id or ""

        def done(result):
            if isinstance(result, Exception):
                self._presence_sent = None  # try again on the next change
        self._run_bg(
            lambda: self.relay.presence(user_id=uid, job_id=job, place_id=place, universe_id=universe, lobbies=list(lobbies)),
            done,
        )

    def _link_discord(self):
        if not self.state.user_id:
            self._status("Open Roblox and join a game first, so we know which Roblox account to link.", error=True)
            return
        uid = self.state.user_id
        self.link_btn.config(state="disabled")
        self._run_bg(lambda: self.relay.link_start(user_id=uid), lambda r: self._link_code_ready(uid, r))

    def _link_code_ready(self, uid, result):
        self.link_btn.config(state="normal")
        if isinstance(result, Exception):
            self._status(f"Couldn't get a link code: {result}", error=True)
            return
        code, seconds, url = result
        self._copy(f"/link {code}")
        if url:
            webbrowser.open(url)
            self.discord_label.config(
                text=f"Log in with Discord in your browser. (Or type  /link {code}  in a server with the bot.)", foreground=""
            )
            self._status("Finish in your browser: click Authorize on the Discord page.")
        else:
            self.discord_label.config(
                text=f"In Discord, type  /link {code}  (copied). Expires in {seconds // 60} min.", foreground=""
            )
            self._status("Paste the copied /link command into any channel of the Discord server.")
        # Check every few seconds until the link shows up or the code expires.
        self._link_wait_until = time.monotonic() + seconds
        self.root.after(3000, lambda: self._poll_link(uid))

    def _poll_link(self, uid):
        if time.monotonic() > getattr(self, "_link_wait_until", 0) or uid != self.state.user_id:
            return
        self._run_bg(lambda: self.relay.link_status(user_id=uid), self._got_link_status)
        self.root.after(3000, lambda: self._poll_link(uid))

    # ---------- chat feed ----------

    def _poller(self):
        """Background thread: follows /feed for the current server and lobbies."""
        cursor, cursor_target = None, None
        while True:
            self._poll_wake.clear()
            target = self._poll_target
            job_id, lobbies = target
            wait = poll_interval(time.monotonic(), self._last_activity, bool(job_id or lobbies), self._poll_since)
            if wait is None:
                self._poll_wake.wait(60)
                continue
            reset = target != cursor_target
            if reset:
                cursor, cursor_target = None, target
            try:
                res = self.relay.feed(job_id=job_id, lobbies=list(lobbies), after=cursor)
            except Exception as e:  # RelayError, or a reply we didn't expect
                self.ui_queue.put(lambda e=e: self._feed_failed(e))
                cursor_target = None if reset else cursor_target  # retry the fresh load next time
                self._poll_wake.wait(wait)
                continue
            if self._poll_target != target:
                continue  # server or lobbies changed while we waited; start again for the new ones
            msgs = res["messages"]
            if msgs and not reset:  # the first load is old history; anything after it is new
                self._last_activity = time.monotonic()
            new_cursor = res.get("cursor")
            if isinstance(new_cursor, int):
                cursor = new_cursor
            self.ui_queue.put(lambda m=msgs, r=reset: self._show_feed(m, r))
            self._poll_wake.wait(poll_interval(time.monotonic(), self._last_activity, True, self._poll_since))

    def _feed_failed(self, err):
        text = f"Chat feed: {err}"
        if text != self._feed_error:
            self._feed_error = text
            self._status(text, error=True)

    def _show_feed(self, msgs, reset):
        self._feed_error = None
        if reset:
            self.chat_msgs.clear()
            self.chat_ids.clear()
            self._render_chat()
        new = []
        for m in msgs:
            if m.get("id") in self.chat_ids:
                continue
            if len(self.chat_ids) > 5000:
                self.chat_ids = {o.get("id") for o in self.chat_msgs}
            self.chat_ids.add(m.get("id"))
            # The same post sent to the server and to lobbies comes back once per channel: show it once.
            recent = list(self.chat_msgs)[-20:]
            original = next((o for o in reversed(recent) if is_copy_of(m, o)), None)
            if original is not None:
                fold_copy(original, m)
                continue
            self.chat_msgs.append(m)
            new.append(m)
        if new:
            self._append_chat(new)
        # Not from _append_chat: _render_chat replays everything through it, which would re-bubble history.
        if reset:
            self.overlay.load_history(list(self.chat_msgs))
        else:
            self.overlay.on_new(new)

    def _chat_line(self, m):
        """The line as (text, tags) pieces, or None when hidden by the chat tab or "Show other scenes"."""
        if not self.overlay.tabs.shows(m):
            return None
        other = is_other_scene(m, self.cfg.scene)
        if other and not self.show_other_var.get():
            return None
        tags = []
        if other:
            tags.append("other")
        if is_mine(m, self.state.user_id):
            tags.append("mine")
        before, name, after = feed_line_parts(m)
        return [(before, tuple(tags)), (name, (*tags, self._name_tag(name_color(m)))), (after, tuple(tags))]

    def _name_tag(self, hex_color):
        tag = "name" + hex_color.lstrip("#")
        if tag not in self._name_tags:
            self._name_tags.add(tag)
            self.chat.tag_configure(tag, foreground=readable_on_light(hex_color))
        return tag

    def _append_chat(self, msgs):
        at_bottom = self.chat.yview()[1] >= 0.999
        self.chat.configure(state="normal")
        for m in msgs:
            pieces = self._chat_line(m)
            if pieces:
                if self.chat.index("end-1c") != "1.0":
                    self.chat.insert("end", "\n")
                for text, tags in pieces:
                    self.chat.insert("end", text, tags)
        lines = int(self.chat.index("end-1c").split(".")[0])
        if lines > MAX_CHAT_LINES:
            self.chat.delete("1.0", f"{lines - MAX_CHAT_LINES + 1}.0")
        self.chat.configure(state="disabled")
        if at_bottom:
            self.chat.see("end")

    def _render_chat(self):
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self._append_chat(list(self.chat_msgs))
        self.chat.see("end")
        self.overlay.refresh_panel(list(self.chat_msgs))

    # ---------- chat tabs ----------

    def _on_tabs(self, selection_changed):
        """The overlay's tab state changed (a click on a tab pill, new unread messages, a lobby gone)."""
        self._sync_tab_buttons()
        if selection_changed:
            self._render_chat()

    def _sync_tab_buttons(self):
        ov = getattr(self, "overlay", None)
        if ov is None:
            return
        items = ov.tabs.items()
        self.tab_var.set(ov.tabs.selected)
        key = tuple(items)
        if key == self._tab_buttons_key:
            return
        self._tab_buttons_key = key
        for w in self.tab_bar.winfo_children():
            w.destroy()
        ttk.Label(self.tab_bar, text="Chat").grid(row=0, column=0, padx=(0, 6))
        for i, (tab, label, unread, _sel) in enumerate(items):
            text = f"{label} ({badge_text(unread)})" if unread else label
            ttk.Radiobutton(
                self.tab_bar, text=text, value=tab, variable=self.tab_var, style="Toolbutton",
                command=lambda t=tab: self._pick_tab(t),
            ).grid(row=0, column=1 + i, padx=1)

    def _pick_tab(self, tab):
        if not self.overlay.select_tab(tab):
            self._sync_tab_buttons()

    # ---------- profile: name colour and picture ----------

    def _load_profile(self, uid):
        self._run_bg(lambda: self.relay.get_profile(user_id=uid), lambda r: self._got_profile(uid, r))

    def _got_profile(self, uid, result):
        if uid != self.state.user_id:
            return
        if isinstance(result, Exception):
            self._profile_status(f"Couldn't load your profile: {result}", error=True)
            return
        self.profile.update(result, loaded_for=uid)
        self._show_swatch_choice()
        self._show_profile_picture()

    def _profile_status(self, text, error=False):
        self.profile_label.config(text=text, foreground="#b00" if error else "#666")

    def _profile_user(self, action):
        uid = self.state.user_id
        if not uid:
            self._profile_status(f"Open Roblox and join a game first, so we know whose {action} to change.", error=True)
            return None
        if self._profile_busy:
            self._profile_status("One moment, still saving…")
            return None
        return uid

    def _show_swatch_choice(self):
        chosen = self.profile.get("color") or ""
        for key, c in self.swatches.items():
            on = key == chosen
            c.itemconfigure("box", outline="#111111" if on else "#888888", width=3 if on else 1)

    def _pick_color(self, key):
        uid = self._profile_user("colour")
        if uid is None:
            return
        self._profile_busy = True
        self._profile_status("Saving colour…")
        self._run_bg(lambda: self.relay.set_color(user_id=uid, color=key), lambda r: self._color_saved(key, r))

    def _color_saved(self, key, result):
        self._profile_busy = False
        if isinstance(result, Exception):
            self._profile_status(profile.friendly_error(result, "Saving the colour"), error=True)
            return
        saved = result.get("color") if isinstance(result.get("color"), str) else key
        self.profile["color"] = saved
        self._show_swatch_choice()
        if saved:
            self._profile_status(f"Colour saved: {profile.color_label(saved)}. {profile.COLOR_NOTE}")
        else:
            self._profile_status("Colour saved: Roblox's default colour for your username.")

    def _set_picture(self):
        uid = self._profile_user("picture")
        if uid is None:
            return
        if not profile.pillow_available():
            messagebox.showinfo("Set picture", profile.NO_PILLOW, parent=self.root)
            return
        path = filedialog.askopenfilename(parent=self.root, title="Choose a picture", filetypes=profile.PICTURE_TYPES)
        if not path:
            return
        self._profile_busy = True
        self._profile_status("Uploading picture…")

        def work():
            png = profile.prepare_avatar(path)  # PictureError: shown as it is
            return png, self.relay.upload_avatar(user_id=uid, image=png)

        self._run_bg(work, self._picture_uploaded)

    def _picture_uploaded(self, result):
        self._profile_busy = False
        if isinstance(result, profile.PictureError):
            self._profile_status(str(result), error=True)
            return
        if isinstance(result, Exception):
            self._profile_status(profile.friendly_error(result, "Uploading the picture"), error=True)
            return
        png, url = result
        self.profile.update(avatarUrl=url, custom=True)
        self._show_picture_bytes(png)
        self._profile_status(profile.PICTURE_SAVED)

    def _use_roblox_picture(self):
        uid = self._profile_user("picture")
        if uid is None:
            return
        self._profile_busy = True
        self._profile_status("Switching back to your Roblox picture…")
        self._run_bg(lambda: self.relay.delete_avatar(user_id=uid), lambda r: self._picture_cleared(uid, r))

    def _picture_cleared(self, uid, result):
        self._profile_busy = False
        if isinstance(result, Exception):
            self._profile_status(profile.friendly_error(result, "Switching back"), error=True)
            return
        self.profile.update(custom=False)
        self._profile_status("Back to your Roblox picture — Discord shows it on your next message.")
        self._load_profile(uid)  # for the Roblox picture's address

    def _show_profile_picture(self):
        url = self.profile.get("avatarUrl")
        png = self.avatars.get(url) if url else None  # None: it arrives later through _avatar_arrived
        if png:
            self._show_picture_bytes(png)

    def _avatar_arrived(self, url, png):
        self.overlay.on_avatar(url, png)
        if url and url == self.profile.get("avatarUrl"):
            self._show_picture_bytes(png)

    def _show_picture_bytes(self, png):
        try:
            img = tk.PhotoImage(master=self.root, data=base64.b64encode(png).decode("ascii"))
        except tk.TclError:
            return
        factor = max(1, round(max(img.width(), img.height()) / 48))
        if factor > 1:
            img = img.subsample(factor)
        self._preview_image = img
        self.picture_label.config(image=img)

    # ---------- helpers ----------

    def _run_bg(self, work, done):
        def runner():
            try:
                result = work()
            except Exception as e:  # shown to the user by `done`
                result = e
            self.ui_queue.put(lambda: done(result))

        threading.Thread(target=runner, daemon=True).start()


def _lookup_username(user_id):
    try:
        req = urllib.request.Request(
            f"https://users.roblox.com/v1/users/{user_id}", headers={"user-agent": "JeebToolRelay/1.0"}
        )
        with urllib.request.urlopen(req, timeout=10, context=ssl_context()) as r:
            return json.loads(r.read()).get("name", "")
    except Exception:
        return ""


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
