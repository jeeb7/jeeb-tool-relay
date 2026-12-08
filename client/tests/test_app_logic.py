import io
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
from unittest import mock

try:
    import tkinter  # noqa: F401
except ImportError:
    # Some Pythons (e.g. Homebrew's without python-tk) have no Tk. The logic tested here never opens
    # a window, so stand-in modules are enough to import app.py.
    _tk = types.ModuleType("tkinter")
    for _name in ("font", "filedialog", "messagebox", "ttk"):
        _sub = types.ModuleType("tkinter." + _name)
        setattr(_tk, _name, _sub)
        sys.modules["tkinter." + _name] = _sub
    sys.modules["tkinter"] = _tk

from chatrelay import app, config, relay  # noqa: E402


class CleanSceneTests(unittest.TestCase):
    def test_trims_and_strips_control_chars(self):
        self.assertEqual(app.clean_scene("  Tav\x00ern\n "), "Tavern")

    def test_none_choice_means_no_scene(self):
        self.assertEqual(app.clean_scene("(none)"), "")
        self.assertEqual(app.clean_scene(""), "")
        self.assertEqual(app.clean_scene(None), "")

    def test_max_24_code_points(self):
        self.assertEqual(app.clean_scene("é" * 30), "é" * 24)


class RecentScenesTests(unittest.TestCase):
    def test_newest_first_without_duplicates(self):
        self.assertEqual(app.update_recent_scenes(["Tavern", "Docks"], "docks"), ["docks", "Tavern"])

    def test_capped_at_eight(self):
        recent = [f"S{i}" for i in range(8)]
        out = app.update_recent_scenes(recent, "New")
        self.assertEqual(len(out), 8)
        self.assertEqual(out[0], "New")
        self.assertNotIn("S7", out)

    def test_empty_scene_leaves_list_alone(self):
        self.assertEqual(app.update_recent_scenes(["Tavern"], ""), ["Tavern"])


class PollIntervalTests(unittest.TestCase):
    def test_nothing_to_follow(self):
        self.assertIsNone(app.poll_interval(1000, 999, False))

    def test_fast_after_recent_activity(self):
        self.assertEqual(app.poll_interval(1000, 1000 - 119, True), 3)

    def test_slow_when_quiet(self):
        self.assertEqual(app.poll_interval(1000, 1000 - 121, True), 10)
        self.assertEqual(app.poll_interval(1000, None, True), 10)


class FeedLineTests(unittest.TestCase):
    def test_lobby_line(self):
        m = {"channel": "lobby", "lobby": "AB12", "name": "Aria (Player123)", "text": "hi"}
        self.assertEqual(app.format_feed_line(m), "[Lobby AB12] Aria (Player123): hi")

    def test_server_line_with_scene(self):
        m = {"channel": "server", "lobby": None, "scene": "Tavern", "name": "Bo", "text": "ale please"}
        self.assertEqual(app.format_feed_line(m), "[Server] *[Tavern]* Bo: ale please")

    def test_server_line_without_scene_and_newlines(self):
        m = {"channel": "server", "scene": None, "name": "Bo", "text": "two\nlines"}
        self.assertEqual(app.format_feed_line(m), "[Server] Bo: two lines")

    def test_other_scene(self):
        tavern = {"channel": "server", "scene": "Tavern"}
        self.assertFalse(app.is_other_scene(tavern, "tavern"))
        self.assertTrue(app.is_other_scene(tavern, "Docks"))
        self.assertFalse(app.is_other_scene(tavern, ""))  # no scene of my own: nothing is "other"
        self.assertFalse(app.is_other_scene({"channel": "server", "scene": None}, "Docks"))
        self.assertFalse(app.is_other_scene({"channel": "lobby", "scene": "Tavern"}, "Docks"))

    def test_is_mine(self):
        self.assertTrue(app.is_mine({"userId": "42"}, "42"))
        self.assertTrue(app.is_mine({"userId": 42}, "42"))
        self.assertFalse(app.is_mine({"userId": "42"}, ""))

    def test_gone_lobbies(self):
        res = {"server": True, "AB12": "lobby closed", "CD34": "no such lobby", "EF56": "slow down", "GH78": True}
        self.assertEqual(app.gone_lobbies(res), ["AB12", "CD34"])


