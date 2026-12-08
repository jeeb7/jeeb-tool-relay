"""Overlay logic, without any window."""

import io
import os
import subprocess
import sys
import unittest
import urllib.error
import urllib.request

from chatrelay import avatars as av
from chatrelay import overlay_core as oc
from chatrelay.overlay_core import Rect, RobloxWindow

CLIENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
GAME = Rect(100, 50, 1000, 800)


class RegionTests(unittest.TestCase):
    def test_default_for_bad_input(self):
        for bad in (None, "abc", [1, 2, 3], [0.1, 0.1, "x", 0.2], [True, 0.1, 0.2, 0.2], 5, [float("nan")] * 4):
            self.assertEqual(oc.clamp_region(bad), oc.DEFAULT_REGION, bad)

    def test_clamps_size_and_position(self):
        x, y, w, h = oc.clamp_region([0.95, -1, 0.01, 2])
        self.assertEqual((w, h), (0.10, 0.80))
        self.assertAlmostEqual(x, 0.90)
        self.assertEqual(y, 0.0)

    def test_nudge_stays_inside(self):
        r = oc.DEFAULT_REGION
        for _ in range(200):
            r = oc.nudge_region(r, 0.01, 0.01)
        x, y, w, h = r
        self.assertAlmostEqual(x + w, 1.0)
        self.assertAlmostEqual(y + h, 1.0)
        for _ in range(300):
            r = oc.nudge_region(r, -0.01, -0.01)
        self.assertEqual(r[:2], (0.0, 0.0))

    def test_resize_keeps_top_left_and_limits(self):
        r = (0.1, 0.2, 0.3, 0.3)
        g = oc.resize_region(r, 0.02, 0.04)
        self.assertEqual(g[:2], (0.1, 0.2))
        self.assertAlmostEqual(g[2], 0.32)
        self.assertAlmostEqual(g[3], 0.34)
        for _ in range(100):
            r = oc.resize_region(r, -0.02, -0.02)
        self.assertEqual(r[2:], (0.10, 0.10))
        for _ in range(100):
            r = oc.resize_region(r, 0.02, 0.02)
        self.assertEqual(r[2:], (0.80, 0.80))
        self.assertLessEqual(r[0] + r[2], 1.0 + 1e-9)


class PanelRectTests(unittest.TestCase):
    def test_scales_with_game(self):
        r = oc.panel_rect(GAME, (0.1, 0.1, 0.3, 0.3), 1.0)
        self.assertEqual(r, Rect(200, 130, 300, 240))
        r2 = oc.panel_rect(Rect(0, 0, 2000, 1600), (0.1, 0.1, 0.3, 0.3), 1.0)
        self.assertEqual((r2.w, r2.h), (600, 480))

    def test_minimum_size_times_scale(self):
        small = Rect(0, 0, 400, 300)
        r = oc.panel_rect(small, (0, 0, 0.1, 0.1), 1.5)
        self.assertEqual((r.w, r.h), (300, 150))

    def test_stays_inside_game(self):
        small = Rect(10, 10, 300, 200)
        r = oc.panel_rect(small, (0.75, 0.75, 0.25, 0.25), 2.0)
        self.assertTrue(small.contains(r), r)


class BubbleLayoutTests(unittest.TestCase):
    def test_stack(self):
        rects = oc.bubble_layout(GAME, [(200, 60), (300, 50)], 1.0)
        newest, older = rects
        self.assertEqual(newest.right, GAME.right - oc.MARGIN)
        self.assertEqual(older.right, GAME.right - oc.MARGIN)
        self.assertEqual(newest.bottom, GAME.bottom - oc.BOTTOM_RESERVE)
        self.assertEqual(newest.y - older.bottom, oc.GAP)
        self.assertLess(older.y, newest.y)

    def test_none_above_top_limit(self):
        rects = oc.bubble_layout(GAME, [(200, 200), (200, 200), (200, 200), (200, 10)], 1.0)
        limit = GAME.y + oc.BUBBLE_TOP_LIMIT * GAME.h
        self.assertIsNotNone(rects[0])
        self.assertIsNotNone(rects[1])
        self.assertIsNone(rects[2])
        self.assertIsNone(rects[3])  # would fit, but it is older than one that didn't
        self.assertGreaterEqual(rects[1].y, limit)

    def test_max_width(self):
        self.assertEqual(oc.bubble_max_width(Rect(0, 0, 2000, 1000), 1.0), 320)
        self.assertEqual(oc.bubble_max_width(Rect(0, 0, 200, 100), 1.0), 160)
        self.assertEqual(oc.bubble_max_width(Rect(0, 0, 500, 100), 1.0), 225)


