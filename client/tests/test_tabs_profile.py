"""Name colours, chat tabs and profile settings (no windows)."""

import io
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest import mock

try:
    import tkinter  # noqa: F401
except ImportError:
    _tk = types.ModuleType("tkinter")
    for _name in ("font", "filedialog", "messagebox", "ttk"):
        _sub = types.ModuleType("tkinter." + _name)
        setattr(_tk, _name, _sub)
        sys.modules["tkinter." + _name] = _sub
    sys.modules["tkinter"] = _tk

from chatrelay import app, avatars, config, profile, relay  # noqa: E402
from chatrelay import overlay_core as oc  # noqa: E402
from chatrelay.overlay_core import Rect  # noqa: E402

from tests import test_overlay as _to  # noqa: E402  (module alias: its tests aren't run twice)

WALL, msg = _to.WALL, _to.msg

try:
    import PIL.Image  # noqa: F401

    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


class NameColorTests(unittest.TestCase):
    """Expected values worked out by hand from Roblox's GetNameValue:
    for byte i (1-based) of n: reverse = n - i + 1, minus 1 more if n is odd; negate the byte when
    reverse % 4 >= 2; colour = NAME_COLORS[sum % 8]."""

    def test_by_hand(self):
        # "A": n=1 (odd), i=1: reverse 0 -> +65. 65 % 8 = 1 -> blue
        self.assertEqual(oc.roblox_name_color("A"), "#01A2FF")
        # "abc": n=3 (odd): reverse 2,1,0 -> -97 +98 +99 = 100; 100 % 8 = 4 -> orange
        self.assertEqual(oc.roblox_name_color("abc"), "#DA8541")
        # "Bob": reverse 2,1,0 -> -66 +111 +98 = 143; 143 % 8 = 7 -> tan
        self.assertEqual(oc.roblox_name_color("Bob"), "#D7C59A")
        # "zz": n=2 (even): reverse 2,1 -> -122 +122 = 0 -> red
        self.assertEqual(oc.roblox_name_color("zz"), "#FD2943")
        # "ba": -98 +97 = -1; floored -1 % 8 = 7 -> tan (Lua's % floors too)
        self.assertEqual(oc.roblox_name_color("ba"), "#D7C59A")
        # "abcde": n=5 (odd): reverse 4,3,2,1,0 -> +97 -98 -99 +100 +101 = 101; 101 % 8 = 5 -> yellow
        self.assertEqual(oc.roblox_name_color("abcde"), "#F5CD30")

    def test_username_from_feed_name(self):
        self.assertEqual(oc.roblox_username("Aria Stone (builder_man1)"), "builder_man1")
        self.assertEqual(oc.roblox_username("builderman"), "builderman")
        self.assertEqual(oc.roblox_username("Odd (not a username)"), "Odd (not a username)")
        self.assertEqual(oc.roblox_username("A (b) (Bob)"), "Bob")

    def test_name_color_prefers_the_players_choice(self):
        self.assertEqual(oc.name_color({"name": "Rp (Bob)", "color": "#01a2ff"}), "#01A2FF")
        self.assertEqual(oc.name_color({"name": "Rp (Bob)", "color": None}), "#D7C59A")  # Roblox's for "Bob"
        self.assertEqual(oc.name_color({"name": "Bob", "color": "red"}), "#D7C59A")  # not a hex: ignored
        self.assertEqual(oc.panel_line({"name": "Rp (Bob)", "text": "hi"})[3], "#D7C59A")

    def test_readable_on_light(self):
        self.assertEqual(oc.readable_on_light("#01A2FF"), "#01A2FF")
        dark = oc.readable_on_light("#F5CD30")
        self.assertNotEqual(dark, "#F5CD30")
        r, g, b = (int(dark[i : i + 2], 16) for i in (1, 3, 5))
        self.assertLess(0.299 * r + 0.587 * g + 0.114 * b, 0.6 * 255)
        self.assertEqual(oc.readable_on_light("nope"), "#333333")

    def test_color_keys_match_relay(self):
        self.assertEqual(oc.COLOR_HEX["red"], "#DC322F")
        self.assertEqual(oc.COLOR_HEX["gray"], "#4F545C")
        self.assertEqual(len(oc.COLOR_KEYS), 8)
        self.assertEqual(profile.color_key_for_hex("#268bd2"), "blue")
        self.assertEqual(profile.color_key_for_hex("#123456"), "")
        self.assertEqual(profile.color_key_for_hex(None), "")


