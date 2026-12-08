"""Isolated reflect script process. Only the supervisor reads/writes the IPC directory.

Script stdout is discarded by the caller and stderr goes to ``runner.err`` in the IPC
directory; neither can corrupt the protocol.

IPC files are swapped in with ``os.replace``. On Windows replacing (or opening) a file
while the other process has it open fails with PermissionError (WinError 5 / Errno 13),
so every read treats OSError as "not ready yet" and every replace is retried briefly.
There is deliberately no model/session access here. This is isolation, NOT a sandbox.
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

MAX_TEXT = 20_000
REPLACE_RETRY = 5.0  # seconds; bounded retry for a destination briefly held open by the peer


def replace_retry(src, dst, timeout=REPLACE_RETRY):
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(src, dst)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def read_json(path):
    """Parsed body, or None while the file is missing or briefly locked by the peer."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_reply(directory, reply):
    tmp = directory / "response.tmp"
    tmp.write_text(json.dumps(reply, ensure_ascii=False), encoding="utf-8")
    replace_retry(tmp, directory / "response.json")


def main(directory, path, state):
    sys.path.insert(0, str(path.parent))
    os.chdir(path.parent)
    module, stamp, args = None, None, []
    seen = 0

    def load():
        nonlocal module, stamp
        current = (path.stat().st_mtime_ns, path.stat().st_size)
        if module is not None and current == stamp:
            return
        spec = importlib.util.spec_from_file_location("reflect_script", path)
        candidate = importlib.util.module_from_spec(spec)
        # Compile from source rather than a timestamp-based .pyc (same-second edits).
        sys.modules["reflect_script"] = candidate
        exec(compile(path.read_bytes(), str(path), "exec"), candidate.__dict__)
        if not callable(getattr(candidate, "check", None)):
            raise ValueError("script must define check()")
        if callable(getattr(candidate, "init", None)):
            candidate.init(args)
        module, stamp = candidate, current

    while True:
        body = read_json(directory / "request.json")
        if not isinstance(body, dict) or body.get("seq") in (None, seen):
            time.sleep(0.1)
            continue
        seen = state["seq"] = body["seq"]
        try:
            op = body["op"]
            value = None
            if op == "init":
                args = body.get("args", [])
                load()
            elif op == "check":
                load()  # Reload only between turns; on_done uses the triggering module.
                value = module.check()
                if value is not None and not isinstance(value, str):
                    raise ValueError("check() must return text, an empty string/None, or '/exit'")
                if value and len(value) > MAX_TEXT:
                    raise ValueError(f"check() text exceeds {MAX_TEXT} characters")
            elif op == "done":
                callback = getattr(module, "on_done", None)
                if callable(callback):
                    callback(body.get("result", ""))
            else:
                raise ValueError("unknown reflect command")
            interval = float(getattr(module, "INTERVAL", 5))
            if not math.isfinite(interval):
                raise ValueError("INTERVAL must be finite")
            reply = {"seq": seen, "value": value, "interval": max(1, min(interval, 86400)),
                     "once": bool(getattr(module, "ONCE", False))}
        except BaseException:
            reply = {"seq": seen, "error": traceback.format_exc()[-4000:]}
        write_reply(directory, reply)
        if "error" in reply:
            return


def run():
    directory, path = Path(sys.argv[1]), Path(sys.argv[2])
    state = {"seq": None}
    try:
        main(directory, path, state)
    except BaseException as error:
        if isinstance(error, SystemExit) and not error.code:
            raise
        text = traceback.format_exc()
        sys.stderr.write("reflect runner crashed:\n" + text)
        sys.stderr.flush()
        if state["seq"] is not None:
            try:  # Let the supervisor report the real cause instead of a bare exit code.
                write_reply(directory, {"seq": state["seq"], "error": text[-4000:]})
            except BaseException:
                pass
        raise SystemExit(1)


if __name__ == "__main__":
    run()
