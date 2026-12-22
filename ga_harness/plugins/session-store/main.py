import logging
import os
import threading

from ga_harness import ownerlock, paths
from ga_harness.sessions import Sessions

log = logging.getLogger(__name__)


def apply(ctx, config):
    """Chat history lives per GenericAgent folder (see ga_harness.paths.session_db), so
    switching folders shows that folder's own conversations. An explicit ``file`` or
    $GAH_SESSION_DB still pins one database."""
    config = config or {}
    path = config.get("file") or os.environ.get("GAH_SESSION_DB")
    if not path:
        path = paths.session_db(config.get("ga_root") or os.environ.get("GA_ROOT"))
        path.parent.mkdir(parents=True, exist_ok=True)
    # One host per database: a second host would mark the first host's live runs
    # interrupted while their workers keep running. Waits briefly for a host that is
    # still shutting down; the OS drops the lock when a host is killed.
    lock = ownerlock.acquire(path, wait=float(config.get("owner_wait", 15)))
    try:
        sessions = Sessions(ctx.get("ga.agent"), path)
        ctx.provide("sessions", sessions)
    except BaseException:
        lock.release()
        raise
    # Old chats still stored as one JSON column slow every read of their row; move them in
    # the background once startup has settled, one chat per transaction.
    stop = threading.Event()
    worker = threading.Thread(target=_migrate, args=(sessions, stop, float(config.get("migrate_delay", 20))),
                              name="gah-session-migrate", daemon=True)
    worker.start()

    def close():
        stop.set()
        worker.join(timeout=10)   # at most one chat's transaction to finish
        lock.release()
    return close


def _migrate(sessions, stop, delay):
    if stop.wait(delay):
        return
    try:
        sessions.migrate_legacy(stop)
        if not stop.is_set():
            sessions.pack_history(stop)
    except Exception:
        log.warning("chat history migration stopped", exc_info=True)