class TabLogicTests(unittest.TestCase):
    def test_msg_tabs(self):
        self.assertEqual(oc.msg_tabs({"channel": "server"}), {"all", "server"})
        self.assertEqual(oc.msg_tabs({"channel": "lobby", "lobby": "AB12"}), {"all", "lobby:AB12"})
        self.assertEqual(oc.msg_tabs({"channel": "server", "_also": ["AB12"]}), {"all", "server", "lobby:AB12"})
        self.assertEqual(
            oc.msg_tabs({"channel": "lobby", "lobby": "AB12", "_also": ["CD34"], "_server": True}),
            {"all", "server", "lobby:AB12", "lobby:CD34"},
        )

    def test_ids_labels_valid(self):
        self.assertEqual(oc.tab_ids(["AB12"]), ["all", "server", "lobby:AB12"])
        self.assertEqual([oc.tab_label(t) for t in oc.tab_ids(["AB12"])], ["All", "Server", "Lobby AB12"])
        self.assertEqual(oc.valid_tab("lobby:AB12", ["AB12"]), "lobby:AB12")
        self.assertEqual(oc.valid_tab("lobby:ZZZZ", ["AB12"]), "all")
        self.assertEqual(oc.valid_tab(5, []), "all")

    def test_unread_and_select(self):
        ts = oc.TabState("server", ["AB12"])
        self.assertTrue(ts.count([{"channel": "server"}, {"channel": "lobby", "lobby": "AB12"}]))
        self.assertEqual(ts.unread, {"all": 2, "lobby:AB12": 1})  # nothing on the selected Server tab
        self.assertTrue(ts.shows({"channel": "server"}))
        self.assertFalse(ts.shows({"channel": "lobby", "lobby": "AB12"}))
        self.assertTrue(ts.select("lobby:AB12"))
        self.assertEqual(ts.unread, {"all": 2})
        self.assertFalse(ts.select("lobby:NOPE"))
        self.assertEqual(ts.selected, "lobby:AB12")
        self.assertEqual(ts.items()[2], ("lobby:AB12", "Lobby AB12", 0, True))

    def test_lobby_gone_falls_back_to_all(self):
        ts = oc.TabState("lobby:AB12", ["AB12", "CD34"])
        ts.count([{"channel": "lobby", "lobby": "CD34"}])
        self.assertFalse(ts.set_lobbies(["AB12"]))  # selection still there
        self.assertNotIn("lobby:CD34", ts.unread)
        self.assertTrue(ts.set_lobbies([]))
        self.assertEqual(ts.selected, "all")
        self.assertEqual(oc.TabState("lobby:GONE", ["AB12"]).selected, "all")

    def test_layout_fits_and_hit_testing(self):
        items = [("all", "All", 0, True), ("server", "Server", 12, False), ("lobby:AB12", "Lobby AB12", 0, False)]
        tabs, brand, header_h = oc.tab_layout(400, items, 1.0)
        self.assertEqual([t.id for t in tabs], ["all", "server", "lobby:AB12"])
        for a, b in zip(tabs, tabs[1:]):
            self.assertLessEqual(a.rect.right, b.rect.x)  # left to right, no overlap
        self.assertLessEqual(tabs[-1].rect.right, brand.x)  # the brand tag keeps its spot
        self.assertEqual({t.rect.y for t in tabs}, {oc.TAB_TOP})
        self.assertIsNotNone(tabs[1].badge)
        self.assertIsNone(tabs[0].badge)
        self.assertTrue(tabs[1].rect.contains(tabs[1].badge))
        self.assertEqual(header_h, oc.TAB_TOP + oc.TAB_H + oc.TAB_BOTTOM)
        panel = Rect(100, 200, 400, 300)
        r = tabs[2].rect
        self.assertEqual(oc.tab_at(tabs, panel, 100 + r.x + 2, 200 + r.y + 2), "lobby:AB12")
        self.assertIsNone(oc.tab_at(tabs, panel, 100 + r.x + 2, 200 + r.bottom + 5))  # below the strip
        self.assertIsNone(oc.tab_at(tabs, None, 0, 0))

    def test_layout_shortens_then_wraps(self):
        items = [("all", "All", 0, True), ("server", "Server", 0, False)] + [
            (f"lobby:{c}", f"Lobby {c}", 0, False) for c in ("AB12", "CD34", "EF56")
        ]
        tabs, _, _ = oc.tab_layout(360, items, 1.0)
        self.assertEqual([t.label for t in tabs][2:], ["AB12", "CD34", "EF56"])
        self.assertEqual(len({t.rect.y for t in tabs}), 1)
        tabs, _, header_h = oc.tab_layout(200, items, 1.0)
        self.assertGreater(len({t.rect.y for t in tabs}), 1)  # still too narrow: a second row
        self.assertGreater(header_h, oc.TAB_TOP + oc.TAB_H + oc.TAB_BOTTOM)
        tabs2, _, _ = oc.tab_layout(400, items[:3], 2.0)
        self.assertAlmostEqual(tabs2[0].rect.h, oc.TAB_H * 2)

    def test_panel_bg_fade(self):
        self.assertEqual(oc.panel_bg(0), 1.0)
        self.assertEqual(oc.panel_bg(oc.PANEL_BG_HOLD), 1.0)
        self.assertAlmostEqual(oc.panel_bg(oc.PANEL_BG_HOLD + oc.PANEL_BG_FADE / 2), 0.5)
        self.assertEqual(oc.panel_bg(oc.PANEL_BG_HOLD + oc.PANEL_BG_FADE + 1), 0.0)
        self.assertEqual(oc.panel_bg(None), 0.0)

    def test_roblox_like_constants(self):
        self.assertEqual(oc.DEFAULT_MAX_BUBBLES, 3)
        self.assertTrue(12 <= oc.HOLD <= 15)
        self.assertTrue(0.35 <= oc.PANEL_BG_ALPHA <= 0.5)
        self.assertTrue(14 <= oc.PANEL_FONT <= 15)


