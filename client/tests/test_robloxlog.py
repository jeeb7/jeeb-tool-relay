import os
import tempfile
import unittest

from chatrelay.robloxlog import LogWatcher, RobloxState, apply_line

JOB_A = "11111111-2222-3333-4444-555555555555"
JOB_B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

SAMPLE = f"""2026-12-07T14:59:40.531Z,1.0,20840,6 [DFLog::SignalRCoreError] ID: 1 Disconnected - stop() called
2026-12-07T14:59:47.490Z,2.0,6f5d3000,7 [FLog::Network] NetworkClient:Create
2026-12-07T14:59:47.505Z,2.0,6f5d3000,6 [FLog::Output] ! Joining game '{JOB_A}' place 1234567 at 10.0.0.1
2026-12-07T14:59:47.505Z,2.0,6f5d3000,6 [FLog::GameJoinLoadTime] Report game_join_loadtime: sid:x, clienttime:1.0, join_time:0.6, referral_page:Home, placeid:1234567, port:1, userid:42, universeid:999
2026-12-07T14:59:47.600Z,2.1,6f5d3000,6,Info [DFLog::NetworkClient] Connection accepted from 128.116.13.34|55952
2026-12-07T15:00:09.550Z,3.0,6f5d3000,6,Info [DFLog::NetworkClient] Client:Disconnect
2026-12-07T15:00:09.607Z,4.0,6ff63000,7 [FLog::Network] NetworkClient:Create
2026-12-07T15:00:09.609Z,4.0,6ff63000,6 [FLog::Output] ! Joining game '{JOB_B}' place 1234567 at 10.0.0.2
2026-12-07T15:00:09.609Z,4.0,6ff63000,6 [FLog::GameJoinLoadTime] Report game_join_loadtime: sid:y, placeid:1234567, userid:42, universeid:999
2026-12-07T15:00:09.620Z,4.1,6ff63000,6,Info [DFLog::NetworkClient] Client:Disconnect
2026-12-07T15:00:09.650Z,4.1,6ff63000,7 [FLog::Network] NetworkClient:Remove
2026-12-07T15:00:09.700Z,4.2,6ff63000,6,Info [DFLog::NetworkClient] Connection accepted from 128.116.31.33|51851
"""


def log(channel, msg, level="6"):
    return f"2026-12-07T15:30:00.000Z,9.0,6f5d3000,{level} [{channel}] {msg}"


DISCONNECT = log("DFLog::NetworkClient", "Client:Disconnect", "6,Info")
CREATE = log("FLog::Network", "NetworkClient:Create", "7")
REMOVE = log("FLog::Network", "NetworkClient:Remove", "7")
LEAVE = log("FLog::SingleSurfaceApp", "leaveUGCGameInternal")


def play(lines, s=None):
    s = s or RobloxState()
    for line in lines:
        s = apply_line(s, line)
    return s


def in_a():
    return play(SAMPLE.splitlines()[:5])


