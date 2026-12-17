"""ga-artifacts: canonical local file identity tool and overwrite change tracking (#35).

Provides ``artifact_stat(path | paths)`` with a single agreed hash convention:
``md5_16`` (first 16 hex chars of MD5) alongside ``b2_8`` (8-byte blake2b),
``size`` (bytes), and ``mtime`` / ``mtime_iso``. Tracks previously observed files
in this worker run so overwrites surface ``changed: true`` with ``previous``.
Also enriches successful ``file_write`` / ``file_patch`` results with ``size``
and ``mtime_iso`` so downstream roles can immediately spot file replacement.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import threading
from datetime import datetime

CHUNK_SIZE = 65536
MAX_BATCH = 50
FILE_TOOLS = frozenset(("file_write", "file_patch"))

TOOL = {
    "type": "function",
    "function": {
        "name": "artifact_stat",
        "description": (
            "Compute canonical file identity for one or more local files: size (bytes), mtime/mtime_iso, "
            "canonical hash md5_16 (md5[:16]), full md5, and b2_8 (blake2b-8). "
            "Detects if a previously inspected file changed/was overwritten during this session. "
            "Use this tool for cross-agent handoff verification so every teammate compares the same byte stream."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Single local file path (absolute or relative to workspace)."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": f"Optional list of file paths to stat in one batch (max {MAX_BATCH}).",
                },
            },
        },
    },
}


def _resolve(handler, raw_path: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return ""
    raw_path = raw_path.strip()
    getter = getattr(handler, "_get_abs_path", None)
    if callable(getter):
        try:
            return getter(raw_path)
        except Exception:
            pass
    base = getattr(handler, "cwd", None) or os.getcwd()
    return os.path.normpath(os.path.abspath(os.path.join(base, raw_path)))


def _mtime_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def stat_artifact(path: str, *, base_dir: str | None = None) -> dict:
    """Compute canonical file identity (single streaming pass for md5_16 + b2_8)."""
    if not isinstance(path, str) or not path.strip():
        return {"ok": False, "path": "", "exists": False, "error": "path is required"}
    abs_path = os.path.normpath(os.path.abspath(os.path.join(base_dir or os.getcwd(), path.strip())))
    if not os.path.exists(abs_path):
        return {"ok": False, "path": abs_path, "exists": False, "error": "file not found"}
    if os.path.isdir(abs_path):
        return {"ok": False, "path": abs_path, "exists": True, "is_dir": True, "error": "path is a directory"}
    try:
        st = os.stat(abs_path)
        h_md5 = hashlib.md5()
        h_b2 = hashlib.blake2b(digest_size=8)
        with open(abs_path, "rb") as fh:
            while True:
                chunk = fh.read(CHUNK_SIZE)
                if not chunk:
                    break
                h_md5.update(chunk)
                h_b2.update(chunk)
    except OSError as exc:
        return {"ok": False, "path": abs_path, "exists": True, "error": str(exc)}

    md5_hex = h_md5.hexdigest()
    md5_16 = md5_hex[:16]
    b2_8 = h_b2.hexdigest()
    return {
        "ok": True,
        "path": abs_path,
        "exists": True,
        "size": st.st_size,
        "mtime": round(st.st_mtime, 3),
        "mtime_ns": st.st_mtime_ns,
        "mtime_iso": _mtime_iso(st.st_mtime),
        "hash": md5_16,
        "hash_algo": "md5[:16]",
        "md5_16": md5_16,
        "md5": md5_hex,
        "b2_8": b2_8,
    }


def apply(ctx, config):
    tools = ctx.get("ga.tools") if ctx.has("ga.tools") else None
    if tools is None:
        return None

    lock = threading.Lock()
    seen: dict[str, dict] = {}

    def _check_and_record(info: dict) -> dict:
        if not info.get("ok"):
            return info
        key = os.path.normcase(info["path"])
        snap = {
            "size": info["size"],
            "mtime": info["mtime"],
            "mtime_ns": info["mtime_ns"],
            "mtime_iso": info["mtime_iso"],
            "md5_16": info.get("md5_16"),
        }
        with lock:
            prev = seen.get(key)
            seen[key] = snap
        out = {k: v for k, v in info.items() if k != "mtime_ns"}
        if prev is not None and (
            prev["size"] != snap["size"]
            or prev["mtime_ns"] != snap["mtime_ns"]
            or (prev.get("md5_16") and snap.get("md5_16") and prev["md5_16"] != snap["md5_16"])
        ):
            out["changed"] = True
            out["previous"] = {
                "size": prev["size"],
                "mtime_iso": prev["mtime_iso"],
                **({"md5_16": prev["md5_16"]} if prev.get("md5_16") else {}),
            }
        else:
            out["changed"] = False
        return out

    def artifact_stat(handler, args, response):
        StepOutcome = importlib.import_module("agent_loop").StepOutcome
        args = args if isinstance(args, dict) else {}
        base = getattr(handler, "cwd", None) or os.getcwd()
        raw_paths = args.get("paths")
        if isinstance(raw_paths, list) and raw_paths:
            items = []
            for p in raw_paths[:MAX_BATCH]:
                resolved = _resolve(handler, str(p)) if p is not None else ""
                items.append(_check_and_record(stat_artifact(resolved, base_dir=base)))
            payload = {
                "ok": all(it.get("ok") for it in items),
                "hash_algo": "md5[:16]",
                "items": items,
                "truncated": len(raw_paths) > MAX_BATCH,
            }
        else:
            raw = args.get("path")
            resolved = _resolve(handler, raw) if isinstance(raw, str) else ""
            payload = _check_and_record(stat_artifact(resolved, base_dir=base))
        msg = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return StepOutcome(msg, next_prompt="\n")

    artifact_stat.__name__ = "artifact_stat"

    def on_tool_after(g, nxt):
        try:
            name = g.get("tool_name") if isinstance(g, dict) else None
            if name in FILE_TOOLS:
                ret = g.get("ret")
                data = getattr(ret, "data", None)
                args = g.get("args") or {}
                handler = g.get("self")
                raw_path = args.get("path") if isinstance(args, dict) else None
                if isinstance(data, dict) and data.get("status") == "success" and isinstance(raw_path, str):
                    abs_path = _resolve(handler, raw_path)
                    if abs_path and os.path.isfile(abs_path):
                        st = os.stat(abs_path)
                        mtime_iso = _mtime_iso(st.st_mtime)
                        data.setdefault("size", st.st_size)
                        data.setdefault("mtime", round(st.st_mtime, 3))
                        data.setdefault("mtime_iso", mtime_iso)
                        key = os.path.normcase(abs_path)
                        with lock:
                            prev = seen.get(key)
                            seen[key] = {
                                "size": st.st_size,
                                "mtime": round(st.st_mtime, 3),
                                "mtime_ns": st.st_mtime_ns,
                                "mtime_iso": mtime_iso,
                                "md5_16": None,
                            }
                        if prev is not None and (prev["size"] != st.st_size or prev["mtime_ns"] != st.st_mtime_ns):
                            data.setdefault("overwritten", True)
        except Exception:
            pass
        return nxt(g)

    ctx.scope.add(tools.register(TOOL, artifact_stat))
    ctx.on("ga.tool_after", on_tool_after)