class ControllerTabTests(_to.ControllerTests):
    """The overlay controller with tabs (reuses ControllerTests' fixtures)."""

    def setUp(self):
        super().setUp()
        self.cfg.lobbies = ["AB12"]
        self.cfg.chat_tab = "all"
        self.tab_events = []
        self.c.on_tabs = self.tab_events.append
        self.c.tabs = oc.TabState(self.cfg.chat_tab, self.cfg.lobbies)

    def _view(self):
        return [c for c in self.be.names("set_panel") if c[1] is not None][-1][5]

    def _click_tab(self, tab_id):
        r = self.c.panel_screen
        t = next(t for t in self.c.panel_tabs if t.id == tab_id)
        self.c.on_key(("cancel", "click", r.x + t.rect.x + t.rect.w / 2, r.y + t.rect.y + t.rect.h / 2))

    def test_lines_follow_the_selected_tab(self):
        self.c.set_enabled(True)
        self.c.load_history([msg(1), msg(2, channel="lobby", lobby="AB12"), msg(3, _also=["AB12"])])
        self.c.tick()
        self.assertEqual([line[1] for line in self._view().lines], ["P1 (user1)", "P2 (user2)", "P3 (user3)"])
        self.assertEqual(self._view().lines[1][0], "Lobby AB12")  # the tag shows on All only
        self.c.select_tab("lobby:AB12")
        self.assertEqual([line[1] for line in self._view().lines], ["P2 (user2)", "P3 (user3)"])
        self.assertEqual({line[0] for line in self._view().lines}, {""})
        self.assertEqual(self.cfg.chat_tab, "lobby:AB12")
        self.assertEqual(self.tab_events[-1], True)

    def test_click_on_a_tab_switches_and_does_not_open_the_chat_box(self):
        self.c.set_enabled(True)
        self.c.tick()
        self._click_tab("server")
        self.assertEqual(self.c.tabs.selected, "server")
        self.assertFalse(self.c.chatbox.open)
        self.assertTrue(self._panel_shown())  # the panel stays: Roblox's chat box wasn't opened
        self.assertEqual(self.cfg.chat_tab, "server")
        x, y = self._panel_center()
        self.c.on_key(("cancel", "click", x, self.c.panel_screen.bottom - 5))  # the chat bar spot still works
        self.assertFalse(self._panel_shown())

    def test_tabs_not_clickable_while_the_panel_steps_aside(self):
        self.c.set_enabled(True)
        self.c.tick()
        tabs = self.c.panel_tabs
        self.c.on_key(("slash", "/"))
        self.assertEqual(self.c.panel_tabs, ())
        r = self.c.panel_screen
        t = tabs[1]
        self.c.on_key(("cancel", "click", r.x + t.rect.x + 2, r.y + t.rect.y + 2))
        self.assertEqual(self.c.tabs.selected, "all")

    def test_unread_counts(self):
        self.c.set_enabled(True)
        self.c.select_tab("server")
        self.tab_events.clear()
        self.c.on_new([msg(1, channel="lobby", lobby="AB12"), msg(2)])
        self.assertEqual(self.c.tabs.unread, {"all": 2, "lobby:AB12": 1})
        self.assertEqual(self.tab_events, [False])
        self.c.tick()
        server_tab = next(t for t in self._view().tabs if t.id == "lobby:AB12")
        self.assertEqual(server_tab.unread, 1)
        self.c.load_history([])
        self.assertEqual(self.c.tabs.unread, {})

    def test_lobby_left_falls_back_to_all(self):
        self.c.set_enabled(True)
        self.c.select_tab("lobby:AB12")
        self.c.set_lobbies([])
        self.assertEqual(self.c.tabs.selected, "all")
        self.assertEqual(self.cfg.chat_tab, "all")
        self.assertEqual(self.tab_events[-1], True)

    def test_background_fades_when_quiet(self):
        self.c.set_enabled(True)
        self.c.tick()
        self.assertEqual(self._view().bg, 1.0)
        self.clock.t += oc.PANEL_BG_HOLD + oc.PANEL_BG_FADE / 2
        delay = self.c.tick()
        self.assertTrue(0.0 < self._view().bg < 1.0)
        self.assertEqual(delay, oc.ANIM_TICK_MS)  # animating the fade
        self.clock.t += oc.PANEL_BG_FADE
        self.assertEqual(self.c.tick(), oc.IDLE_TICK_MS)
        self.assertEqual(self._view().bg, 0.0)
        self.c.on_new([msg(1, at=int((WALL - 200) * 1000))])  # even a panel-only message brings it back
        self.assertEqual(self._view().bg, 1.0)

    def test_bubble_gets_the_name_colour(self):
        seen = []
        orig = self.be.create_bubble

        def create(name, tag, text, png, initials, color, max_w):
            seen.append(color)
            return orig(name, tag, text, png, initials, color, max_w)

        self.be.create_bubble = create
        self.c.set_enabled(True)
        self.c.on_new([msg(1, color="#02B857"), msg(2, name="Rp (Bob)")])
        self.c.tick()
        self.assertEqual(seen, ["#02B857", "#D7C59A"])