class ParseTests(unittest.TestCase):
    def test_join_and_teleport(self):
        s = play(SAMPLE.splitlines())
        self.assertEqual(s, RobloxState(user_id="42", job_id=JOB_B, place_id="1234567", universe_id="999"))

    def test_signalr_disconnect_is_not_leaving(self):
        s = play([log("DFLog::SignalRCoreError", "ID: 1 Disconnected - stop() called")], in_a())
        self.assertTrue(s.in_server)

    def test_late_disconnect_after_teleport_is_ignored(self):
        # Real order seen in Roblox logs: the old connection's disconnect lands after the new join.
        s = play(SAMPLE.splitlines()[:11])  # up to, not including, "Connection accepted" for JOB_B
        self.assertEqual(s.job_id, JOB_B)

    def test_late_disconnect_after_connection_accepted_is_ignored(self):
        # Same teleport, but the old server's disconnect is logged after the new "Connection accepted".
        lines = SAMPLE.splitlines()
        reordered = lines[:9] + [lines[11], lines[9], lines[10]]
        s = play(reordered)
        self.assertEqual(s.job_id, JOB_B)
        # ...and a real disconnect after that still counts.
        self.assertFalse(play([DISCONNECT], s).in_server)

    def test_real_disconnect_after_connected_is_leaving(self):
        s = play(SAMPLE.splitlines() + [DISCONNECT])
        self.assertFalse(s.in_server)

    def test_leave(self):
        s = play([LEAVE], in_a())
        self.assertEqual(s, RobloxState(user_id="42"))

    def test_leave_then_join_again(self):
        s = play([LEAVE, DISCONNECT, DISCONNECT, REMOVE] + SAMPLE.splitlines()[1:5], in_a())
        self.assertEqual(s.job_id, JOB_A)
        self.assertFalse(play([DISCONNECT], s).in_server)

    def test_printed_join_line_alone_is_ignored(self):
        # A game's print() lands on [FLog::Output] too, but no load-time line follows it.
        fake = log("FLog::Output", f"! Joining game '{JOB_B}' place 1234567 at 10.0.0.9")
        s = play([fake] + [log("FLog::Output", "hello")] * 30, in_a())
        self.assertEqual(s.job_id, JOB_A)

    def test_join_needs_load_time_for_same_place(self):
        fake = log("FLog::Output", f"! Joining game '{JOB_B}' place 555 at 10.0.0.9")
        s = play([fake, log("FLog::GameJoinLoadTime", "Report game_join_loadtime: placeid:1234567, userid:42, universeid:999")], in_a())
        self.assertEqual(s.job_id, JOB_A)

    def test_markers_inside_printed_text_are_ignored(self):
        s = in_a()
        for text in (
            "[DFLog::NetworkClient] Client:Disconnect",
            "Client:Disconnect",
            "[FLog::SingleSurfaceApp] leaveUGCGameInternal",
            f"! Joining game '{JOB_B}' place 1234567 at 10.0.0.9 [FLog::GameJoinLoadTime] Report game_join_loadtime: placeid:1234567",
        ):
            s = apply_line(s, log("FLog::Output", text))
        self.assertEqual(s.job_id, JOB_A)
        # A marker on a line without the Roblox header (e.g. the 2nd line of a multi-line print) is ignored.
        s = apply_line(s, "[DFLog::NetworkClient] Client:Disconnect")
        self.assertEqual(s.job_id, JOB_A)

    def test_disconnect_with_trailing_text_is_not_a_disconnect(self):
        s = play([log("DFLog::NetworkClient", "Client:Disconnect requested by script")], in_a())
        self.assertTrue(s.in_server)

    def test_windows_line_endings(self):
        s = play([line + "\r" for line in SAMPLE.splitlines()] + [DISCONNECT + "\r"])
        self.assertFalse(s.in_server)
        self.assertEqual(s.user_id, "42")


class WatcherTests(unittest.TestCase):
    def test_follows_growing_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "0.749_20261207T000000Z_Player_abc_last.log")
            lines = SAMPLE.splitlines(keepends=True)
            with open(path, "w") as f:
                f.writelines(lines[:5])
            # a crash-handler log that is newer must be ignored
            with open(os.path.join(d, "0.749_20261207T000000Z_Player_def_CrashHandler_last.log"), "w") as f:
                f.write("nothing\n")
            seen = []
            w = LogWatcher(on_change=seen.append, directory=d)
            w.poll()
            self.assertEqual(w.state.job_id, JOB_A)
            self.assertEqual(w.state.user_id, "42")
            with open(path, "a") as f:
                f.writelines(lines[5:])
                f.write("partial line without newl")
            w.poll()
            self.assertEqual(w.state.job_id, JOB_B)
            self.assertEqual(seen[-1], w.state)

    def test_bookkeeping_only_changes_are_kept_but_not_reported(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x_Player_abc_last.log")
            lines = SAMPLE.splitlines(keepends=True)
            with open(path, "w") as f:
                f.writelines(lines[:7])  # in JOB_A, the teleport's first disconnect, then Create for JOB_B
            seen = []
            w = LogWatcher(on_change=seen.append, directory=d)
            w.poll()
            count = len(seen)
            self.assertEqual(w.state.clients, 2)
            with open(path, "a") as f:
                f.write(lines[1])  # another Create: nothing the app sees changes
            w.poll()
            self.assertEqual(len(seen), count)

    def test_real_logs_if_present(self):
        """On a computer with Roblox, the newest log should at least parse without errors."""
        w = LogWatcher(on_change=lambda s: None)
        w.poll()
        if w._path is None:
            self.skipTest("no Roblox logs on this computer")
        self.assertIsInstance(w.state, RobloxState)


if __name__ == "__main__":
    unittest.main()