class AlphaTests(unittest.TestCase):
    def test_samples(self):
        self.assertEqual(oc.bubble_alpha(0), 0)
        self.assertAlmostEqual(oc.bubble_alpha(oc.FADE_IN / 2), 0.5)
        self.assertEqual(oc.bubble_alpha(4), 1)
        self.assertAlmostEqual(oc.bubble_alpha(oc.HOLD + oc.FADE_OUT / 2), 0.5)
        self.assertEqual(oc.bubble_alpha(oc.HOLD + oc.FADE_OUT + 1), 0)

    def test_evict(self):
        self.assertAlmostEqual(oc.bubble_alpha(3.1, evict_age=3.0), 0.5)
        self.assertEqual(oc.bubble_alpha(3.3, evict_age=3.0), 0)
        self.assertFalse(oc.bubble_done(3.1, 3.0))
        self.assertTrue(oc.bubble_done(3.2, 3.0))
        self.assertFalse(oc.bubble_done(oc.HOLD))
        self.assertTrue(oc.bubble_done(oc.HOLD + oc.FADE_OUT))


class TextTests(unittest.TestCase):
    def test_official_looking_rp_names_replaced_by_username(self):
        for rp in ("Roblox", "[System] Moderation", "R0bl0x Staff", "Admin", "the mod", "S y s t e m", "Rbx Support"):
            self.assertEqual(oc.display_name({"name": f"{rp} (bob)"}), "bob", rp)
        self.assertEqual(oc.display_name({"name": "Aria (bob)"}), "Aria (bob)")
        self.assertEqual(oc.display_name({"name": "Modesty (bob)"}), "Modesty (bob)")
        self.assertEqual(oc.display_name({"name": "bob"}), "bob")

    def test_links_hidden(self):
        self.assertEqual(oc.bubble_text({"text": "verify at https://evil.example/x now"}), "verify at [link] now")
        self.assertEqual(oc.bubble_text({"text": "go to roblox-verify.com/login"}), "go to [link]")
        self.assertEqual(oc.bubble_text({"text": "www.x.y ok"}), "[link] ok")
        self.assertEqual(oc.bubble_text({"text": "hi... ok.so"}), "hi... ok.so")

    def test_chatbox_state(self):
        st = oc.ChatBoxState()
        st.feed(("char", "a"), 0)
        self.assertFalse(st.is_open(0))
        st.feed(("slash", "/"), 0)
        self.assertTrue(st.is_open(1))
        st.feed(("cancel", "click", 1, 1), 1, click_in_panel=False)
        self.assertFalse(st.is_open(1))
        st.feed(("cancel", "click", 1, 1), 2, click_in_panel=True)
        self.assertTrue(st.is_open(2))
        st.feed(("esc",), 3)
        self.assertFalse(st.is_open(3))

    def test_display_name(self):
        self.assertEqual(oc.display_name({"name": "Aria\n(bob)\x00"}), "Aria (bob)")
        long = oc.display_name({"name": "x" * 100})
        self.assertEqual(len(long), oc.MAX_NAME)
        self.assertTrue(long.endswith("…"))
        self.assertEqual(oc.display_name({}), "?")

    def test_bubble_text(self):
        self.assertEqual(oc.bubble_text({"text": "hi\r\nthere\t!"}), "hi there !")
        self.assertEqual(len(oc.bubble_text({"text": "y" * 500})), oc.MAX_TEXT)

    def test_channel_tag_and_line(self):
        self.assertEqual(oc.channel_tag({"channel": "server"}), "")
        self.assertEqual(oc.channel_tag({"channel": "lobby", "lobby": "AB12", "_also": ["CD34"]}), "Lobby AB12 + Lobby CD34")
        self.assertEqual(oc.panel_line({"channel": "lobby", "lobby": "AB12", "name": "A", "text": "t"}), ("Lobby AB12", "A", "t", "#01A2FF"))
        self.assertEqual(oc.panel_line({"channel": "lobby", "lobby": "AB12", "name": "A", "text": "t"}, False)[0], "")

    def test_initials(self):
        self.assertEqual(oc.initials("Aria Stone (builderman)"), "AS")
        self.assertEqual(oc.initials("aria (x)"), "A")
        self.assertEqual(oc.initials("one two three"), "OT")
        self.assertEqual(oc.initials(""), "?")
        self.assertEqual(oc.initials(" (only)"), "?")

    def test_initials_color_stable(self):
        self.assertEqual(oc.initials_color(12345), oc.initials_color("12345"))
        self.assertIn(oc.initials_color(1), oc.PALETTE)
        out = subprocess.run(
            [sys.executable, "-c", "from chatrelay import overlay_core as o; print(o.initials_color(987654))"],
            capture_output=True, text=True, check=True, cwd=CLIENT_DIR,
        )
        self.assertEqual(out.stdout.strip(), oc.initials_color(987654))

    def test_msg_age(self):
        self.assertAlmostEqual(oc.msg_age_seconds({"at": 1_700_000_000_000}, 1_700_000_010), 10)
        self.assertAlmostEqual(oc.msg_age_seconds({"at": 1_700_000_000}, 1_700_000_010), 10)
        self.assertEqual(oc.msg_age_seconds({}, 5), 0)


