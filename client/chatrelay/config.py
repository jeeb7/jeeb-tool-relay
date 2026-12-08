"""Settings saved on this computer, plus the relay address baked into the build."""

import json
import os
import sys
from dataclasses import asdict, dataclass, field

APP_NAME = "RobloxChatRelay"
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
    return os.path.join(root, APP_NAME, "config.json")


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
