"""Feishu long-connection receiver, run as a child process per channel.

lark's ws client keeps a module-level event loop and has no public stop, so
each channel runs it in its own process; stopping a channel kills it.
Credentials come from env (GAH_FEISHU_APP_ID / GAH_FEISHU_APP_SECRET), never
argv. Each received message is written to stdout as one JSON line; the parent
does filtering, dedup and replies.

The parent passes its pid in GAH_PARENT_PID. A harness that is killed or crashes
never gets to stop its channels, and this process would otherwise live on forever
and hold on to its Feishu connection, so it exits once that pid is gone.
"""
import json
import os
import sys
import threading
import time

_out = threading.Lock()


def emit(obj):
    with _out:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def _mentions(msg):
    """open_ids @-mentioned in a message ("" for entries without one, e.g. @all)."""
    return [getattr(getattr(m, "id", None), "open_id", "") or ""
            for m in getattr(msg, "mentions", None) or []]


def on_message(data):
    msg, sender = data.event.message, data.event.sender
    emit({"type": "message", "message_id": getattr(msg, "message_id", "") or "",
          "chat_id": msg.chat_id, "msg_type": msg.message_type,
          "content": msg.content,
          "root_id": getattr(msg, "root_id", "") or "",
          "thread_id": getattr(msg, "thread_id", "") or "",
          "chat_type": getattr(msg, "chat_type", "") or "",
          "mentions": _mentions(msg),
          "user": getattr(sender.sender_id, "open_id", "") or ""})


def _wait_parent_exit(pid):
    """Block until process ``pid`` has exited. Returns False when it cannot be watched."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        # A handle (not the pid) is held, so a recycled pid cannot keep us alive.
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            # 87 = ERROR_INVALID_PARAMETER: no such process (already gone).
            return ctypes.get_last_error() == 87
        try:
            return kernel32.WaitForSingleObject(handle, 0xFFFFFFFF) == 0  # WAIT_OBJECT_0
        finally:
            kernel32.CloseHandle(handle)
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass  # e.g. EPERM: it exists
        time.sleep(2)


def watch_parent(pid, on_exit=None):
    """Exit this process when the harness that spawned it is gone."""
    def run():
        try:
            gone = _wait_parent_exit(pid)
        except Exception:
            gone = False
        if gone:
            (on_exit or os._exit)(0)
    thread = threading.Thread(target=run, name="gah-parent-watch", daemon=True)
    thread.start()
    return thread


class _Fields:
    """A JSON object as attributes; as in lark's models, what the event leaves out is None."""

    def __init__(self, fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        return None


class _Handler:
    """Takes the events from lark's client in place of lark's own dispatcher."""

    def do_without_validation(self, payload):
        data = json.loads(payload, object_hook=_Fields)
        kind = getattr(data.header, "event_type", None)
        if kind != "im.message.receive_v1":
            raise ValueError(f"processor not found, type: {kind}")  # as lark's dispatcher does
        on_message(data)

    _do_without_validation = do_without_validation  # what newer versions call


def _connection_only():
    """lark's long-connection client without the rest of lark.

    ``import lark_oapi`` loads the models of every Feishu API, about 10,000 modules: 8 to 19 s and
    150 MB per channel, against 0.5 s and 27 MB this way. The client needs the dispatcher only for
    a type annotation, so these three modules are put in place without being run.
    """
    import importlib.util
    for name in ("lark_oapi", "lark_oapi.event", "lark_oapi.event.dispatcher_handler"):
        module = importlib.util.module_from_spec(importlib.util.find_spec(name))
        sys.modules[name] = module
    module.EventDispatcherHandler = _Handler
    from lark_oapi.core.enum import LogLevel
    from lark_oapi.ws.client import Client
    used = {name for member in vars(Client).values() if hasattr(member, "__code__")
            for name in member.__code__.co_names}
    if not used & {"do_without_validation", "_do_without_validation"}:
        raise ImportError("its client hands over events in another way")
    return Client, _Handler(), LogLevel.INFO


def _load():
    """lark's client class, a handler for its events and the log level."""
    try:
        return _connection_only()
    except Exception as e:  # not installed, or a version that is built differently
        reason = f"{type(e).__name__}: {e}"
    for name in [n for n in sys.modules if n.split(".")[0] == "lark_oapi"]:
        del sys.modules[name]
    import lark_oapi as lark
    emit({"type": "log", "level": "info", "text": f"loaded all of lark-oapi ({reason})"})
    handler = lark.EventDispatcherHandler.builder("", "") \
        .register_p2_im_message_receive_v1(on_message).build()
    return lark.ws.Client, handler, lark.LogLevel.INFO


def main():
    parent = os.environ.get("GAH_PARENT_PID", "")
    if parent.isdigit() and int(parent) > 0:
        watch_parent(int(parent))
    app_id = os.environ.get("GAH_FEISHU_APP_ID", "")
    app_secret = os.environ.get("GAH_FEISHU_APP_SECRET", "")
    try:
        client, handler, level = _load()
    except ImportError:
        emit({"type": "fatal", "text": "lark-oapi is not installed"})
        return 2
    emit({"type": "log", "level": "info", "text": "connecting to Feishu"})
    try:
        client(app_id, app_secret, event_handler=handler, log_level=level).start()
    except Exception as e:
        emit({"type": "fatal", "text": f"{type(e).__name__}: {e}"})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