class AppLineTests(unittest.TestCase):
    def test_feed_line_parts_join_to_the_line(self):
        m = {"channel": "lobby", "lobby": "AB12", "name": "Aria (Player123)", "text": "hi"}
        self.assertEqual(app.feed_line_parts(m), ("[Lobby AB12] ", "Aria (Player123)", ": hi"))
        self.assertEqual(app.format_feed_line(m), "[Lobby AB12] Aria (Player123): hi")

    def test_fold_copy(self):
        server = {"channel": "server", "lobby": None}
        app.fold_copy(server, {"channel": "lobby", "lobby": "AB12"})
        app.fold_copy(server, {"channel": "lobby", "lobby": "AB12"})
        self.assertEqual(server["_also"], ["AB12"])
        lobby = {"channel": "lobby", "lobby": "AB12"}
        app.fold_copy(lobby, {"channel": "server"})
        self.assertTrue(lobby["_server"])
        self.assertEqual(oc.msg_tabs(lobby), {"all", "server", "lobby:AB12"})


class ConfigTabTests(unittest.TestCase):
    def _load_with(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)
            with mock.patch.object(config, "config_path", return_value=path), mock.patch.object(
                config, "load_defaults", return_value={}
            ):
                return config.Config.load()

    def test_chat_tab_validated(self):
        self.assertEqual(self._load_with({}).chat_tab, "all")
        self.assertEqual(self._load_with({"lobbies": ["AB12"], "chat_tab": "lobby:AB12"}).chat_tab, "lobby:AB12")
        self.assertEqual(self._load_with({"lobbies": ["AB12"], "chat_tab": "server"}).chat_tab, "server")
        self.assertEqual(self._load_with({"lobbies": [], "chat_tab": "lobby:AB12"}).chat_tab, "all")
        self.assertEqual(self._load_with({"chat_tab": ["x"]}).chat_tab, "all")


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class RelayProfileTests(unittest.TestCase):
    def setUp(self):
        self.client = relay.RelayClient("https://relay.example/", "k")
        self.requests = []

    def _fake(self, reply):
        def urlopen(req, timeout=None, **kwargs):
            self.requests.append(req)
            return _Reply(json.dumps(reply).encode())

        return mock.patch.object(relay.urllib.request, "urlopen", urlopen)

    def test_get_profile(self):
        reply = {"color": "blue", "colorHex": "#01A2FF", "colors": {"blue": "#01A2FF"},
                 "avatarUrl": "https://relay.example/avatar/1/abc.png", "custom": True}
        with self._fake(reply):
            out = self.client.get_profile(user_id="123")
        req = self.requests[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(urllib.parse.urlsplit(req.full_url).path, "/profile")
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query), {"userId": ["123"]})
        self.assertEqual(req.get_header("X-app-key"), "k")
        self.assertEqual(out["color"], "blue")
        self.assertTrue(out["custom"])
        with self._fake({"color": None, "avatarUrl": "javascript:x", "custom": "yes"}):
            out = self.client.get_profile(user_id="123")
        self.assertEqual((out["color"], out["avatarUrl"], out["custom"]), ("", None, False))

    def test_set_color(self):
        with self._fake({"ok": True, "color": "red", "colorHex": "#FD2943"}):
            self.client.set_color(user_id="123", color="red")
        req = self.requests[0]
        self.assertEqual((req.get_method(), urllib.parse.urlsplit(req.full_url).path), ("POST", "/profile"))
        self.assertEqual(json.loads(req.data), {"userId": "123", "color": "red"})

    def test_upload_and_delete_avatar(self):
        with self._fake({"ok": True, "avatarUrl": "https://relay.example/avatar/123/0123456789abcdef.png"}):
            url = self.client.upload_avatar(user_id="123", image=b"\x89PNG....")
        req = self.requests[0]
        self.assertEqual(req.get_method(), "PUT")
        self.assertEqual(urllib.parse.urlsplit(req.full_url).path, "/profile/avatar")
        self.assertEqual(req.data, b"\x89PNG....")
        self.assertEqual(req.get_header("Content-type"), "image/png")
        self.assertEqual(req.get_header("X-app-key"), "k")
        self.assertTrue(url.endswith(".png"))
        with self._fake({"ok": True}):
            self.client.delete_avatar(user_id="123")
        self.assertEqual(self.requests[1].get_method(), "DELETE")
        self.assertIsNone(self.requests[1].data)

    def test_friendly_errors(self):
        self.assertIn("300 KB", profile.friendly_error(relay.RelayError("413 too big")))
        self.assertIn("hour", profile.friendly_error(relay.RelayError("429 slow down")))
        self.assertIn("isn't allowed", profile.friendly_error(relay.RelayError("403 blocked")))
        self.assertIn("PNG", profile.friendly_error(relay.RelayError("415 not an image")))
        self.assertIn("Can't reach relay", profile.friendly_error(relay.RelayError("Can't reach relay (x)"), "Saving"))