class MacGeometryTests(unittest.TestCase):
    def test_titlebar_inset(self):
        screens = [Rect(0, 0, 1440, 900), Rect(1440, 0, 1920, 1080)]
        self.assertEqual(oc.titlebar_inset(Rect(0, 0, 1440, 900), screens), 0)
        self.assertEqual(oc.titlebar_inset(Rect(1440, 0, 1920, 1080), screens), 0)
        self.assertEqual(oc.titlebar_inset(Rect(100, 100, 800, 600), screens), 28)

    def test_cg_to_cocoa(self):
        self.assertEqual(oc.cg_to_cocoa(Rect(10, 20, 300, 200), 900), Rect(10, 680, 300, 200))


class VisibilityTests(unittest.TestCase):
    def test_overlay_visible(self):
        front = RobloxWindow(GAME, True, 1.0)
        back = RobloxWindow(GAME, False, 1.0)
        self.assertTrue(oc.overlay_visible(True, front, False, False))
        self.assertFalse(oc.overlay_visible(False, front, False, False))
        self.assertFalse(oc.overlay_visible(True, None, True, True))
        self.assertFalse(oc.overlay_visible(True, back, False, True))
        self.assertFalse(oc.overlay_visible(True, back, True, False))
        self.assertTrue(oc.overlay_visible(True, back, True, True))

    def test_panel_and_bubbles(self):
        self.assertTrue(oc.panel_visible(True, True, False, False))
        self.assertFalse(oc.panel_visible(True, True, True, False))  # typing hides it
        self.assertTrue(oc.panel_visible(True, True, True, True))  # except in edit mode
        self.assertFalse(oc.panel_visible(True, False, False, True))
        self.assertFalse(oc.panel_visible(False, True, False, True))
        self.assertTrue(oc.bubbles_visible(True, True, False))
        self.assertFalse(oc.bubbles_visible(True, False, True))
        self.assertFalse(oc.bubbles_visible(False, True, False))


class SafeUrlTests(unittest.TestCase):
    def test_accepts(self):
        for url in (
            "https://tr.rbxcdn.com/30DAY-AvatarHeadshot-abc/150/150/AvatarHeadshot/Png/noFilter",
            "https://www.roblox.com/headshot-thumbnail/image?userId=1",
            "https://rbxcdn.com/x",
            "https://TR.RBXCDN.COM:443/x",
        ):
            self.assertTrue(av.safe_avatar_url(url), url)

    def test_rejects(self):
        for url in (
            "http://tr.rbxcdn.com/x",
            "https://rbxcdn.com.evil.com/x",
            "https://evil.com/rbxcdn.com",
            "https://user@tr.rbxcdn.com/x",
            "https://tr.rbxcdn.com:8443/x",
            "https://notroblox.com/x",
            "",
            None,
            "file:///etc/passwd",
        ):
            self.assertFalse(av.safe_avatar_url(url), url)