class ConfigTests(unittest.TestCase):
    def test_scene_fields_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with mock.patch.object(config, "config_path", return_value=path), mock.patch.object(
                config, "load_defaults", return_value={}
            ):
                cfg = config.Config.load()
                self.assertEqual((cfg.scene, cfg.recent_scenes), ("", []))
                cfg.scene, cfg.recent_scenes = "Tavern", ["Tavern", "Docks"]
                cfg.save()
                again = config.Config.load()
                self.assertEqual((again.scene, again.recent_scenes), ("Tavern", ["Tavern", "Docks"]))

    def test_bad_saved_values_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump({"scene": 5, "recent_scenes": ["a", 3, ""] + [f"s{i}" for i in range(10)]}, f)
            with mock.patch.object(config, "config_path", return_value=path), mock.patch.object(
                config, "load_defaults", return_value={}
            ):
                cfg = config.Config.load()
                self.assertEqual(cfg.scene, "")
                self.assertEqual(cfg.recent_scenes, ["a"] + [f"s{i}" for i in range(7)])

    def _load_with(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump(data, f)
            with mock.patch.object(config, "config_path", return_value=path), mock.patch.object(
                config, "load_defaults", return_value={}
            ):
                return config.Config.load()

    def test_overlay_defaults(self):
        cfg = self._load_with({})
        self.assertFalse(cfg.overlay_enabled)
        self.assertTrue(cfg.overlay_panel)
        self.assertTrue(cfg.overlay_bubbles)
        self.assertEqual(cfg.overlay_region, [0.005, 0.07, 0.30, 0.33])
        self.assertEqual(cfg.overlay_max_bubbles, 3)
        self.assertEqual(cfg.overlay_opacity, 0.85)

    def test_overlay_fields_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with mock.patch.object(config, "config_path", return_value=path), mock.patch.object(
                config, "load_defaults", return_value={}
            ):
                cfg = config.Config.load()
                cfg.overlay_enabled, cfg.overlay_panel, cfg.overlay_bubbles = True, False, False
                cfg.overlay_region = [0.1, 0.2, 0.25, 0.4]
                cfg.overlay_max_bubbles, cfg.overlay_opacity = 6, 0.5
                cfg.save()
                again = config.Config.load()
        self.assertEqual(
            (again.overlay_enabled, again.overlay_panel, again.overlay_bubbles, again.overlay_region,
             again.overlay_max_bubbles, again.overlay_opacity),
            (True, False, False, [0.1, 0.2, 0.25, 0.4], 6, 0.5),
        )

    def test_overlay_bad_values(self):
        cfg = self._load_with(
            {
                "overlay_enabled": "yes",
                "overlay_panel": 0,
                "overlay_bubbles": None,
                "overlay_region": "top-left",
                "overlay_max_bubbles": 99,
                "overlay_opacity": "x",
            }
        )
        self.assertFalse(cfg.overlay_enabled)
        self.assertTrue(cfg.overlay_panel)
        self.assertTrue(cfg.overlay_bubbles)
        self.assertEqual(cfg.overlay_region, [0.005, 0.07, 0.30, 0.33])
        self.assertEqual(cfg.overlay_max_bubbles, 6)
        self.assertEqual(cfg.overlay_opacity, 0.85)

        cfg = self._load_with({"overlay_region": [2, -1, 5, 0.01], "overlay_max_bubbles": True, "overlay_opacity": 0.1})
        self.assertEqual(cfg.overlay_region, [0.2, 0.0, 0.8, 0.1])
        self.assertEqual(cfg.overlay_max_bubbles, 3)
        self.assertEqual(cfg.overlay_opacity, 0.3)

        cfg = self._load_with({"overlay_region": [True, 0.1, 0.2, 0.2], "overlay_max_bubbles": 0, "overlay_opacity": True})
        self.assertEqual(cfg.overlay_region, [0.005, 0.07, 0.30, 0.33])
        self.assertEqual(cfg.overlay_max_bubbles, 1)
        self.assertEqual(cfg.overlay_opacity, 0.85)


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class RelayClientTests(unittest.TestCase):
    def setUp(self):
        self.client = relay.RelayClient("https://relay.example/", "k")
        self.requests = []

    def _fake(self, reply):
        def urlopen(req, timeout=None, **kwargs):
            self.requests.append(req)
            return _Reply(json.dumps(reply).encode())

        return mock.patch.object(relay.urllib.request, "urlopen", urlopen)

    def test_send_message_includes_scene(self):
        with self._fake({"ok": True, "results": {"server": True}}):
            self.client.send_message(
                user_id="1", rp_name="A", job_id="j", place_id="p", universe_id="u", text="hi", lobbies=[], scene="Tavern"
            )
        body = json.loads(self.requests[0].data)
        self.assertEqual(body["scene"], "Tavern")

    def test_feed_query(self):
        with self._fake({"messages": [], "cursor": 7}):
            out = self.client.feed(job_id="abc", lobbies=["AB12", "CD34"], after=7)
        url = urllib.parse.urlsplit(self.requests[0].full_url)
        self.assertEqual(url.path, "/feed")
        q = urllib.parse.parse_qs(url.query, keep_blank_values=True)
        self.assertEqual(q, {"jobId": ["abc"], "lobbies": ["AB12,CD34"], "after": ["7"]})
        self.assertEqual(self.requests[0].get_header("X-app-key"), "k")
        self.assertEqual(out, {"messages": [], "cursor": 7})

    def test_feed_without_after(self):
        with self._fake({"messages": [], "cursor": None}):
            self.client.feed(job_id="", lobbies=["AB12"])
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.requests[0].full_url).query, keep_blank_values=True)
        self.assertEqual(q["after"], [""])
        self.assertEqual(q["jobId"], [""])

    def test_feed_bad_reply(self):
        with self._fake({"nope": 1}):
            with self.assertRaises(relay.RelayError):
                self.client.feed(job_id="abc", lobbies=[])

    def test_http_error_with_truncated_body(self):
        import http.client

        class Broken(io.BytesIO):
            def read(self, *a):
                raise http.client.IncompleteRead(b"")

        def urlopen(req, timeout=None, **kwargs):
            raise urllib.error.HTTPError(req.full_url, 500, "err", {}, Broken())

        with mock.patch.object(relay.urllib.request, "urlopen", urlopen):
            with self.assertRaises(relay.RelayError) as ctx:
                self.client.feed(job_id="abc", lobbies=[])
        self.assertEqual(str(ctx.exception), "500")


if __name__ == "__main__":
    unittest.main()
