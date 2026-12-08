"""Starts the right key listener for this computer. Events arrive on the returned queue."""

import multiprocessing
import queue as queue_mod
import sys


def start():
    if sys.platform == "darwin":
        from . import keys_mac

        # Quartz event taps must not share a process with the Tk window on recent macOS,
        # so the listener gets its own small process.
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=keys_mac.run, args=(q,), daemon=True)
        proc.start()
        return q
    if sys.platform == "win32":
        from . import keys_win

        q = queue_mod.Queue()
        keys_win.run(q)  # pynput runs its own background threads
        return q
    raise RuntimeError("Only Windows and macOS are supported")
