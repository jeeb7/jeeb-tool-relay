"""The window's widgets: RoundButton's Tk-like API and switching pages (needs Tk; skipped without it)."""

import json
import os
import queue
import tempfile
import unittest
from unittest import mock

try:
    import tkinter as tk

    _root = tk.Tk()
    _root.withdraw()
except Exception:  # no Tk, or no display
    _root = None


@unittest.skipIf(_root is None, "needs Tk and a display")
class RoundButtonTests(unittest.TestCase):
    def setUp(self):
        from chatrelay import ui

        self.ui = ui
        self.clicks = []
        self.btn = ui.RoundButton(_root, text="Pause", command=lambda: self.clicks.append(1))

    def tearDown(self):
        self.btn.destroy()

    def test_text_round_trip(self):
        self.assertEqual(self.btn.cget("text"), "Pause")
        self.btn.config(text="Resume")
        self.assertEqual(self.btn.cget("text"), "Resume")
        self.btn.configure(text="Hide overlay")
        self.assertEqual(self.btn["text"], "Hide overlay")

    def test_width_follows_text(self):
        w1 = int(self.btn.winfo_reqwidth())
        self.btn.config(text="A much longer label than before")
        self.assertGreater(int(self.btn.winfo_reqwidth()), w1)

    def test_disabled_does_not_run_command(self):
        self.btn.config(state="disabled")
        self.assertEqual(self.btn.cget("state"), "disabled")
        self.btn.invoke()
        self.assertEqual(self.clicks, [])
        self.btn.config(state="normal")
        self.btn.invoke()
        self.assertEqual(self.clicks, [1])

    def test_command_can_be_replaced(self):
        got = []
        self.btn.config(command=lambda: got.append("new"))
        self.btn.invoke()
        self.assertEqual(got, ["new"])
        self.assertEqual(self.clicks, [])

    def test_variant_and_plain_canvas_options(self):
        self.btn.config(variant="success", cursor="arrow")
        self.assertEqual(self.btn.cget("variant"), "success")
        self.btn.config(variant="no such variant")
        self.assertEqual(self.btn.cget("variant"), "success")
        self.assertEqual(str(self.btn.cget("height")), "34")

    def test_badge(self):
        self.btn.config(badge=3)
        self.assertEqual(self.btn.cget("badge"), 3)
        self.assertEqual(self.btn._badge_text(), "3")
        self.btn.config(badge=250)
        self.assertEqual(self.btn._badge_text(), "99+")


class _FakeWatcher:
    def __init__(self, on_change):
        pass

    def start(self):
        pass


class _FakeRelay:
    def __init__(self, *a, **k):
        pass

    def feed(self, **k):
        return {"messages": [], "cursor": 0}


@unittest.skipIf(_root is None, "needs Tk and a display")
class PageTests(unittest.TestCase):
    def setUp(self):
        from chatrelay import app, config

        self.app_mod = app
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "config.json")
        with open(path, "w") as f:
            json.dump({"seen_notice": True, "lobbies": ["AB12"]}, f)
        patches = [
            mock.patch.object(config, "config_path", lambda: path),
            mock.patch.object(config, "load_defaults", lambda: {"relay_url": "https://relay.example.test"}),
            mock.patch.object(app.keys, "start", lambda: queue.Queue()),
            mock.patch.object(app, "LogWatcher", _FakeWatcher),
            mock.patch.object(app, "RelayClient", _FakeRelay),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.top = tk.Toplevel(_root)
        self.addCleanup(self.top.destroy)
        self.app = app.App(self.top)

    def test_starts_on_chat_and_switches(self):
        self.assertEqual(self.app.page, "chat")
        for name, _glyph, _label in self.app_mod.PAGES:
            self.app._show_page(name)
            self.assertEqual(self.app.page, name)
            self.assertEqual(self.app.nav_buttons[name].cget("variant"), "nav_on")
            others = [n for n in self.app.nav_buttons if n != name]
            self.assertTrue(all(self.app.nav_buttons[n].cget("variant") == "nav" for n in others))
            self.assertTrue(self.app.pages[name].winfo_manager())
            self.assertTrue(all(not self.app.pages[n].winfo_manager() for n in others))

    def test_pause_button_follows_state(self):
        self.app._toggle_pause()
        self.assertEqual(self.app.pause_btn.cget("text"), "Resume")
        self.assertEqual(self.app.pause_btn.cget("variant"), "success")
        self.app._toggle_pause()
        self.assertEqual(self.app.pause_btn.cget("text"), "Pause")

    def test_lobby_rows_and_leave(self):
        self.assertEqual(self.app.cfg.lobbies, ["AB12"])
        self.app._leave_lobby("AB12")
        self.assertEqual(self.app.cfg.lobbies, [])
        self.app._leave_lobby("AB12")  # already gone: nothing happens

    def test_chat_empty_text(self):
        self.app._render_chat()
        self.assertTrue(self.app.chat_empty.winfo_manager())
        self.app._show_feed([{"id": 1, "channel": "server", "userId": "1", "name": "Bo", "text": "hi"}], reset=True)
        self.assertFalse(self.app.chat_empty.winfo_manager())


if __name__ == "__main__":
    unittest.main()