# ---------------------------------------------------------------- AvatarCache


class _Resp(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeOpener:
    def __init__(self, bodies):
        self.bodies = bodies  # url -> bytes or Exception
        self.calls = []

    def open(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        body = self.bodies.get(url, PNG)
        if isinstance(body, Exception):
            raise body
        return _Resp(body, url)


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


URL = "https://tr.rbxcdn.com/a/150/150/AvatarHeadshot/Png"


class AvatarCacheTests(unittest.TestCase):
    def make(self, bodies=None, **kw):
        self.delivered = []
        self.opener = FakeOpener(bodies or {})
        self.clock = FakeClock()
        return av.AvatarCache(lambda u, b: self.delivered.append((u, b)), opener=self.opener, clock=self.clock, **kw)

    def test_one_fetch_then_cached(self):
        c = self.make()
        self.assertIsNone(c.get(URL))
        self.assertIsNone(c.get(URL))
        c.join()
        self.assertEqual(self.opener.calls, [URL])
        self.assertEqual(self.delivered, [(URL, PNG)])
        self.assertEqual(c.get(URL), PNG)
        self.assertEqual(self.opener.calls, [URL])

    def test_unsafe_url_never_fetched(self):
        c = self.make()
        self.assertIsNone(c.get("http://tr.rbxcdn.com/x"))
        c.join()
        self.assertEqual(self.opener.calls, [])

    def test_rejects_non_png_and_oversized_until_retry(self):
        big = "https://tr.rbxcdn.com/big"
        c = self.make({URL: b"<html>nope</html>", big: PNG + b"\x00" * av.MAX_BYTES}, retry_after=300)
        c.get(URL)
        c.get(big)
        c.join()
        self.assertEqual(self.delivered, [])
        self.assertIsNone(c.get(URL))
        self.assertIsNone(c.get(big))
        c.join()
        self.assertEqual(len(self.opener.calls), 2)  # not retried yet
        self.clock.t += 301
        c.get(URL)
        c.join()
        self.assertEqual(len(self.opener.calls), 3)

    def test_network_error_is_a_failure(self):
        c = self.make({URL: OSError("down")})
        c.get(URL)
        c.join()
        self.assertIsNone(c.get(URL))
        c.join()
        self.assertEqual(len(self.opener.calls), 1)

    def test_lru(self):
        c = self.make(max_entries=2)
        urls = [f"https://tr.rbxcdn.com/{i}" for i in range(3)]
        c.get(urls[0])
        c.get(urls[1])
        c.join()
        c.get(urls[0])  # touch 0, so 1 is the oldest
        c.get(urls[2])
        c.join()
        self.assertEqual(c.get(urls[0]), PNG)
        self.assertEqual(c.get(urls[2]), PNG)
        self.assertIsNone(c.get(urls[1]))  # evicted: fetched again
        c.join()
        self.assertEqual(self.opener.calls.count(urls[1]), 2)

    def test_redirect_to_bad_host_rejected(self):
        h = av._SafeRedirects()
        req = urllib.request.Request(URL)
        with self.assertRaises(urllib.error.HTTPError):
            h.redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://evil.com/a.png")
        ok = h.redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://t2.rbxcdn.com/a.png")
        self.assertEqual(ok.full_url, "https://t2.rbxcdn.com/a.png")

    def test_final_url_checked(self):
        class Redirected(FakeOpener):
            def open(self, req, timeout=None):
                self.calls.append(req.full_url)
                return _Resp(PNG, "https://evil.com/x.png")

        self.delivered = []
        c = av.AvatarCache(lambda u, b: self.delivered.append(u), opener=Redirected({}))
        c.get(URL)
        c.join()
        self.assertEqual(self.delivered, [])


# ---------------------------------------------------------------- OverlayController


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.win = RobloxWindow(GAME, True, 1.0)
        self.own_front = False
        self.fail = 0
        self.next = 0
        self.live = set()

    def _rec(self, *a):
        self.calls.append(a)

    def names(self, name):
        return [c for c in self.calls if c[0] == name]

    def find_roblox(self):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("boom")
        return self.win

    def own_app_front(self):
        return self.own_front

    def show(self, visible):
        self._rec("show", visible)

    def set_game_rect(self, game):
        self._rec("set_game_rect", game)

    def set_panel(self, rect, view, edit_mode, opacity):
        self._rec("set_panel", rect, list(view.lines) if view is not None else [], edit_mode, opacity, view)

    def measure_bubble(self, name, tag, text, max_w):
        self._rec("measure_bubble", name)
        return (200, 50)

    def create_bubble(self, name, tag, text, png, initials, color, max_w):
        self.next += 1
        self.live.add(self.next)
        self._rec("create_bubble", name, png)
        return self.next

    def place_bubble(self, handle, rect, alpha):
        self._rec("place_bubble", handle, rect, alpha)

    def set_bubble_avatar(self, handle, png):
        self._rec("set_bubble_avatar", handle, png)

    def remove_bubble(self, handle):
        self.live.discard(handle)
        self._rec("remove_bubble", handle)

    def keep_on_top(self):
        self._rec("keep_on_top")

    def destroy(self):
        self._rec("destroy")


class FakeAvatars:
    def __init__(self):
        self.asked = []
        self.have = {}

    def get(self, url):
        self.asked.append(url)
        return self.have.get(url)


class Cfg:
    def __init__(self):
        self.overlay_enabled = False
        self.overlay_panel = True
        self.overlay_bubbles = True
        self.overlay_region = list(oc.DEFAULT_REGION)
        self.overlay_max_bubbles = 4
        self.overlay_opacity = 0.85


def is_copy(a, b):
    return (
        a.get("userId") == b.get("userId")
        and a.get("text") == b.get("text")
        and (a.get("scene") or "") == (b.get("scene") or "")
        and abs(a.get("at", 0) - b.get("at", 0)) <= 5000
    )


WALL = 1_700_000_000.0


def msg(i, **kw):
    m = {
        "id": f"m{i}",
        "channel": "server",
        "lobby": None,
        "scene": "",
        "userId": 100 + i,
        "name": f"P{i} (user{i})",
        "avatarUrl": f"https://tr.rbxcdn.com/{i}",
        "text": f"hello {i}",
        "at": int(WALL * 1000),
    }
    m.update(kw)
    return m


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Cfg()
        self.saves = 0
        self.scheduled = []
        self.statuses = []
        self.be = FakeBackend()
        self.factory_error = None
        self.clock = FakeClock(500.0)
        self.avatars = FakeAvatars()
        self.filter = lambda m: True

        def factory():
            if self.factory_error:
                raise self.factory_error
            return self.be

        def save():
            self.saves += 1

        self.c = oc.OverlayController(
            cfg=self.cfg,
            save_cfg=save,
            schedule=lambda ms, fn: self.scheduled.append((ms, fn)),
            backend_factory=factory,
            avatars=self.avatars,
            is_copy=is_copy,
            line_filter=lambda m: self.filter(m),
            on_status=lambda t, e: self.statuses.append((t, e)),
            clock=self.clock,
            wall=lambda: WALL,
        )

    def run_for(self, seconds, step=0.04):
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.clock.t = round(self.clock.t + step, 6)
            self.c.tick()

    def test_factory_failure(self):
        from chatrelay.overlay import OverlayUnavailable

        self.factory_error = OverlayUnavailable("needs pyobjc AppKit")
        self.assertFalse(self.c.set_enabled(True))
        self.assertFalse(self.c.enabled)
        self.assertIsNone(self.c.backend)
        self.assertTrue(self.cfg.overlay_enabled)  # the next launch tries again
        self.assertEqual(self.statuses[-1], ("Overlay unavailable: needs pyobjc AppKit", True))

    def test_enable_and_tick_loop(self):
        self.assertTrue(self.c.set_enabled(True))
        self.assertEqual(self.saves, 1)
        self.assertEqual(len(self.scheduled), 1)
        ms, fn = self.scheduled.pop()
        fn()
        self.assertEqual(self.scheduled[-1][0], oc.IDLE_TICK_MS)
        self.assertIn(("show", True), self.be.calls)
        self.assertEqual(self.statuses[-1], ("Overlay: on", False))

    def test_burst_capped(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(i) for i in range(6)])
        self.c.tick()
        created = self.be.names("create_bubble")
        self.assertEqual([c[1] for c in created], [f"P{i} (user{i})" for i in range(2, 6)])
        self.assertEqual(set(self.avatars.asked), {f"https://tr.rbxcdn.com/{i}" for i in range(2, 6)})

    def test_cap_evicts_oldest(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(i) for i in range(4)])
        self.c.tick()
        self.c.on_new([msg(9)])
        self.assertIsNotNone(self.c.bubbles[0].evict_at)
        self.run_for(0.3)
        self.assertEqual(len(self.c.bubbles), 4)
        self.assertIn(("remove_bubble", 1), self.be.calls)

    def test_duplicate_and_copy_ignored(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(1)])
        self.c.on_new([msg(1)])
        copy = msg(1, id="other", channel="lobby", lobby="AB12", at=int(WALL * 1000) + 2000)
        self.c.on_new([copy])
        self.assertEqual(len(self.c.bubbles), 1)

    def test_line_filter(self):
        self.filter = lambda m: False
        self.c.set_enabled(True)
        self.c.on_new([msg(1)])
        self.assertEqual(self.c.bubbles, [])
        self.assertEqual(len(self.c.panel_msgs), 0)

    def test_stale_goes_to_panel_only(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(1, at=int((WALL - 200) * 1000))])
        self.assertEqual(self.c.bubbles, [])
        self.assertEqual(len(self.c.panel_msgs), 1)

    def test_not_enabled_no_bubbles(self):
        self.c.on_new([msg(1)])
        self.assertEqual(self.c.bubbles, [])
        self.assertEqual(len(self.c.panel_msgs), 1)

    def test_load_history(self):
        self.c.set_enabled(True)
        self.c.load_history([msg(i) for i in range(3)])
        self.c.tick()
        self.assertEqual(self.c.bubbles, [])
        panel = [c for c in self.be.names("set_panel") if c[1] is not None][-1]
        self.assertEqual([line[1] for line in panel[2]], ["P0 (user0)", "P1 (user1)", "P2 (user2)"])
        self.c.on_new([msg(2)])  # already seen
        self.assertEqual(self.c.bubbles, [])

    def test_bubbles_removed_after_lifetime(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(1), msg(2)])
        self.c.tick()
        self.assertEqual(len(self.be.live), 2)
        self.run_for(oc.HOLD + oc.FADE_OUT + 0.15)
        self.assertEqual(self.c.bubbles, [])
        self.assertEqual(self.be.live, set())

    def test_hidden_when_roblox_not_front(self):
        self.be.win = RobloxWindow(GAME, False, 1.0)
        self.c.set_enabled(True)
        self.c.tick()
        self.assertEqual(self.be.names("show")[-1], ("show", False))
        self.assertEqual(self.statuses[-1][0], "Overlay: hidden (Roblox not in front)")

    def test_waiting_for_roblox(self):
        self.be.win = None
        self.c.set_enabled(True)
        self.c.tick()
        self.assertEqual(self.be.names("show")[-1], ("show", False))
        self.assertEqual(self.statuses[-1][0], "Overlay: waiting for Roblox")

    def test_edit_mode_with_own_app_front(self):
        self.be.win = RobloxWindow(GAME, False, 1.0)
        self.be.own_front = True
        self.c.set_enabled(True)
        self.c.set_typing(True)
        self.c.set_edit(True)
        self.assertEqual(self.be.names("show")[-1], ("show", True))
        panel = self.be.names("set_panel")[-1]
        self.assertIsNotNone(panel[1])
        self.assertTrue(panel[3])
        self.assertEqual(self.statuses[-1][0], "Overlay: adjusting panel")

    def test_typing_hides_panel(self):
        self.c.set_enabled(True)
        self.c.tick()
        self.assertIsNotNone(self.be.names("set_panel")[-1][1])
        self.c.set_typing(True)
        self.assertIsNone(self.be.names("set_panel")[-1][1])
        self.c.set_typing(False)
        self.assertIsNotNone(self.be.names("set_panel")[-1][1])

    def test_three_failures_disable(self):
        self.c.set_enabled(True)
        self.be.fail = 3
        for _ in range(3):
            self.clock.t += 1
            self.c.tick()
        self.assertFalse(self.c.enabled)
        self.assertIsNone(self.c.backend)
        self.assertIn(("destroy",), self.be.calls)
        text, error = self.statuses[-1]
        self.assertTrue(text.startswith("Overlay stopped: boom"))
        self.assertTrue(error)

    def test_success_resets_failures(self):
        self.c.set_enabled(True)
        self.be.fail = 2
        for _ in range(4):
            self.clock.t += 1
            self.c.tick()
        self.assertTrue(self.c.enabled)
        self.assertEqual(self.c.failures, 0)

    def test_region_controls_persist(self):
        self.c.set_enabled(True)
        before = self.saves
        self.c.nudge(1, 2)
        x, y, w, h = oc.DEFAULT_REGION
        self.assertAlmostEqual(self.cfg.overlay_region[0], x + 0.01)
        self.assertAlmostEqual(self.cfg.overlay_region[1], y + 0.02)
        self.c.grow(1, -1)
        self.assertAlmostEqual(self.cfg.overlay_region[2], w + 0.02)
        self.assertAlmostEqual(self.cfg.overlay_region[3], h - 0.02)
        self.c.reset_region()
        self.assertEqual(self.cfg.overlay_region, list(oc.DEFAULT_REGION))
        self.assertEqual(self.saves, before + 3)

    def test_disable_cleans_up(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(1)])
        self.c.tick()
        self.c.set_enabled(False)
        self.assertIn(("destroy",), self.be.calls)
        self.assertFalse(self.cfg.overlay_enabled)
        self.assertEqual(self.c.bubbles, [])
        self.assertEqual(self.statuses[-1][0], "Overlay: off")

    def test_avatar_delivery(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(1)])
        self.c.tick()
        self.c.on_avatar("https://tr.rbxcdn.com/1", PNG)
        self.assertEqual(self.be.names("set_bubble_avatar"), [("set_bubble_avatar", 1, PNG)])

    def test_public_methods_never_raise(self):
        self.c.set_enabled(True)
        self.c.on_new([msg(1)])

        def broken(*a):
            raise RuntimeError("x")

        self.be.measure_bubble = broken
        self.be.set_panel = broken
        self.c.set_typing(True)  # relayout fails inside; must not raise
        self.c.nudge(1, 0)

    # ---------- review fixes ----------

    def _panel_shown(self):
        return self.be.names("set_panel")[-1][1] is not None

    def _panel_center(self):
        r = self.c.panel_screen
        return r.x + r.w / 2, r.y + r.h / 2

    def test_click_on_chat_bar_hides_panel_until_click_elsewhere(self):
        self.c.set_enabled(True)
        self.c.tick()
        self.assertTrue(self._panel_shown())
        x, y = self._panel_center()
        self.c.on_key(("cancel", "click", x, y))  # click opens Roblox's chat bar under our panel
        self.assertFalse(self._panel_shown())
        self.c.on_key(("char", "h"))
        self.c.on_key(("cancel", "click", x, y))  # moving the cursor inside the box: still typing
        self.assertFalse(self._panel_shown())
        self.c.on_key(("cancel", "click", GAME.right - 5, GAME.bottom - 5))  # click in the game
        self.assertTrue(self._panel_shown())

    def test_slash_typing_survives_a_click_in_the_chat_box(self):
        self.c.set_enabled(True)
        self.c.tick()
        x, y = self._panel_center()
        self.c.on_key(("slash", "/"))
        self.assertFalse(self._panel_shown())
        self.c.on_key(("cancel", "click", x, y))
        self.c.on_key(("cancel",))  # an arrow key or shortcut doesn't close the box either
        self.c.tick()
        self.assertFalse(self._panel_shown())
        self.c.on_key(("enter",))
        self.assertTrue(self._panel_shown())

    def test_click_open_times_out_without_typing(self):
        self.c.set_enabled(True)
        self.c.tick()
        x, y = self._panel_center()
        self.c.on_key(("cancel", "click", x, y))
        self.clock.t += oc.CLICK_IDLE + 0.1
        self.c.tick()
        self.assertTrue(self._panel_shown())

    def test_typed_open_times_out(self):
        self.c.set_enabled(True)
        self.c.on_key(("slash", "/"))
        self.clock.t += oc.TYPED_IDLE - 1
        self.c.tick()
        self.assertFalse(self._panel_shown())
        self.clock.t += 2
        self.c.tick()
        self.assertTrue(self._panel_shown())

    def test_click_uses_backend_click_point(self):
        self.c.set_enabled(True)
        self.c.tick()
        x, y = self._panel_center()
        self.be.click_point = lambda px, py: (px / 2, py / 2)  # e.g. 200% physical -> logical
        self.c.on_key(("cancel", "click", x * 2, y * 2))
        self.assertFalse(self._panel_shown())

    def test_click_ignored_when_panel_off_or_editing(self):
        self.cfg.overlay_panel = False
        self.c.set_enabled(True)
        self.c.tick()
        self.assertIsNone(self.c.panel_screen)
        self.cfg.overlay_panel = True
        self.be.own_front = True
        self.c.set_edit(True)
        self.assertIsNone(self.c.panel_screen)

    def test_new_bubble_fades_in(self):
        self.c.set_enabled(True)
        self.scheduled.pop()[1]()  # first tick: idle
        self.assertEqual(self.scheduled[-1][0], oc.IDLE_TICK_MS)
        self.c.on_new([msg(1)])
        ms, fn = self.scheduled[-1]
        self.assertEqual(ms, oc.ANIM_TICK_MS)  # the loop restarts at the animation rate
        self.clock.t += ms / 1000.0
        fn()
        alpha = self.be.names("place_bubble")[-1][3]
        self.assertGreater(alpha, 0.0)
        self.assertLess(alpha, 1.0)

    def test_fast_local_clock_still_shows_bubbles(self):
        wall = [WALL + 300]  # this PC's clock is 5 minutes fast
        self.c.wall = lambda: wall[0]
        self.c.set_enabled(True)
        self.c.on_new([msg(1)])  # nothing learned yet: looks 300 s old
        self.c.on_new([msg(2)])
        self.assertEqual([b.key for b in self.c.bubbles], ["m2"])
        self.c.on_new([msg(3, at=int((WALL - 200) * 1000))])  # really old: still panel only
        self.assertEqual([b.key for b in self.c.bubbles], ["m2"])

    def test_edit_mode_uses_last_seen_roblox_spot(self):
        self.c.set_enabled(True)
        self.c.tick()
        self.be.win = None  # Roblox went to its own fullscreen Space
        self.be.own_front = True
        self.c.set_edit(True)
        self.assertEqual(self.be.names("show")[-1], ("show", True))
        self.assertIsNotNone(self.be.names("set_panel")[-1][1])
        self.c.set_edit(False)
        self.assertEqual(self.be.names("show")[-1], ("show", False))


class ImportTests(unittest.TestCase):
    def test_app_in_front_off_windows(self):
        from chatrelay import overlay

        if sys.platform != "win32":
            self.assertTrue(overlay.app_in_front())

    def test_windows_pool_covers_evictions(self):
        with open(os.path.join(CLIENT_DIR, "chatrelay", "overlay_win.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("POOL = 2 * MAX_BUBBLES", src)
        self.assertIn("top.title(WINDOW_TITLE)", src)
        self.assertNotIn("SetWindowDisplayAffinity(", src)

    def test_pure_modules_import_nothing_platform(self):
        code = (
            "import sys; import chatrelay.overlay_core, chatrelay.avatars, chatrelay.overlay; "
            "bad = [m for m in ('tkinter', 'AppKit', 'Quartz', 'ctypes.wintypes') if m in sys.modules]; "
            "print(','.join(bad))"
        )
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=CLIENT_DIR)
        self.assertEqual(out.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
