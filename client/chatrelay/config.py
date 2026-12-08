"""Settings saved on this computer, plus the relay address baked into the build."""

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field

from .overlay_core import (
    DEFAULT_BUBBLES,
    DEFAULT_ENABLED,
    DEFAULT_MAX_BUBBLES,
    DEFAULT_OPACITY,
    DEFAULT_PANEL,
    DEFAULT_REGION,
    MAX_BUBBLES,
    MAX_OPACITY,
    MIN_BUBBLES,
    MIN_OPACITY,
    TAB_ALL,
    clamp_region,
    valid_tab,
)

APP_NAME = "JeebToolRelay"
OLD_APP_NAME = "RobloxChatRelay"  # the app's name before v0.3: its settings are moved over once
MAX_RECENT_SCENES = 8


def _base_dir():
    # When packaged by PyInstaller, bundled files live in sys._MEIPASS.
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def config_path():
    if sys.platform == "win32":
        root = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        root = os.path.expanduser("~/Library/Application Support")
    else:
        root = os.path.expanduser("~/.config")
    path = os.path.join(root, APP_NAME, "config.json")
    old = os.path.join(root, OLD_APP_NAME, "config.json")
    if not os.path.exists(path) and os.path.exists(old):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.copyfile(old, path)
        except OSError:
            pass
    return path


def load_defaults():
    """defaults.json is filled in once by whoever builds the app, so players never see it."""
    for path in (os.path.join(_base_dir(), "defaults.json"), os.path.join(_base_dir(), "chatrelay", "defaults.json")):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return {}


@dataclass
class Config:
    rp_name: str = ""
    lobbies: list = field(default_factory=list)
    paused: bool = False
    seen_notice: bool = False
    scene: str = ""  # the place in the game the player says they are (e.g. "Tavern"), "" for none
    recent_scenes: list = field(default_factory=list)  # newest first, at most MAX_RECENT_SCENES
    relay_url: str = ""
    app_key: str = ""
    # The on-screen overlay (a separate window above Roblox; see overlay_core.py). Off by default.
    overlay_enabled: bool = DEFAULT_ENABLED
    overlay_panel: bool = DEFAULT_PANEL
    overlay_bubbles: bool = DEFAULT_BUBBLES
    overlay_region: list = field(default_factory=lambda: list(DEFAULT_REGION))  # [x, y, w, h] of the game view
    overlay_max_bubbles: int = DEFAULT_MAX_BUBBLES
    overlay_opacity: float = DEFAULT_OPACITY
    # The chat tab shown in the overlay panel and the app: "all", "server" or "lobby:<code>".
    chat_tab: str = TAB_ALL

    @classmethod
    def load(cls):
        data = {}
        try:
            with open(config_path(), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            pass
        if not isinstance(data, dict):
            data = {}
        defaults = load_defaults()
        cfg = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        if not isinstance(cfg.scene, str):
            cfg.scene = ""
        if not isinstance(cfg.recent_scenes, list):
            cfg.recent_scenes = []
        cfg.recent_scenes = [s for s in cfg.recent_scenes if isinstance(s, str) and s][:MAX_RECENT_SCENES]
        # A hand-edited or damaged file must never stop the app from opening.
        if not isinstance(cfg.rp_name, str):
            cfg.rp_name = ""
        cfg.paused = cfg.paused is True
        cfg.seen_notice = cfg.seen_notice is True
        lobbies = cfg.lobbies if isinstance(cfg.lobbies, list) else []
        lobbies = [str(c).strip().upper() for c in lobbies if isinstance(c, str)]
        cfg.lobbies = [c for c in dict.fromkeys(lobbies) if len(c) == 4 and c.isalnum() and c.isascii()][-3:]
        cfg.chat_tab = valid_tab(cfg.chat_tab, cfg.lobbies)  # a lobby that is gone falls back to All
        cfg.overlay_enabled = cfg.overlay_enabled is True
        cfg.overlay_panel = cfg.overlay_panel is not False
        cfg.overlay_bubbles = cfg.overlay_bubbles is not False
        cfg.overlay_region = list(clamp_region(cfg.overlay_region))
        n = cfg.overlay_max_bubbles
        cfg.overlay_max_bubbles = (
            min(max(n, MIN_BUBBLES), MAX_BUBBLES) if isinstance(n, int) and not isinstance(n, bool) else DEFAULT_MAX_BUBBLES
        )
        o = cfg.overlay_opacity
        cfg.overlay_opacity = (
            min(max(float(o), MIN_OPACITY), MAX_OPACITY)
            if isinstance(o, (int, float)) and not isinstance(o, bool) and o == o
            else DEFAULT_OPACITY
        )
        if not isinstance(defaults, dict):
            defaults = {}
        # Values in defaults.json win, so a new build can move everyone to a new relay.
        cfg.relay_url = defaults.get("relay_url") or cfg.relay_url
        cfg.app_key = defaults.get("app_key") or cfg.app_key
        return cfg

    def save(self):
        path = config_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
        os.replace(tmp, path)
