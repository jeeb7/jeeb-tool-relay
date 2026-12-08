"""Reads the Roblox player's own log files to learn who is playing and which server they are in.

Every Roblox log line looks like
    2026-12-07T14:59:47.505Z,20894.505859,6f5d3000,6[,Info] [<Channel>] <message>
and a marker only counts when it is the whole message on its own channel. Games can write to the log
with print(), but those lines always land on [FLog::Output] (or Warning/Error), so a game can't fake
the network or app channels by printing their text.

Roblox writes these lines when you join a server:
    [FLog::Network] NetworkClient:Create
    [FLog::Output] ! Joining game '<job id>' place <place id> at <ip>
    [FLog::GameJoinLoadTime] Report game_join_loadtime: ..., placeid:<id>, ..., userid:<id>, ..., universeid:<id>
    [DFLog::NetworkClient] Connection accepted from <ip>|<port>
and these when you leave:
    [FLog::SingleSurfaceApp] leaveUGCGameInternal
    [DFLog::NetworkClient] Client:Disconnect
    [FLog::Network] NetworkClient:Remove

"Joining game" is on [FLog::Output], the same channel as a game's print(), so it only counts once the
[FLog::GameJoinLoadTime] line for the same place follows it (Roblox writes the two together).

A teleport is "Client:Disconnect" (old server), "NetworkClient:Create" + "Joining game" (new server),
then a LATE "Client:Disconnect" + "NetworkClient:Remove" from the old connection, then
"Connection accepted". The late disconnect looks the same as a real one, so we count network clients:
while two exist (the new one's Create seen, the old one's Remove not yet), a disconnect belongs to the
old one and is ignored, even if it is logged after the new server's "Connection accepted".

Known limit: a game that prints text containing a newline can write a whole fake line. At worst that
moves this player's own messages to another server's thread, or makes the app think they left.
"""

import glob
import os
import re
import sys
import threading
from dataclasses import dataclass, field, fields, replace

LINE_RE = re.compile(
    r"^\d{4}-\d\d-\d\dT[\d:.]+Z,[\d.]+,[0-9a-fA-F]+,\d+(?:,[A-Za-z]+)? \[([A-Za-z]+::[A-Za-z0-9_]+)\] (.*?)\s*$"
)
JOIN_RE = re.compile(
    r"^! Joining game '([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})' place (\d+) at \S+$"
)
FIELD_RE = re.compile(r"\b(placeid|userid|universeid):(\d+)")

OUTPUT = "FLog::Output"
LOADTIME = "FLog::GameJoinLoadTime"
NETCLIENT = "DFLog::NetworkClient"
NETWORK = "FLog::Network"
APP = "FLog::SingleSurfaceApp"

JOIN_CONFIRM_LINES = 20  # the load-time line must come within this many log lines of "Joining game"


@dataclass(frozen=True)
class RobloxState:
    user_id: str = ""
    job_id: str = ""
    place_id: str = ""
    universe_id: str = ""
    # Parser bookkeeping. Not something the app uses, so it's left out of ==.
    connecting: bool = field(default=False, compare=False)  # between the join and "Connection accepted"
    clients: int = field(default=0, compare=False)  # network clients alive (Create minus Remove), 0..2
    pending: tuple = field(default=(), compare=False)  # (job id, place id, lines left) awaiting load-time line

    @property
    def in_server(self):
        return bool(self.job_id)


def parse_line(line):
    """(channel, message) of a well-formed Roblox log line, else None."""
    m = LINE_RE.match(line)
    return (m.group(1), m.group(2)) if m else None


def apply_line(state, line):
    """Returns the state after one log line."""
    parsed = parse_line(line)
    if not parsed:
        return state  # not a log line, e.g. the 2nd line of a multi-line print
    channel, msg = parsed

    if state.pending:
        job, place, left = state.pending
        state = replace(state, pending=(job, place, left - 1) if left > 1 else ())

    if channel == OUTPUT:
        m = JOIN_RE.match(msg)
        if m:
            return replace(state, pending=(m.group(1).lower(), m.group(2), JOIN_CONFIRM_LINES))
        return state

    if channel == LOADTIME and msg.startswith("Report game_join_loadtime:"):
        found = dict(FIELD_RE.findall(msg))
        state = replace(state, user_id=found.get("userid", state.user_id))
        if state.pending and found.get("placeid") == state.pending[1]:
            job, place, _ = state.pending
            return replace(
                state,
                job_id=job,
                place_id=place,
                universe_id=found.get("universeid", ""),
                connecting=True,
                pending=(),
            )
        return state

    if channel == NETWORK:
        if msg == "NetworkClient:Create":
            return replace(state, clients=min(state.clients + 1, 2))
        if msg == "NetworkClient:Remove":
            return replace(state, clients=max(state.clients - 1, 0))
        return state

    if channel == NETCLIENT:
        if msg.startswith("Connection accepted from "):
            return replace(state, connecting=False)
        if msg == "Client:Disconnect":
            if state.connecting or state.clients >= 2:
                return state  # the old server's connection closing after a teleport
            return _left(state)
        return state

    if channel == APP and msg == "leaveUGCGameInternal":
        return replace(_left(state), clients=0, pending=())
    return state


def _left(state):
    return replace(state, job_id="", place_id="", universe_id="", connecting=False)


def visible(state):
    """The part of the state the app uses (for change detection)."""
    return tuple(getattr(state, f.name) for f in fields(state) if f.compare)


def log_dir():
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Logs/Roblox")
    if sys.platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Roblox", "logs")
    return os.path.expanduser("~/.local/share/Roblox/logs")


def is_player_log(path):
    name = os.path.basename(path)
    return name.endswith(".log") and "Player" in name and "CrashHandler" not in name


def newest_player_log(directory):
    files = [f for f in glob.glob(os.path.join(directory, "*.log")) if is_player_log(f)]
    if not files:
        return None
    return max(files, key=os.path.getmtime)


class LogWatcher(threading.Thread):
    """Follows the newest player log and calls on_change(state) when the state changes."""

    def __init__(self, on_change, directory=None, interval=1.0):
        super().__init__(daemon=True)
        self.on_change = on_change
        self.directory = directory or log_dir()
        self.interval = interval
        self.state = RobloxState()
        self._path = None
        self._pos = 0
        self._partial = ""
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except OSError:
                pass
            self._stop.wait(self.interval)

    def poll(self):
        path = newest_player_log(self.directory)
        if path != self._path:
            # Roblox started a new session (new log file): read it from the start.
            self._path, self._pos, self._partial = path, 0, ""
            # Keep the user id: it's the same person until a new one shows up.
            self._set(RobloxState(user_id=self.state.user_id))
        if not path:
            return
        size = os.path.getsize(path)
        if size < self._pos:
            self._pos, self._partial = 0, ""
            self._set(RobloxState(user_id=self.state.user_id))
        if size == self._pos:
            return
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            f.seek(self._pos)
            chunk = f.read()
            self._pos = f.tell()
        lines = (self._partial + chunk).split("\n")
        self._partial = lines.pop()
        state = self.state
        for line in lines:
            state = apply_line(state, line)
        self._set(state)

    def _set(self, state):
        changed = visible(state) != visible(self.state)
        self.state = state  # keep the bookkeeping even when nothing the app sees changed
        if changed:
            self.on_change(state)


if __name__ == "__main__":
    # Quick check: print what the newest log says right now.
    w = LogWatcher(on_change=lambda s: None)
    w.poll()
    print(w._path)
    print(w.state)