class RelayAvatarHostTests(unittest.TestCase):
    def test_relay_host_allowed_only_when_given(self):
        url = "https://relay.example.workers.dev/avatar/1/0123456789abcdef.png"
        self.assertFalse(avatars.safe_avatar_url(url))
        host = avatars.relay_host("https://relay.example.workers.dev/")
        self.assertEqual(host, "relay.example.workers.dev")
        self.assertTrue(avatars.safe_avatar_url(url, [host]))
        self.assertFalse(avatars.safe_avatar_url("https://evil.relay.example.workers.dev/x", [host]))
        self.assertFalse(avatars.safe_avatar_url("http://relay.example.workers.dev/x", [host]))
        self.assertIsNone(avatars.relay_host("http://relay.example/"))
        self.assertIsNone(avatars.relay_host(""))


@unittest.skipUnless(HAVE_PIL, "Pillow not installed")
class PrepareAvatarTests(unittest.TestCase):
    def _save(self, img, suffix, **kw):
        fd, path = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        img.save(path, **kw)
        self.addCleanup(os.remove, path)
        return path

    def test_crops_square_and_resizes(self):
        from PIL import Image

        img = Image.new("RGB", (300, 200), (255, 0, 0))
        for x in range(50, 250):  # the centre square is green
            for y in range(200):
                img.putpixel((x, y), (0, 200, 0))
        data = profile.prepare_avatar(self._save(img, ".jpg", quality=95))
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        out = Image.open(io.BytesIO(data))
        self.assertEqual(out.size, (128, 128))
        r, g, b, _ = out.convert("RGBA").getpixel((2, 64))
        self.assertGreater(g, r)  # the red side strips were cropped away
        self.assertLess(len(data), profile.MAX_UPLOAD)

    def test_exif_orientation_applied(self):
        from PIL import Image

        img = Image.new("RGB", (40, 20), (0, 0, 255))
        exif = Image.Exif()
        exif[0x0112] = 6  # rotate 90
        path = self._save(img, ".jpg", exif=exif.tobytes())
        self.assertEqual(Image.open(io.BytesIO(profile.prepare_avatar(path))).size, (128, 128))

    def test_first_frame_of_animation(self):
        from PIL import Image

        frames = [Image.new("RGB", (64, 64), c) for c in ((0, 0, 255), (255, 0, 0))]
        path = self._save(frames[0], ".gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
        out = Image.open(io.BytesIO(profile.prepare_avatar(path))).convert("RGB")
        r, g, b = out.getpixel((64, 64))
        self.assertGreater(b, r)

    def test_not_a_picture(self):
        fd, path = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"not a picture")
        os.close(fd)
        self.addCleanup(os.remove, path)
        with self.assertRaises(profile.PictureError):
            profile.prepare_avatar(path)
        with self.assertRaises(profile.PictureError):
            profile.prepare_avatar(path + ".missing")


class PillowMissingTests(unittest.TestCase):
    def test_friendly_message_without_pillow(self):
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None, "PIL.ImageOps": None}):
            self.assertFalse(profile.pillow_available())
            with self.assertRaises(profile.PillowMissing) as ctx:
                profile.prepare_avatar("/nowhere.png")
        self.assertIn("Pillow", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class ReadableOnDarkTest(__import__("unittest").TestCase):
    def test_purple_lightened_others_kept(self):
        from chatrelay.overlay_core import readable_on_dark
        self.assertEqual(readable_on_dark("#01A2FF"), "#01A2FF")
        self.assertEqual(readable_on_dark("#FD2943"), "#FD2943")
        p = readable_on_dark("#6B327C")
        self.assertNotEqual(p, "#6B327C")
        self.assertEqual(p, "#%02X%02X%02X" % tuple(int(v + (255 - v) * 0.45) for v in (0x6B, 0x32, 0x7C)))
        self.assertEqual(readable_on_dark("nope"), "#DDDDDD")
