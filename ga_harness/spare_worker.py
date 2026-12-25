"""One process that has already done its imports and waits for the next run.

A run's process first spends about a second starting Python and importing modules that are the
same for every run. The spare does that in advance, then takes exactly one run. Its successor
starts shortly afterwards; runs that arrive sooner start a process of their own, as without it.

GA and the plugins are not imported in advance, so an edit to them still reaches the next run.
"""
from __future__ import annotations

import importlib
import logging
import multiprocessing
import os
import platform
import sys
import threading

log = logging.getLogger("gah.runs")

# Importing keeps a core busy for about a second; whatever has just started needs it first.
DELAY_SECONDS = 2.0


def _import_ahead():
    from . import cacerts, kernel, logfile, sessions, workspaces  # noqa: F401 - imported by every worker
    cacerts.install()  # before requests, which may load the CA bundle while it is imported
    platform.version()  # goes through WMI on Windows, about 0.25 s; Python keeps the answer
    for name in ("requests", "bs4"):  # most of the time that importing GA takes
        try:
            importlib.import_module(name)
        except Exception:
            pass  # GA reports a missing package itself


def wait_for_run(connection, worker):
    """Body of the spare process."""
    try:
        _import_ahead()
        connection.send("ready")
        name, recipe, payload = connection.recv()
    except (EOFError, OSError, KeyboardInterrupt):
        return  # the host has gone or no longer wants this process
    multiprocessing.current_process().name = name
    importlib.invalidate_caches()  # packages may have been installed while it waited
    worker(connection, recipe, payload)


def _inherited():
    """What a new process takes over from the host at its start."""
    return dict(os.environ), list(sys.path)


def _stop(process, connection):
    connection.close()
    process.terminate()  # it has not been given anything to lose
    process.join(timeout=1)


class SpareWorker:
    """Keeps at most one spare process. Safe to call from any thread."""

    def __init__(self, context, worker):
        self.context, self.worker = context, worker
        self.lock = threading.Lock()
        self.timer = None    # set from prepare() until the process has started
        self.waiting = None  # (process, connection, what it inherited)
        self.closed = False

    def prepare(self, delay=DELAY_SECONDS):
        """Start a spare in ``delay`` seconds unless there is one or one is on its way."""
        with self.lock:
            if self.closed or self.timer or self.waiting:
                return
            timer = threading.Timer(delay, self._start)
            timer.name, timer.daemon = "run-spare", True
            try:
                timer.start()
            except RuntimeError:  # no more threads; runs work without a spare
                return
            self.timer = timer

    def _start(self):
        process = parent = child = None
        inherited = _inherited()
        try:
            parent, child = self.context.Pipe(duplex=True)
            process = self.context.Process(target=wait_for_run, args=(child, self.worker),
                                           name="gah-spare", daemon=True)
            process.start()
        except Exception:
            log.warning("could not start a spare run process", exc_info=True)
            process = None
        if child is not None:
            child.close()
        with self.lock:
            self.timer = None
            if process is not None and not self.closed:
                self.waiting = (process, parent, inherited)
                return
        if process is not None:
            _stop(process, parent)
        elif parent is not None:
            parent.close()

    def take(self):
        """``(process, connection)`` of a spare that is ready for a run, else None."""
        with self.lock:
            if self.waiting is None:
                return None
            process, connection, inherited = self.waiting
            usable = False
            try:
                ready = connection.poll()
                if process.is_alive():  # a dead one may never be heard of again
                    if not ready:
                        return None  # still importing; a later run can have it
                    connection.recv()
                    usable = inherited == _inherited()
            except (EOFError, OSError):
                pass  # it ended while it waited
            self.waiting = None
        if usable:
            return process, connection
        connection.close()  # ends the process, if it is still there
        return None

    def close(self):
        with self.lock:
            self.closed = True
            timer, waiting, self.waiting = self.timer, self.waiting, None
        if timer is not None:
            timer.cancel()
        if waiting is not None:
            _stop(*waiting[:2])
