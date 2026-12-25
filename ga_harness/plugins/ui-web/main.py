"""ui-web: local browser frontend (stdlib only).

Serves the built React page plus a tiny JSON/SSE API on 127.0.0.1 (another bind address only
if the config sets ``host``). One agent, one task at a time, any number of browser tabs.

  GET  /              the page
  GET  /api/state     {"running": bool, "messages": [{"role", "text", "status"}]}
  GET  /api/events    SSE: snapshot | start | chunk | turn | done | ping
                      (turn = {"index", "turn"} built from ga-events; frontends never parse text)
  POST /api/run       {"task": "..."}  -> 202, or 409 while a task is running
  POST /api/abort     -> 202 (no-op when idle)

Web plugins: ordinary plugins that inject ``web.host`` and call
``host.register(name, script=, style=, head=, routes=)``. Their assets are served under
``/web/<name>/`` and their routes under ``/api/p/<name>/<path>``; the page loads them at
runtime (``GAH.define`` in the browser) and drops them again when they are withdrawn.

Config: host (127.0.0.1), port (0 = any free port, the default, reusing the last one when
it is still free so browser storage keeps its origin; external access goes through
plugins such as web-lan/web-tailscale on their own user-chosen ports), open_browser (true), token, ready_file,
allowed_origins (extra browser origins allowed to POST, e.g. a tunnel/reverse-proxy URL),
allow_no_token (false; binding a non-loopback host without a token is refused unless true).
Environment overrides for embedding (the desktop shell sets these):
  GAH_WEB_PORT, GAH_WEB_OPEN_BROWSER (0/1), GAH_WEB_TOKEN (require this token; the page is
  entered via ``/?gah_token=...`` (reusable) which sets an HttpOnly cookie valid 30 days,
  renewed on each page load; the token itself never expires), GAH_WEB_READY_FILE
  (JSON {"url", "pid"} written atomically once listening; never contains the token),
  GAH_WEB_TOKEN_FILE (token changes made at runtime via ``set_token``, e.g. a plugin's
  "reset token", are written here so the embedder can reuse them on its next start),
  GAH_WEB_EXIT_ON_STDIN_EOF=1 (stop when the parent closes stdin, e.g. it crashed),
  GAH_WEB_ALLOWED_ORIGINS (comma-separated, added to allowed_origins), GAH_WEB_ALLOW_NO_TOKEN=1,
  GAH_WEB_HOST (bind address, e.g. 0.0.0.0 in a container; overrides config host).
External access: plugins use ``web.host.allow_origin(url)`` (returns an undo callable),
``web.host.access()`` and ``web.host.set_token()``; see WebHost.
Ctrl+C in the terminal aborts a running task and stops the server.
"""
import collections
import copy
import hashlib
import ipaddress
import os
import secrets
import sys
import html
import json
import logging
import queue
import re
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import quote, urlsplit

from ga_harness import model_keys, paths, presets, uploads
from ga_harness.message_summary import (OUTLINE_TEXT, MessageTail, accumulate_stats as _accumulate_stats,
                                        clip_outline as _clip_outline, page_stub as _page_stub,
                                        text_digest as _text_digest)
from ga_harness.sessions import EFFORTS, apply_effort, default_effort
from ga_harness.startup import progress

from .handler import _Handler, _asset_url, _clip
from .session_rows import SessionRows

EVENTS = ("turn.start", "assistant.delta", "assistant.text", "tool.call", "tool.result", "turn.end", "usage", "usage.total", "llm.start", "llm.timed", "llm.prompt",
          "assistant.audience")
USAGE_KEYS = ("input", "cache_read", "cache_write", "output")
PROMPT_KEYS = ("kind", "chars", "injected", "text")


# The recorded prompt of a turn runs to tens of KiB and only the Trace view shows it, on
# demand. Pages get turns without it (``has_text`` says one is stored); the stored transcript
# keeps it, and web-trace serves it per turn. These return copies: the inputs are shared with
# storage and with other subscribers.
#
# Tool results and arguments get the same treatment: a long session carries thousands of
# them and a page only shows one when its row is opened. A result longer than
# TOOL_DATA_INLINE is sent as its first TOOL_DATA_PREVIEW characters with ``data_lazy`` and
# ``data_chars`` (full length); arguments longer than TOOL_ARGS_INLINE are sent as a compact
# preview (preserving receipt summary keys when a dict) with ``args_lazy`` and ``args_chars``.
# ``/api/tool-data`` serves the rest. ask_user payloads and conductor_say/swarm_report speech stay whole.
TOOL_DATA_INLINE = 400
TOOL_DATA_PREVIEW = 300
TOOL_ARGS_INLINE = 400
TOOL_ARGS_PREVIEW = 300
TOOL_ARGS_KEY_PREVIEW = 160
TOOL_ARGS_FULL_NAMES = frozenset({"ask_user", "conductor_say", "swarm_report", "swarm_ask_user"})
TOOL_ARGS_SUMMARY_KEYS = ("path", "file", "type", "cwd", "start", "count", "tabs_only", "url", "command", "query", "pattern")

# When an assistant message already carries structured ``turns``, its raw ``text`` duplicates
# the turns/tool transcript. Exact duplicates of the last turn's reply are dropped; other long
# raw transcripts are sent as a preview with ``text_lazy`` / ``text_chars`` and can be fetched
# on demand via ``GET /api/messages?...&full_text=1``.
MESSAGE_TEXT_INLINE = 400
MESSAGE_TEXT_PREVIEW = 300


def _tool_text(data):
    if isinstance(data, str):
        return data
    try:
        return json.dumps(data, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(data)


def _clip_arg_value(value, limit):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:limit] if len(value) > limit else value
    text = _tool_text(value)
    return text[:limit] if len(text) > limit else value


def _preview_args(args):
    """Compact preview of oversized tool arguments; keeps receipt keys intact for dict args."""
    if not isinstance(args, dict):
        return _tool_text(args)[:TOOL_ARGS_PREVIEW]
    preview = {}
    budget = TOOL_ARGS_PREVIEW
    ordered = [k for k in TOOL_ARGS_SUMMARY_KEYS if k in args] + [k for k in args if k not in TOOL_ARGS_SUMMARY_KEYS]
    for key in ordered:
        val = args[key]
        if key in TOOL_ARGS_SUMMARY_KEYS:
            clipped = _clip_arg_value(val, TOOL_ARGS_KEY_PREVIEW)
            preview[key] = clipped
            budget = max(0, budget - len(_tool_text(clipped)))
        elif budget > 0 and len(preview) < 12:
            limit = min(TOOL_ARGS_KEY_PREVIEW, budget)
            clipped = _clip_arg_value(val, limit)
            preview[key] = clipped
            budget = max(0, budget - len(_tool_text(clipped)))
        else:
            break
    return preview


def _slim_tool(tool):
    if not isinstance(tool, dict):
        return tool
    short_name = str(tool.get("name") or "").split(".")[-1]
    out = tool
    if out.get("data") is not None and not out.get("data_lazy") and short_name != "ask_user":
        text = _tool_text(out["data"])
        if len(text) > TOOL_DATA_INLINE:
            out = dict(out, data=text[:TOOL_DATA_PREVIEW], data_lazy=True, data_chars=len(text))
    if out.get("args") is not None and not out.get("args_lazy") and short_name not in TOOL_ARGS_FULL_NAMES:
        raw_args = _tool_text(out["args"])
        if len(raw_args) > TOOL_ARGS_INLINE:
            out = dict(out, args=_preview_args(out["args"]), args_lazy=True, args_chars=len(raw_args))
    return out


def _slim_turn(turn):
    if not isinstance(turn, dict):
        return turn
    out = turn
    prompt = turn.get("prompt")
    if isinstance(prompt, dict) and "text" in prompt:
        slim = {k: v for k, v in prompt.items() if k != "text"}
        if prompt["text"] is not None:
            slim["has_text"] = True
        out = dict(out, prompt=slim)
    tools = turn.get("tools")
    if isinstance(tools, list):
        slim_tools = [_slim_tool(t) for t in tools]
        if any(a is not b for a, b in zip(slim_tools, tools)):
            out = dict(out, tools=slim_tools)
    return out


def _turns_have_content(turns):
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        if turn.get("reply") or turn.get("tools") or turn.get("thinking") or turn.get("summary"):
            return True
    return False


def _slim_message(message, *, keep_text=False):
    if not isinstance(message, dict):
        return message
    turns = message.get("turns")
    if not isinstance(turns, list):
        return message
    slim = [_slim_turn(t) for t in turns]
    out = message if all(a is b for a, b in zip(slim, turns)) else dict(message, turns=slim)
    if (not keep_text and out.get("role") == "assistant" and not out.get("partial")
            and not out.get("text_lazy") and _turns_have_content(turns)):
        text = out.get("text")
        if isinstance(text, str) and len(text) > MESSAGE_TEXT_INLINE:
            last_reply = next(
                (t.get("reply") for t in reversed(turns) if isinstance(t, dict) and isinstance(t.get("reply"), str) and t.get("reply").strip()),
                "",
            )
            if last_reply and text.strip() == last_reply.strip():
                out = dict(out, text="")
            else:
                out = dict(out, text=text[:MESSAGE_TEXT_PREVIEW], text_lazy=True, text_chars=len(text))
    return out


def _page_message(message, *, keep_text=False):
    """Hash the original text, even if the wire copy elides a duplicate reply."""
    slim = _slim_message(message, keep_text=keep_text)
    if not isinstance(message, dict) or (digest := _text_digest(message)) is None:
        return slim
    return dict(slim, text_digest=digest)


def _slim_messages(messages, *, keep_text=False):
    return [_page_message(m, keep_text=keep_text) for m in messages] if isinstance(messages, list) else messages


# A snapshot carries one tail page with absolute coordinates, not a transcript of
# previews. Older bodies and navigation outlines are separate range requests.
# In addition to the item cap (MESSAGES_FULL_TAIL), snapshots enforce a per-message and total
# byte budget so a burst of huge replies cannot stall remote /api/state or select transfers.
MESSAGES_FULL_TAIL = 12
SNAPSHOT_TAIL = MessageTail(MESSAGES_FULL_TAIL)
MESSAGES_FULL_BYTES = 256 * 1024
MESSAGE_FULL_MAX_BYTES = 128 * 1024
MESSAGES_PAGE_MAX = 200
MESSAGES_FULL_TEXT_MAX = 10


def _json_bytes(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _outline_turn(turn):
    if not isinstance(turn, dict):
        return turn
    out = {k: v for k, v in turn.items() if k not in ("thinking", "prompt", "tools")}
    for key in ("summary", "reply"):
        if key in out:
            out[key] = _clip_outline(out[key])
    tools = turn.get("tools")
    if isinstance(tools, list):
        out["tools"] = [{k: v for k, v in t.items()
                         if k not in ("data", "args", "data_lazy", "data_chars", "args_lazy", "args_chars")}
                        if isinstance(t, dict) else t for t in tools]
    return out


def _outline_message(message):
    if not isinstance(message, dict):
        return message
    if message.get("partial"):
        # Stored message heads keep full text so snapshot hooks (e.g. worldline hashing)
        # see the real transcript; clip long assistant text right before sending to pages.
        if message.get("role") == "assistant":
            text = message.get("text")
            clipped = _clip_outline(text)
            if clipped is not text or "text_lazy" in message or "text_chars" in message:
                out = {k: v for k, v in message.items() if k not in ("text_lazy", "text_chars")}
                out["text"] = clipped
                return out
        return message
    out = {k: v for k, v in message.items() if k not in ("text_lazy", "text_chars")}
    out["partial"] = True
    if isinstance(message.get("turns"), list):
        out["turns"] = [_outline_turn(t) for t in message["turns"]]
    if message.get("role") == "assistant":
        out["text"] = _clip_outline(message.get("text"))
    return out


def _outline_messages(messages, tail=MESSAGES_FULL_TAIL,
                      max_bytes=MESSAGES_FULL_BYTES,
                      max_item_bytes=MESSAGE_FULL_MAX_BYTES):
    """Pages' transcript: the newest ``tail`` messages whole within byte budgets, older/oversized ones as outlines."""
    if not isinstance(messages, list) or not messages:
        return messages
    cut = max(0, len(messages) - max(0, tail))
    out = [_page_stub(m) for m in messages[:cut]]
    tail_items = messages[cut:]
    kept = [None] * len(tail_items)
    used = 0
    budget_full = False
    for i in range(len(tail_items) - 1, -1, -1):
        m = tail_items[i]
        if not isinstance(m, dict) or m.get("partial"):
            kept[i] = _outline_message(m) if isinstance(m, dict) else m
            continue
        if m.get("status") == "running":
            kept[i] = m
            used += _json_bytes(m)
            continue
        if budget_full:
            kept[i] = _outline_message(m)
            continue
        size = _json_bytes(m)
        if max_item_bytes is not None and size > max_item_bytes and m.get("role") == "assistant":
            kept[i] = _outline_message(m)
            continue
        if max_bytes is not None and used + size > max_bytes:
            budget_full = True
            kept[i] = _outline_message(m)
            continue
        kept[i] = m
        used += size
    return out + kept


def _snapshot_messages(messages):
    if not isinstance(messages, list):
        return messages
    # Do not visit old tool payloads or trim text before deriving the page identities.
    cut = max(0, len(messages) - MESSAGES_FULL_TAIL)
    history = [_page_stub(m) for m in messages[:cut]]
    return history + _outline_messages(_slim_messages(messages[cut:]))


def _tail_page(data):
    """Normalize both full (legacy/events) and already windowed (DB/live) transcripts."""
    items = data.get("messages")
    if isinstance(items, list):
        total = data.get("messages_total", len(items))
        tail = items[-MESSAGES_FULL_TAIL:]
        if total > len(tail):
            start = total - len(tail)
            if len(items) == total and "history_stats" not in data:
                data["history_stats"] = _accumulate_stats(items[:start], end=start)
            data.update(messages_start=start, messages_total=total, messages=tail)
        else:
            # A complete transcript keeps the original snapshot/event shape.
            data.pop("messages_start", None)
            data.pop("messages_total", None)
            data.pop("history_stats", None)
    return data


def _slim_event(data):
    """A run event as sent to pages: same envelope, prompt text left out."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    if "messages" in out:
        _tail_page(out)
        out["messages"] = _snapshot_messages(out["messages"])
    if "message" in out:
        out["message"] = _slim_message(out["message"])
    patch = out.get("patch")
    if isinstance(patch, dict) and "turn" in patch:
        out["patch"] = dict(patch, turn=_slim_turn(patch["turn"]))
    return out
# SSE replay window for reconnecting pages; past it they get a full snapshot instead.
BACKLOG_EVENTS = 5000
BACKLOG_BYTES = 4 * 1024 * 1024
# Per-client cap on events queued but not yet written to the socket. A stalled connection
# (suspended tab, dead VPN link without a reset) blocks its writer thread while broadcasts
# keep queueing, which used to grow without bound. Both limits exceed a full backlog replay,
# so a resuming client always fits; a client over either limit is disconnected and
# reconnects into a resume or a fresh snapshot.
CLIENT_QUEUE_EVENTS = 2 * BACKLOG_EVENTS
CLIENT_QUEUE_BYTES = 4 * BACKLOG_BYTES
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ASSET_TYPES = {"script": "text/javascript; charset=utf-8", "head": "text/javascript; charset=utf-8",
               "style": "text/css; charset=utf-8"}
FILE_TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
              "json": "application/json; charset=utf-8", "svg": "image/svg+xml",
              "html": "text/html; charset=utf-8"}
ASSET_FILES = {"script": "client.js", "head": "head.js", "style": "client.css"}
WILDCARD_HOSTS = ("", "0.0.0.0", "::")
LOOPBACK_NAMES = ("localhost", "127.0.0.1", "::1")


def normalize_origin(value):
    """``scheme://host[:port]`` (lower-case, default port dropped), or None if not an http(s) origin."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != (443 if scheme == "https" else 80):
        host = f"{host}:{port}"
    return f"{scheme}://{host}"


def _origin_list(value):
    if isinstance(value, str):
        value = value.split(",")
    out = []
    for item in value or ():
        origin = normalize_origin(item)
        if item and str(item).strip() and origin is None:
            raise ValueError(f"ui-web: invalid allowed origin: {item!r}")
        if origin and origin not in out:
            out.append(origin)
    return out


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_loopback(host):
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _peek_pipe_until_closed(stream, interval=0.5):
    """Wait for EOF on a Windows stdin pipe without a blocking ReadFile.

    A thread parked in a synchronous ReadFile on the inherited stdin pipe makes every
    ``multiprocessing`` spawn child hang during interpreter start-up (the child's own
    stdin probing waits on the same pipe), which froze run starts under the desktop shell.
    Polling with PeekNamedPipe never holds the pipe. Returns False when not applicable
    (non-Windows or stdin is not a pipe) so the caller falls back to blocking reads.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        fd = stream.fileno()
        handle = msvcrt.get_osfhandle(fd)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetFileType.argtypes = [wintypes.HANDLE]
        kernel32.GetFileType.restype = wintypes.DWORD
        if kernel32.GetFileType(handle) != 3:      # FILE_TYPE_PIPE
            return False
        peek = kernel32.PeekNamedPipe
        peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                         ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        peek.restype = wintypes.BOOL
    except (OSError, ValueError, AttributeError, ImportError):
        return False
    avail = wintypes.DWORD()
    while True:
        if not peek(handle, None, 0, None, ctypes.byref(avail), None):
            return True                             # broken pipe: parent went away
        if avail.value:
            if not os.read(fd, avail.value):        # data is ready, so this cannot block
                return True
            continue
        time.sleep(interval)


DESKTOP_KINDS = ("overlay", "window")
DESKTOP_ANCHORS = ("top", "top-left", "top-right", "bottom", "bottom-left", "bottom-right", "center")


def _desktop_windows(name, desktop, files):
    """Validate ``register(desktop=[...])``: windows the desktop shell opens for a web plugin.

    Each entry is a dict with ``id`` and ``page`` (an ``.html`` name from ``files``), plus optional
    ``kind`` ("overlay": frameless transparent always-on-top pill sized by the page; "window": a
    normal window opened on demand), ``title``, ``width``/``height``, ``anchor`` (overlay start
    position), ``focusable``, ``tray`` (menu label that opens it) and ``data`` (small JSON value
    handed to the page). Browsers ignore all of it; only the desktop shell reads it.
    """
    out, seen = [], set()
    for raw in desktop or ():
        if not isinstance(raw, dict):
            raise ValueError(f"{name}: desktop window must be a dict")
        unknown = set(raw) - {"id", "page", "kind", "title", "width", "height", "anchor", "focusable", "tray", "data"}
        if unknown:
            raise ValueError(f"{name}: unknown desktop window keys {sorted(unknown)}")
        wid, page = str(raw.get("id", "")), str(raw.get("page", ""))
        if not re.match(r"^[a-z0-9][a-z0-9-]{0,31}$", wid) or wid in seen:
            raise ValueError(f"{name}: invalid desktop window id {wid!r}")
        if page not in files or not page.endswith(".html"):
            raise ValueError(f"{name}: desktop page {page!r} must be an .html entry of files")
        kind = raw.get("kind", "overlay")
        anchor = raw.get("anchor", "top")
        if kind not in DESKTOP_KINDS or anchor not in DESKTOP_ANCHORS:
            raise ValueError(f"{name}: invalid desktop window kind/anchor")
        default = (240, 48) if kind == "overlay" else (480, 640)
        item = {"id": wid, "page": page, "kind": kind, "anchor": anchor,
                "title": str(raw.get("title") or name)[:80],
                "width": max(40, min(1600, int(raw.get("width") or default[0]))),
                "height": max(24, min(1200, int(raw.get("height") or default[1]))),
                "focusable": bool(raw.get("focusable", kind == "window"))}
        if raw.get("tray"):
            item["tray"] = str(raw["tray"])[:40]
        if raw.get("data") is not None:
            data = json.loads(json.dumps(raw["data"]))
            if len(json.dumps(data)) > 8192:
                raise ValueError(f"{name}: desktop window data is too large")
            item["data"] = data
        seen.add(wid)
        out.append(item)
    return out


class WebHost:
    """Registry of browser-side plugins (the ``web.host`` capability)."""

    def __init__(self, frontend):
        self.frontend = frontend
        self.lock = threading.Lock()
        self.items = {}
        self.seq = 0
        self.sites = {}   # capability -> directory served at /api/site/<cap>/

    def register(self, name, *, script=None, style=None, head=None, routes=None, files=None, order=100, desktop=None):
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"invalid web plugin name: {name!r}")
        assets = {}
        for kind, path in (("script", script), ("style", style), ("head", head)):
            if path is not None:
                path = Path(path)
                if not path.is_file():
                    raise FileNotFoundError(f"{name}: {kind} asset not found: {path}")
                assets[kind] = path
        extra = {}
        for fname, path in (files or {}).items():  # lazily loaded extras: /web/<name>/<fname>
            path = Path(path)
            if not re.match(r"^[A-Za-z0-9._-]+\.(js|css|json|svg|html)$", str(fname)) or fname in ASSET_FILES.values() or not path.is_file():
                raise ValueError(f"{name}: invalid file asset {fname!r}")
            extra[fname] = path
        table = {}
        for key, fn in (routes or {}).items():
            method, sub = key
            method = str(method).upper()
            if method not in ("GET", "POST") or not callable(fn):
                raise ValueError(f"{name}: invalid route {key!r}")
            table[(method, str(sub).strip("/"))] = fn
        windows = _desktop_windows(name, desktop, extra)
        with self.lock:
            if name in self.items:
                raise ValueError(f"web plugin already registered: {name}")
            self.seq += 1
            item = {"name": name, "assets": assets, "files": extra, "routes": table, "order": int(order),
                    "rev": self.seq, "desktop": windows}
            self.items[name] = item
        self.frontend.web_plugins_changed()

        def unregister():
            with self.lock:
                if self.items.get(name) is not item:
                    return
                del self.items[name]
            self.frontend.web_plugins_changed()
        return unregister

    def emit(self, name, kind, data=None):
        """Push ``{plugin, kind, data}`` to every page (``api.on(kind)`` in the browser)."""
        self.frontend.broadcast("plugin", {"plugin": name, "kind": kind, "data": data})

    def manifest(self):
        with self.lock:
            items = sorted(self.items.values(), key=lambda i: (i["order"], i["name"]))
            out = []
            for i in items:
                m = {"name": i["name"], "rev": i["rev"],
                     **{k: _asset_url(f"/web/{i['name']}/{ASSET_FILES[k]}", path)
                        for k, path in i["assets"].items()}}
                if i["desktop"]:
                    m["desktop"] = [{**{k: v for k, v in w.items() if k != "page"},
                                     "url": f"/web/{i['name']}/{w['page']}?v={i['rev']}"} for w in i["desktop"]]
                out.append(m)
            return out

    def asset(self, name, filename):
        with self.lock:
            item = self.items.get(name)
        if item:
            if filename in item["files"]:
                return item["files"][filename], FILE_TYPES[filename.rsplit(".", 1)[1]]
            for kind, fname in ASSET_FILES.items():
                if fname == filename and kind in item["assets"]:
                    return item["assets"][kind], ASSET_TYPES[kind]
        return None

    def route(self, name, method, sub):
        with self.lock:
            item = self.items.get(name)
        return item and item["routes"].get((method, sub.strip("/")))

    def site(self, root):
        """URL prefix (``/api/site/<cap>/``) serving files under directory ``root`` without the login cookie.

        For sandboxed previews (HTML pages with relative scripts/styles/images): the unguessable
        capability is the credential, responses carry a ``sandbox`` CSP (opaque origin, no API access)
        and paths are fenced to ``root``. Capabilities live until the server stops.
        """
        root = Path(root).resolve()
        if not root.is_dir():
            raise NotADirectoryError(str(root))
        with self.lock:
            for cap, path in self.sites.items():
                if path == root:
                    return f"/api/site/{cap}/"
            if len(self.sites) >= 256:
                self.sites.pop(next(iter(self.sites)))
            cap = secrets.token_urlsafe(24)
            self.sites[cap] = root
        return f"/api/site/{cap}/"

    def site_root(self, cap):
        with self.lock:
            return self.sites.get(cap)

    def head_html(self):
        out = []
        for m in self.manifest():
            if "style" in m:
                out.append(f'<link rel="stylesheet" href="{html.escape(m["style"])}" data-gah-plugin="{m["name"]}">')
            if "head" in m:
                out.append(f'<script src="{html.escape(m["head"])}" data-gah-plugin="{m["name"]}"></script>')
        return "\n".join(out)

    # ---- external access (for tunnel / reverse-proxy / LAN plugins) ----
    def allow_origin(self, origin):
        """Let ``origin`` (an http(s) URL; path ignored) POST to the API. Returns an undo callable."""
        return self.frontend.add_origin(origin)

    def origins(self):
        return self.frontend.origins()

    def access(self):
        """Non-secret access facts: bind host/port, local url, token_required, allowed origins."""
        fe = self.frontend
        return {"host": fe.host, "port": fe.bound_port, "url": fe.url, "loopback": fe.loopback_only,
                "token_required": bool(fe.token), "origins": fe.origins()}

    def entry_url(self, base=None, name=None):
        """``base`` (default: the local url) with the one-time ``?gah_token=`` entry query. Contains the
        token: the one of remote entry ``name`` when it has its own, else the main one."""
        base = (base or self.frontend.url or "").split("?", 1)[0].split("#", 1)[0]
        if base and not base.endswith("/"):
            base += "/"
        token = self.frontend.token and (self.frontend.access_token(name) or self.frontend.token)
        return base + (f"?gah_token={quote(token, safe='')}" if token else "")

    def set_token(self, token):
        """Replace the MAIN access token: signs out every client, including the local window and
        anything started with it (workers, the desktop shell). Remote entries should not use this
        to revoke their own visitors; see ``set_access_token``."""
        return self.frontend.set_token(token)

    def set_access_token(self, name, token):
        """Set, replace or (empty) drop the extra token of one remote entry, e.g. ``"tailscale"``.
        Only clients that signed in with that entry's link are affected; the main token stays."""
        return self.frontend.set_access_token(name, token)


PORT_FILE = "ui-web-port.json"


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second socket bind a port another server is already
    # listening on, so reusing the remembered port could silently share it; keep it off there.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        # HTTPServer would also look up the full name of the host: 0.5 s of a start on Windows,
        # for a name that nothing here uses.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _port_file():
    return paths.home() / PORT_FILE


def _remembered_port(host):
    """The port this host bound last time, or 0. Browser storage (theme, language, drafts...)
    is per origin, so a fresh random port on every start would look like a reset."""
    try:
        port = int(json.loads(_port_file().read_text(encoding="utf-8")).get(str(host), 0))
    except Exception:
        return 0
    return port if 1024 <= port <= 65535 else 0


def _remember_port(host, port):
    try:
        path = _port_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        if data.get(str(host)) == port:
            return
        data[str(host)] = port
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


class WebFrontend:
    def __init__(self, ctx, config):
        self.ctx = ctx
        env = os.environ
        # GAH_WEB_HOST (e.g. 0.0.0.0 in a container) overrides the configured bind address.
        self.host = env.get("GAH_WEB_HOST") or config.get("host", "127.0.0.1")
        self.port = int(env.get("GAH_WEB_PORT") or config.get("port", 0))
        flag = env.get("GAH_WEB_OPEN_BROWSER")
        self.open_browser = (bool(config.get("open_browser", True)) if flag is None
                             else flag.strip().lower() not in ("", "0", "false", "no"))
        self.token = env.get("GAH_WEB_TOKEN") or config.get("token") or None
        self._access_tokens = {}  # remote entry name -> its own token; see set_access_token
        flag = env.get("GAH_WEB_ALLOW_NO_TOKEN")
        self.allow_no_token = (bool(config.get("allow_no_token", False)) if flag is None
                               else flag.strip().lower() not in ("", "0", "false", "no"))
        self.loopback_only = _is_loopback(str(self.host).strip("[]").lower())
        if not self.loopback_only and not self.token and not self.allow_no_token:
            raise ValueError(f"ui-web: host {self.host!r} is reachable from other machines; "
                             "set a token (GAH_WEB_TOKEN) or allow_no_token = true")
        self._static_origins = _origin_list(config.get("allowed_origins")) + [
            o for o in _origin_list(env.get("GAH_WEB_ALLOWED_ORIGINS") or "")]
        self._runtime_origins = {}
        self.bound_port = None
        self.ready_file = env.get("GAH_WEB_READY_FILE") or config.get("ready_file") or None
        self.token_file = env.get("GAH_WEB_TOKEN_FILE") or None
        self.exit_on_stdin_eof = env.get("GAH_WEB_EXIT_ON_STDIN_EOF") == "1"
        console = ctx.get("console")    # ga-stdout captures sys.stdout; talk to the real one
        self.log = config.get("log") or (lambda *m: print(*m, file=console.out, flush=True) if console
                                         else print(*m, flush=True))
        # Re-entrant: a hot plugin change runs under this lock and its web
        # (un)registration broadcasts ``web.plugins`` from the same thread.
        self.lock = threading.RLock()
        self.sessions = ctx.get("sessions")
        self.runs = ctx.get("runs")
        self.models = ctx.get("models")
        self.plugins = ctx.get("plugin.manager")
        self.SNAPSHOT_TAIL = SNAPSHOT_TAIL
        self.messages = (
            self.sessions.current(tail=SNAPSHOT_TAIL if self.runs else None)["messages"]
            if self.sessions else []
        )
        self.persistence_error = None
        self.running = False
        self.aborting = False
        # session id -> {"model": catalog id, "effort": value} picked while that session ran;
        # applied when its run ends, so the change takes effect from the next message.
        self.queued = {}
        self.clients = set()
        self._clients_lock = threading.Lock()
        # Recent SSE events, so a reconnecting page replays what it missed instead of
        # downloading the whole snapshot again. A fresh epoch per process makes ids from an
        # earlier server instance fall back to a snapshot.
        self._epoch = os.urandom(4).hex()
        self.session_rows = SessionRows(self._epoch)
        self._rows_sent = f"{self._epoch}-0"  # list revision every event stream has by now
        self._seq = 0
        self._backlog = collections.deque()
        self._backlog_bytes = 0
        # Highest _seq skipped from _backlog per session_id when no SSE client was viewing it.
        # Lets subscribe() safely fall back to a snapshot if a reconnecting client missed skipped events.
        self._unbuffered_sids = {}
        self.server = None
        self.url = None
        self.stopped = threading.Event()
        self._timeout = None
        self.web = WebHost(self)
        if self.runs:
            for kind in ("run.started", "run.cancelling", "run.finished"):
                ctx.on(kind, lambda data, kind=kind: self.broadcast(kind, _slim_event(data)))
            ctx.on("run.event", self._on_run_event)
            ctx.on("run.finished", lambda data: self._apply_queued((data or {}).get("session_id")))

    def _on_run_event(self, data):
        self._broadcast("run.event", data, slim=True)

    @staticmethod
    def _wants_event(q, kind, event_sid, is_delta):
        if kind != "run.event":
            return True
        if is_delta and getattr(q, "skip_deltas", False):
            return False
        view_sid = getattr(q, "view_sid", None)
        if view_sid is None or not event_sid:
            return True
        return view_sid == event_sid

    def set_client_view(self, client_id, session_id):
        """Update the viewed session for an SSE client so only its run.event stream is pushed."""
        if not client_id or not session_id:
            return
        with self._clients_lock:
            for q in self.clients:
                if getattr(q, "client_id", None) == client_id:
                    q.view_sid = session_id

    def broadcast(self, kind, data):
        if kind == "snapshot" and not self._snapshot_turn():
            return
        self._broadcast(kind, data)

    # A snapshot holds the whole session list, so building, sending and drawing one costs far more
    # than the change that prompted it. Plugins send one on every change, which with several chats
    # at work means many a second: those that come close together go out as one.
    SNAPSHOT_GAP = 0.3  # seconds between two of them, at least
    SNAPSHOT_REST = 5  # ... and this many times what the last one took, on a busy machine
    _snapshot_next = 0.0
    _snapshot_due = False
    _snapshot_pusher = None

    def _snapshot_turn(self):
        """Whether a plugin's snapshot may go out now. If not, one of the then current state will."""
        with self._clients_lock:
            now = time.monotonic()
            if self._snapshot_pusher is None:
                if now >= self._snapshot_next:
                    self._snapshot_next = now + self.SNAPSHOT_GAP
                    return True
                pusher = threading.Thread(target=self._push_snapshots, daemon=True, name="web-snapshot")
                pusher.start()
                self._snapshot_pusher = pusher
            self._snapshot_due = True
            return False

    def _push_snapshots(self):
        while True:
            time.sleep(max(0.0, self._snapshot_next - time.monotonic()))
            with self._clients_lock:
                if not self._snapshot_due:
                    self._snapshot_pusher = None
                    return
                self._snapshot_due = False  # before the state is read: a later change asks again
            started = time.monotonic()
            try:
                self._broadcast("snapshot", self.snapshot())
            except Exception:
                logging.getLogger(__name__).debug("state snapshot failed", exc_info=True)
            took = time.monotonic() - started
            self._snapshot_next = started + max(self.SNAPSHOT_GAP, took * (1 + self.SNAPSHOT_REST))

    def web_plugins_changed(self):
        self.broadcast("web.plugins", self.web.manifest())

    # ---- state + fan-out ----
    def _broadcast(self, kind, data, *, slim=False):
        event_sid = data.get("session_id") if kind == "run.event" and isinstance(data, dict) else None
        is_delta = kind == "run.event" and isinstance(data, dict) and data.get("name") == "assistant.delta"
        if kind == "run.event":
            with self._clients_lock:
                has_target = any(self._wants_event(q, kind, event_sid, is_delta) for q in self.clients)
                if not has_target:
                    self._seq += 1
                    if event_sid:
                        self._unbuffered_sids[event_sid] = self._seq
                    return
        payload = _slim_event(data) if slim else data
        versioned = isinstance(payload, dict) and "sessions_rev" in payload

        def encode(obj):
            return f"event: {kind}\ndata: {json.dumps(obj, ensure_ascii=False)}\n\n"

        # Every stream already carried the list at _rows_sent or later, so one patch fits them all.
        wire = self.session_rows.fit(payload, self._rows_sent) if versioned else payload
        body = encode(wire)
        # Number, buffer and fan out under one lock so a resuming stream (see subscribe) gets
        # every event after its last id exactly once, in order.
        with self._clients_lock:
            self._seq += 1
            head = f"id: {self._epoch}-{self._seq}\n"
            msg = head + body
            self._backlog.append((self._seq, kind, event_sid, is_delta, msg))
            self._backlog_bytes += len(msg)
            while self._backlog and (len(self._backlog) > BACKLOG_EVENTS
                                     or self._backlog_bytes > BACKLOG_BYTES):
                self._backlog_bytes -= len(self._backlog.popleft()[4])
            clients = [q for q in self.clients if self._wants_event(q, kind, event_sid, is_delta)]
            stalled = [q for q in clients
                       if q.qsize() >= CLIENT_QUEUE_EVENTS
                       or getattr(q, "pending_bytes", 0) >= CLIENT_QUEUE_BYTES]
            for q in stalled:
                self.clients.discard(q)
            if versioned:
                rev = wire["sessions_patch"]["rev"] if "sessions_patch" in wire else wire["sessions_rev"]
                self._rows_sent = max(self._rows_sent, rev, key=self.session_rows.since)
            whole = None
            for q in clients:
                if q in stalled:
                    continue
                if not versioned or getattr(q, "rows", False):
                    q.put(msg)
                else:  # a reader that only knows the whole list
                    whole = whole or head + encode(payload)
                    q.put(whole)
        for q in stalled:
            self._drop_client(q)

    def _drop_client(self, q):
        """Free a stalled client's queue and end its stream (``None`` closes the connection)."""
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break
        q.put(None)
        try:
            self.log("[web] dropped a stalled /api/events client (send queue over limit)")
        except Exception:
            pass

    def subscribe(self, q, last_id=None):
        """Register an SSE queue. When ``last_id`` (``<epoch>-<seq>``) is still covered by the
        backlog, queue the missed events and return ``None``: the client resumes without a
        snapshot. Otherwise return the event id the caller must attach to a fresh snapshot."""
        with self._clients_lock:
            self.clients.add(q)
            epoch, _, seq = (last_id or "").partition("-")
            if epoch == self._epoch and seq.isdigit():
                seq = int(seq)
                view_sid = getattr(q, "view_sid", None)
                if view_sid is None:
                    unbuffered_after = any(n > seq for n in self._unbuffered_sids.values())
                else:
                    unbuffered_after = self._unbuffered_sids.get(view_sid, 0) > seq
                first = self._backlog[0][0] if self._backlog else self._seq + 1
                if not getattr(q, "rows", False):
                    # The backlog keeps changes to the session list, which this reader cannot apply.
                    unbuffered_after = unbuffered_after or any(
                        entry[0] > seq and entry[1] in ("snapshot", "session.selected")
                        for entry in self._backlog)
                if not unbuffered_after and first - 1 <= seq <= self._seq:
                    for n, kind, event_sid, is_delta, msg in self._backlog:
                        if n > seq and self._wants_event(q, kind, event_sid, is_delta):
                            q.put(msg)
                    return None
            return f"{self._epoch}-{self._seq}"

    def _model_catalog(self, state):
        catalog = self.models.catalog()
        if state:
            hit = model_keys.find(self.models.agent.llmclients, state.get("model_key"), state.get("model"))
            if hit:
                catalog["current"] = hit[0]
        return catalog

    def snapshot(self, selected_row=None):
        # selected_row: the fully decoded current session a caller just got from the store
        # (session switch). Reused only while it is still the stored row, to skip a second parse.
        data = {"running": self.running, "messages": self.messages}
        private_messages = False
        selected_state = None
        if self.sessions:
            # The ticket dates the list, so both are taken under the store's lock.
            with self.sessions.lock:
                ticket, rows = self.session_rows.ticket(), self.sessions.listing()
            data.update(session_id=self.sessions.current(light=True)["id"], sessions=rows,
                        persistence_error=self.persistence_error)
        if self.runs:
            with self.sessions.lock:
                selected = self.sessions.current(light=True)
                active = self.runs.active_for(selected["id"])
                # Incremental run events resume from the live transcript; pair it
                # with its own stream position so no fragment is lost or doubled.
                live = self.runs.live_snapshot(selected["id"], window=slice(-MESSAGES_FULL_TAIL, None)) if active else None
                if live:
                    # The live copy replaces the stored transcript, so do not parse that one.
                    messages, selected_state = live["messages"], self.sessions.state_of(selected["id"])
                else:
                    row = selected_row if isinstance(selected_row, dict) else {}
                    if (row.get("id") == selected["id"] and row.get("updated") == selected.get("updated")
                            and "messages" in row and "state" in row):
                        selected = row
                    else:
                        selected = self.sessions.current(tail=SNAPSHOT_TAIL)
                    messages, selected_state = selected["messages"], selected["state"]
                source = live or selected
                data["messages_total"] = source.get("messages_total", len(messages))
                if "history_stats" in source:
                    data["history_stats"] = source["history_stats"]
                private_messages = True
                data.update(session_id=selected["id"], messages=messages,
                            running=active is not None, run_id=active["id"] if active else None,
                            runs=self.runs.listing(), parallel_runs=True)
                if live:
                    data["runs"] = [dict(run, seq=live["seq"]) if run["id"] == live["run_id"] else run
                                    for run in data["runs"]]
        if self.models:
            data["models"] = self._model_catalog(selected_state)
        data["plugins_enabled"] = self.plugins is not None
        if self.bound_port:
            data["local"] = {"url": self.url, "host": self.host, "port": self.bound_port}
        agent = self.ctx.get("ga.agent")
        if self.sessions and agent is not None:
            effort = (selected_state or {}).get("effort", getattr(agent, "gah_reasoning_effort", None))
            clients = getattr(agent, "llmclients", None) or []
            index = (data.get("models") or {}).get("current")
            client = clients[index] if isinstance(index, int) and 0 <= index < len(clients) \
                else getattr(agent, "llmclient", None)
            data["effort"] = {"current": effort, "options": list(EFFORTS),
                              "default": default_effort(getattr(client, "backend", None))}
        pending = self._resolved_picks(self.queued.get(data.get("session_id", "")))
        if pending:
            data["queued"] = pending
        if self.sessions and self.runs:
            data["presets"] = presets.catalog(((selected_state if self.runs else None) or {}).get("preset"))
        # Session rows just read, and messages decoded from the DB or copied from the live run, are
        # already private to this snapshot; only share-prone data needs copying.
        _tail_page(data)
        fresh = {key: data.pop(key) for key in ("messages", "sessions")
                 if key in data and (private_messages or key == "sessions")}
        data = copy.deepcopy(data)
        data.update(fresh)
        data["web_plugins"] = self.web.manifest()
        data = self.ctx.waterfall("web.snapshot", data)
        data["messages"] = _snapshot_messages(data.get("messages"))
        if self.sessions:
            data["sessions"], data["sessions_rev"] = self.session_rows.publish(ticket, data["sessions"])
        # HTTP replies and their SSE broadcast share this identity. A new snapshot
        # always gets a new id, including after reconnect or a backend restart.
        data["_snapshot_id"] = os.urandom(16).hex()
        return data

    # ---- local file references (read-only; workspaces + GA root) ----
    FILE_LIMIT = 50 << 20
    INLINE_TYPES = ("image/", "audio/", "video/", "application/pdf")

    def file_roots(self):
        """Directories a chat file reference may read from: every known workspace plus the GA root."""
        now = time.monotonic()
        cached = getattr(self, "_roots_cache", None)
        if cached and now - cached[0] < 3.0:
            return cached[1]
        with self.lock:
            scope = self.snapshot().get("scope") or {}
        found = [scope.get("workspace")] + [p.get("workspace") for p in scope.get("projects") or []
                                            if isinstance(p, dict)]
        found.append(os.environ.get("GA_ROOT"))
        agent = self.ctx.get("ga.agent")
        module = sys.modules.get(type(agent).__module__) if agent is not None else None
        if getattr(module, "__file__", None):
            found.append(os.path.dirname(module.__file__))
        roots = []
        for raw in found:
            if not raw or not isinstance(raw, str):
                continue
            try:
                root = Path(raw).expanduser().resolve()
            except (OSError, RuntimeError):
                continue
            if root.is_dir() and root not in roots:
                roots.append(root)
        self._roots_cache = (now, (roots, scope.get("workspace")))
        return self._roots_cache[1]

    def resolve_file(self, raw):
        """-> (Path, root) for an existing regular file (any local path; root = matching workspace/GA root or the drive anchor), else raise LookupError."""
        raw = str(raw or "").strip()
        if raw.lower().startswith("file:"):
            from urllib.parse import unquote
            raw = unquote(urlsplit(raw).path)
            if re.match(r"^/[A-Za-z]:[/\\]", raw):
                raw = raw[1:]
        if not raw or "\0" in raw:
            raise LookupError("no path")
        roots, workspace = self.file_roots()
        target = Path(raw).expanduser()
        if not target.is_absolute():
            if not workspace:
                raise LookupError("relative path without a workspace")
            target = Path(workspace) / target
        try:
            target = target.resolve()
        except (OSError, RuntimeError):
            raise LookupError("unresolvable path")
        # No sandbox: any local file may be referenced; root is informational only.
        root = next((r for r in roots if target.is_relative_to(r)), None) or Path(target.anchor or target.parent)
        if not target.is_file():
            raise LookupError("not a file")
        return target, root

    def session_action(self, body):
        if not self.sessions:
            return 404, {"error": "session-store is not enabled"}
        with self.lock:
            if self.running:
                return 409, {"error": "wait for the running task to finish"}
            try:
                if not self.runs:
                    self.sessions.save(self.messages)
                selected = self.sessions.change(
                    body.get("action"), body.get("id"), body.get("title"),
                    workspace=body.get("workspace"), project_id=body.get("project_id"),
                    parent_id=body.get("parent_id"),
                    tail=SNAPSHOT_TAIL if self.runs else None)
                self.messages = selected["messages"]
                self.persistence_error = None
                snap = self.snapshot(selected)
            except ValueError as e:
                return 400, {"error": str(e)}
            except RuntimeError as e:
                return 409, {"error": str(e)}
            except Exception:
                return 503, {"error": "session storage failed; current conversation was kept"}
            if body.get("action") in ("select", "read", "unread", "read_all"):
                # The caller already receives the full snapshot in the HTTP reply. Broadcast only
                # lightweight session metadata over SSE so the same multi-hundred-KiB snapshot is
                # neither sent twice nor pushed into the replay backlog.
                self._broadcast("session.selected", {
                    "session_id": snap.get("session_id"),
                    "sessions": snap["sessions"],
                    "sessions_rev": snap["sessions_rev"],
                    "_snapshot_id": snap.get("_snapshot_id"),
                })
            else:
                self._broadcast("snapshot", snap)
            return 200, snap

    def plugin_catalog(self):
        if not self.plugins:
            return 404, {"error": "plugin-manager is not enabled"}
        with self.lock:
            try:
                return 200, self.plugins.catalog()
            except Exception:
                return 503, {"error": "plugin settings could not be read; check the local settings file"}

    def plugin_action(self, body):
        if not self.plugins:
            return 404, {"error": "plugin-manager is not enabled"}
        if body.get("action") == "install":
            return self.plugin_install(body)
        with self.lock:
            if self.running and not self.plugins.run_safe(body.get("name")):
                return 409, {"error": "wait for the running task to finish"}
            try:
                return 200, self.plugins.change(body)
            except ValueError as e:
                return 400, {"error": str(e)}
            except RuntimeError as e:
                return 409, {"error": str(e)}
            except Exception:
                return 503, {"error": "plugin settings could not be saved; reload before retrying"}

    def plugin_install(self, body):
        # Installing can take minutes; never hold the frontend lock meanwhile.
        with self.lock:
            if self.running:
                return 409, {"error": "wait for the running task to finish"}
        try:
            return 200, self.plugins.install(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        except RuntimeError as e:
            return 409, {"error": str(e)}
        except Exception:
            return 503, {"error": "package installation could not be started"}

    def plugin_import(self, source, filename="", replace=False, subdir=None):
        """Import a plugin from zip bytes or a git ``{"url", "ref"?}`` body; it stays disabled."""
        if not self.plugins:
            return 404, {"error": "plugin-manager is not enabled"}
        # Cloning can take a while; never hold the frontend lock meanwhile.
        with self.lock:
            if self.running:
                return 409, {"error": "wait for the running task to finish"}
        try:
            return 200, self.plugins.import_plugin(source, filename=filename, replace=replace, subdir=subdir)
        except ValueError as e:
            return 400, {"error": str(e)}
        except RuntimeError as e:
            return 409, {"error": str(e)}
        except Exception:
            return 503, {"error": "plugin import failed; check the log for details"}

    def plugin_market(self, query=None):
        """List market plugins (public GitHub repositories tagged ``ga-harness-plugin``)."""
        if not self.plugins:
            return 404, {"error": "plugin-manager is not enabled"}
        from ga_harness import plugin_market
        refresh = (query or {}).get("refresh", [""])[0] == "1"
        # Network call; never hold the frontend lock meanwhile.
        try:
            return 200, plugin_market.search(refresh=refresh)
        except plugin_market.MarketError as e:
            return 502, {"error": str(e)}
        except Exception:
            return 503, {"error": "plugin market is unavailable; check the log for details"}

    def model_config(self):
        if not self.models:
            return 404, {"error": "model-store is not enabled"}
        with self.lock:
            try:
                return 200, self.models.config()
            except Exception:
                return 503, {"error": "model configuration could not be read"}

    def effort_action(self, body):
        agent = self.ctx.get("ga.agent")
        if not self.sessions or agent is None:
            return 404, {"error": "session-store is not enabled"}
        value = body.get("effort", body.get("value")) or None
        if value is not None and value not in EFFORTS:
            return 400, {"error": "unknown reasoning effort"}
        with self.lock:
            busy = self._busy_session()
            old = getattr(agent, "gah_reasoning_effort", None)
            if busy is not None:
                state = self.sessions.state_of(busy) if self.runs else None
                return self._queue(busy, "effort", value, (state or {}).get("effort", old))
            if not self.runs:
                agent.gah_reasoning_effort = value
            try:
                self.sessions.remember(effort=value)
            except RuntimeError as e:
                if not self.runs:
                    agent.gah_reasoning_effort = old
                return 409, {"error": str(e)}
            except Exception:
                if not self.runs:
                    agent.gah_reasoning_effort = old
                return 503, {"error": "session could not be saved"}
            snap = self.snapshot()
            self._broadcast("snapshot", snap)
            return 200, snap

    def _busy_session(self):
        """Key of the selected session while its run blocks model/effort changes, else None."""
        if self.running:
            return self.sessions.current(light=True)["id"] if self.sessions else ""
        if self.sessions:
            sid = self.sessions.current(light=True)["id"]
            if sid in self.sessions.active:
                return sid
        return None

    def _queue(self, sid, key, value, current):
        """Hold a model/effort pick made during a run; picking the current value cancels it."""
        pending = self.queued.setdefault(sid, {})
        if value == current:
            pending.pop(key, None)
        elif key == "model":
            # Configuration changes can reorder the catalog before this run ends.
            client = self.models.agent.llmclients[value]
            pending[key] = (model_keys.key_of(client), model_keys.name_of(client))
        else:
            pending[key] = value
        if not pending:
            self.queued.pop(sid, None)
        snap = self.snapshot()
        self._broadcast("snapshot", snap)
        return 200, snap

    def _resolved_picks(self, pending):
        picks = dict(pending or {})
        if "model" in picks:
            key, name = picks.pop("model")
            # Never fall back to a different model with the same name after deletion.
            hit = model_keys.find(self.models.agent.llmclients, key, None if key else name)
            if hit:
                picks["model"] = hit[0]
        return picks

    def _apply_queued(self, sid):
        """Apply picks queued for ``sid`` once its run has ended."""
        if sid is None:
            return
        with self.lock:
            queued = self.queued.pop(sid, None)
            pending = self._resolved_picks(queued)
            if not pending:
                return
            try:
                current = self.sessions.current(light=True)["id"] if self.sessions else ""
                if sid == current:
                    # Same paths as a manual pick; they queue again if another run already started.
                    if "model" in pending:
                        self.model_action({"id": pending["model"]})
                    if "effort" in pending:
                        self.effort_action({"effort": pending["effort"]})
                    return
                values = {}
                if "model" in pending:
                    client = self.models.agent.llmclients[pending["model"]]
                    values.update(model=model_keys.name_of(client), model_key=model_keys.key_of(client))
                if "effort" in pending:
                    values["effort"] = pending["effort"]
                if values:
                    try:
                        self.sessions.remember_for(sid, **values)
                    except RuntimeError:
                        # A follow-up run (swarm wake-up, queued message) already started: keep
                        # the picks for its end. That run.finished waits on self.lock, so it
                        # cannot slip past this.
                        self.queued[sid] = queued
                        return
                    self._broadcast("snapshot", self.snapshot())
            except Exception:
                logging.getLogger(__name__).exception("applying queued model/effort failed")

    def preset_action(self, body):
        if not self.sessions or not self.runs:
            return 404, {"error": "agent presets require session-store and run-store"}
        value = body.get("preset", body.get("value")) or None
        if value == presets.STANDARD:  # standard is what "no preset" means
            value = None
        if value is not None and presets.get(value) is None:
            return 400, {"error": "unknown agent preset"}
        with self.lock:
            # The mode may change at any point between runs: each run reads the session's preset
            # when it starts, so a change applies from the next message. remember() refuses while
            # this session has an active run.
            try:
                self.sessions.remember(preset=value)
            except RuntimeError as e:
                return 409, {"error": str(e)}
            except Exception:
                return 503, {"error": "session could not be saved"}
            snap = self.snapshot()
            self._broadcast("snapshot", snap)
            return 200, snap

    def model_remote(self, body):
        """Fetch a provider's model list; network-bound, so the frontend lock is not held."""
        if not self.models:
            return 404, {"error": "model-store is not enabled"}
        try:
            return 200, self.models.remote(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        except Exception:
            return 500, {"error": "could not list provider models"}

    def model_secret(self, body):
        """Reveal one stored API key on explicit user request (Settings > Models "Show")."""
        if not self.models:
            return 404, {"error": "model-store is not enabled"}
        try:
            return 200, self.models.secret(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        except Exception:
            return 500, {"error": "could not read the key"}

    def model_test(self, body):
        """Send one tiny request to check URL, key and model; network-bound, so the lock is not held."""
        if not self.models:
            return 404, {"error": "model-store is not enabled"}
        try:
            return 200, self.models.test(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        except Exception:
            return 500, {"error": "could not test the model"}

    def model_action(self, body, configure=False):
        if not self.models:
            return 404, {"error": "model-store is not enabled"}
        with self.lock:
            busy = self._busy_session()
            if not configure and (busy is not None or self.runs):
                index = body.get("id")
                try:
                    state = self.sessions.state_of(busy) if busy and self.runs else None
                    catalog = self._model_catalog(state)
                except Exception:
                    return 503, {"error": "model configuration could not be read"}
                if type(index) is not int or index not in [x["id"] for x in catalog.get("items", [])]:
                    return 400, {"error": "unknown model"}
                if busy is not None:
                    return self._queue(busy, "model", index, catalog.get("current"))
            try:
                # Parallel runs have private worker clients; only the legacy in-process
                # runner needs to defer reloading the host's model clients.
                settings = self.models.change(body, defer_reload=self.running) if configure else None
                if not configure and self.runs:
                    # Worker selection comes from this session, not the shared host client.
                    client = self.models.agent.llmclients[index]
                    self.sessions.remember(model=model_keys.name_of(client), model_key=model_keys.key_of(client))
                elif not configure:
                    previous = self.models.catalog().get("current")
                    self.models.select(body.get("id"))
                    agent = self.ctx.get("ga.agent")
                    if self.sessions and agent is not None:
                        try:
                            self.sessions.remember(**model_keys.selection(agent))
                        except Exception:
                            # Keep the shown selection identical to what the session will run.
                            if isinstance(previous, int):
                                self.models.select(previous)
                            raise
                snap = self.snapshot()
            except ValueError as e:
                return 400, {"error": str(e)}
            except RuntimeError as e:
                return 409, {"error": str(e)}
            except Exception:
                return 503, {"error": "model operation failed; reload settings before retrying"}
            self._broadcast("snapshot", snap)
            return 200, {"state": snap, "config": settings} if configure else snap

    def _on_chunk(self, text):
        with self.lock:
            if self.running and self.messages and self.messages[-1]["role"] == "assistant":
                self.messages[-1]["text"] += text
                self._broadcast("chunk", {"text": text})

    # ---- structured events from ga-events ----
    def _turns(self):
        if self.running and self.messages and self.messages[-1]["role"] == "assistant":
            return self.messages[-1].setdefault("turns", [])
        return None

    def _push(self, turns, i):
        self._broadcast("turn", {"index": i, "turn": _slim_turn(turns[i])})

    def _find(self, turns, n):
        for i in range(len(turns) - 1, -1, -1):
            if turns[i]["turn"] == n:
                return i
        turns.append({"turn": n, "summary": "", "reply": "", "thinking": "", "status": "running", "tools": []})
        return len(turns) - 1

    def _on_event(self, name, d):
        d = d if isinstance(d, dict) else {}
        with self.lock:
            turns = self._turns()
            if turns is None:
                return
            if name == "usage.total":
                total = {k: d.get(k) for k in ("calls",) + USAGE_KEYS}
                self.messages[-1]["usage"] = total
                self._broadcast("usage", total)
                return
            i = self._find(turns, d.get("turn"))
            t = turns[i]
            if name == "assistant.delta":
                part, text = d.get("part"), d.get("text") or ""
                if part in ("summary", "reply", "thinking") and text:
                    t[part] = (t.get(part) or "") + text
                    self._broadcast("delta", {"index": i, "turn": t["turn"], "part": part, "text": text})
                return
            if name == "assistant.text":
                t["summary"] = d.get("summary") or ""
                t["reply"] = d.get("reply") or ""
                t["thinking"] = d.get("thinking") or ""
            elif name == "assistant.audience":
                t["audience"] = d.get("audience")
            elif name == "tool.call":
                t["tools"].append({"id": d.get("id"), "name": d.get("name"), "args": d.get("args"),
                                   "status": "running"})
            elif name == "tool.result":
                tool = next((x for x in t["tools"] if x["id"] == d.get("id")), None)
                if tool is None:
                    tool = {"id": d.get("id"), "name": d.get("name"), "args": None}
                    t["tools"].append(tool)
                tool.update(status="done", ok=bool(d.get("ok", True)),
                            data=_clip(d.get("data")), seconds=d.get("seconds"))
            elif name == "turn.end":
                t["status"] = "done"
            elif name == "usage":
                t["usage"] = {k: d.get(k) for k in USAGE_KEYS}
            elif name == "llm.start":
                t["llm"] = {"started": d.get("started")}
            elif name == "llm.timed":
                t["llm"] = {"seconds": d.get("seconds"), "ttft": d.get("ttft")}
            elif name == "llm.prompt":
                t["prompt"] = {k: d.get(k) for k in PROMPT_KEYS}
            self._push(turns, i)

    def run_query(self, query):
        if not self.runs:
            return 404, {"error": "run-store is not enabled"}
        try:
            rid = query.get("run_id", [None])[0]
            if rid and query.get("events", [None])[0] == "1":
                self.runs.get(rid)
                return 200, {"events": self.runs.events(rid, after=query.get("after", [0])[0])}
            if rid:
                return 200, {"run": self.runs.get(rid)}
            return 200, {"runs": self.runs.listing(session_id=query.get("session_id", [None])[0])}
        except (TypeError, ValueError) as e:
            return 400, {"error": str(e)}
        except Exception:
            return 503, {"error": "run storage could not be read"}

    _SECRET_KEY = re.compile(r"^(?:.*[_-])?(?:api_?key|apikey|secret|password|passwd|authorization|cookie|token)$", re.I)
    EXPORT_RUNS = 50
    EXPORT_EVENTS = 5000
    EXPORT_LOG_SCAN = 8 * 1024 * 1024
    EXPORT_LOG_LINES = 20000
    EXPORT_FAULTS_TAIL = 64 * 1024

    @classmethod
    def _redact(cls, value):
        """Copy ``value`` with credential-like dictionary keys masked (message text is kept)."""
        if isinstance(value, dict):
            return {k: ("***" if isinstance(k, str) and cls._SECRET_KEY.match(k) and v not in (None, "")
                        else cls._redact(v)) for k, v in value.items()}
        if isinstance(value, list):
            return [cls._redact(v) for v in value]
        return value

    def _export_logs(self, needles):
        """Log lines mentioning the session or one of its runs, plus the faults.log tail."""
        from ga_harness import logfile
        result = {"dir": None, "files": [], "faults": None}
        try:
            root = logfile.log_dir().resolve()
        except Exception as e:  # noqa: BLE001 - an export without logs is still useful
            result["error"] = f"log directory unavailable: {e}"
            return result
        result["dir"] = str(root)
        budget = self.EXPORT_LOG_LINES
        files = sorted((f for f in root.glob("*.log*") if f.is_file() and _Handler.LOG_NAME.match(f.name)),
                       key=lambda f: f.stat().st_mtime)
        for f in files:
            try:
                size = f.stat().st_size
                with f.open("rb") as fh:
                    start = max(0, size - (self.EXPORT_FAULTS_TAIL if f.name == "faults.log" else self.EXPORT_LOG_SCAN))
                    fh.seek(start)
                    data = fh.read()
            except OSError as e:
                result["files"].append({"name": f.name, "error": str(e)})
                continue
            text = data.decode("utf-8", "replace")
            if f.name == "faults.log":
                result["faults"] = {"name": f.name, "size": size, "truncated": start > 0, "text": text}
                continue
            hits = [line for line in text.splitlines() if any(n in line for n in needles)]
            if not hits:
                continue
            clipped = len(hits) > budget
            hits = hits[-budget:] if budget > 0 else []
            budget -= len(hits)
            result["files"].append({"name": f.name, "size": size, "scanned_from": start,
                                    "clipped": clipped, "lines": hits})
        return result

    def _transcript(self, sid):
        """(200, messages) of session ``sid`` (or the transcript this host holds), else (status, error)."""
        if not sid or not self.sessions:
            with self.lock:
                return 200, list(self.messages)
        try:
            # A running session's newest turns exist only in the live transcript.
            live = self.runs.live_snapshot(sid) if self.runs else None
            return 200, live["messages"] if live else (self.sessions.get(sid) or {}).get("messages")
        except ValueError as e:
            return 404, {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            return 503, {"error": f"session storage could not be read: {e}"}

    def message_page(self, query):
        """GET /api/messages?session_id=SID&start=I&end=J[&full_text=1]: whole messages ``[I, J)`` of a transcript.

        ``outlines=1`` reads only lightweight previews for navigation and totals.
        At most ``MESSAGES_PAGE_MAX`` messages per call.
        ``full_text=1`` retains un-trimmed assistant ``text`` (capped to ``MESSAGES_FULL_TEXT_MAX``).
        """
        try:
            start = max(0, int(query.get("start", ["0"])[0]))
            end = int(query.get("end", [None])[0])
        except (TypeError, ValueError):
            return 400, {"error": "start and end must be integers"}
        full_text = (query.get("full_text", [""])[0] or "").lower() in ("1", "true")
        outlines = query.get("outlines", [""])[0] == "1"
        page_max = MESSAGES_FULL_TEXT_MAX if full_text else MESSAGES_PAGE_MAX
        end = max(start, min(end, start + page_max))
        sid = query.get("session_id", [None])[0]
        if sid and self.sessions:
            try:
                live = self.runs.live_snapshot(sid, window=slice(start, end)) if self.runs else None
                if live:
                    total, page = live["messages_total"], live["messages"]
                else:
                    total, page = self.sessions.message_range(sid, start, end, outlines=outlines)
            except ValueError as e:
                return 404, {"error": str(e)}
            except Exception as e:  # noqa: BLE001
                return 503, {"error": f"session storage could not be read: {e}"}
        else:
            with self.lock:
                total, page = len(self.messages), self.messages[start:end]
        if outlines:
            page = [m if m.get("partial") else _page_stub(m) for m in page]
        else:
            page = _slim_messages(page, keep_text=full_text)
        return 200, {"session_id": sid, "start": start, "total": total, "messages": page}

    def tool_data(self, query):
        """GET /api/tool-data?session_id=SID&index=I&turn=N&tool=K[&field=data|args|both]: one full tool payload.

        Pages get long results/arguments as previews (see ``_slim_tool``) and ask for the whole
        one when its row is opened. ``index`` is the message's position in the transcript,
        ``turn`` the turn number and ``tool`` the call's position in that turn. Without
        ``session_id`` the transcript this host holds is read.
        """
        try:
            index, number, position = (int(query.get(k, [None])[0]) for k in ("index", "turn", "tool"))
        except (TypeError, ValueError):
            return 400, {"error": "index, turn and tool must be integers"}
        field = (query.get("field", ["data"])[0] or "data").strip().lower()
        if field not in ("data", "args", "both"):
            return 400, {"error": "field must be data, args, or both"}
        sid = query.get("session_id", [None])[0]
        if sid and self.sessions:
            try:
                live = self.runs.live_snapshot(sid, window=slice(index, index + 1)) if self.runs else None
                if live:
                    message = live["messages"][0] if index >= 0 and live["messages"] else None
                else:
                    message = self.sessions.message_at(sid, index)
            except ValueError as e:
                return 404, {"error": str(e)}
            except Exception as e:  # noqa: BLE001
                return 503, {"error": f"session storage could not be read: {e}"}
            if message is None:
                return 404, {"error": "message not found"}
        else:
            status, messages = self._transcript(sid)
            if status != 200:
                return status, messages
            if not isinstance(messages, list) or not 0 <= index < len(messages):
                return 404, {"error": "message not found"}
            message = messages[index]
        for turn in (message.get("turns") if isinstance(message, dict) else None) or []:
            if isinstance(turn, dict) and turn.get("turn") == number:
                tools = turn.get("tools")
                if isinstance(tools, list) and 0 <= position < len(tools) and isinstance(tools[position], dict):
                    tool = tools[position]
                    if field == "args":
                        return 200, {"args": tool.get("args")}
                    if field == "both":
                        return 200, {"args": tool.get("args"), "data": tool.get("data")}
                    return 200, {"data": tool.get("data")}
                break
        return 404, {"error": "tool call not found"}

    def session_export(self, query):
        """GET /api/session-export?session_id=SID: one JSON bundle for debugging a conversation.

        Contains the stored session (messages + agent state, credential-like keys masked),
        its recent runs with their recorded events, the in-memory transcript of an active
        run, and log lines that mention the session id or one of its run ids.
        """
        if not self.sessions:
            return 404, {"error": "sessions are not enabled"}
        sid = query.get("session_id", [None])[0]
        if not sid:
            with self.lock:
                sid = self.sessions.current(light=True)["id"]
        try:
            session = self.sessions.get(sid)
        except ValueError as e:
            return 404, {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            return 503, {"error": f"session storage could not be read: {e}"}
        runs, live = [], None
        if self.runs:
            try:
                for run in self.runs.listing(session_id=sid, limit=self.EXPORT_RUNS):
                    events, after = [], 0
                    while len(events) < self.EXPORT_EVENTS:
                        page = self.runs.events(run["id"], after=after, limit=500)
                        if not page:
                            break
                        events.extend(page)
                        after = page[-1]["seq"]
                    runs.append({**run, "events": events[:self.EXPORT_EVENTS],
                                 "events_clipped": len(events) >= self.EXPORT_EVENTS})
                live = self.runs.live_snapshot(sid)
            except Exception as e:  # noqa: BLE001 - keep what was read
                runs.append({"error": f"run storage could not be read: {e}"})
        needles = [sid] + [r["id"] for r in runs if r.get("id")]
        from ga_harness import __version__
        bundle = {
            "format": "gah-session-export/1",
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "harness_version": __version__,
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "session": session,
            "runs": runs,
            "live": live,
            "logs": self._export_logs(needles),
        }
        return 200, self._redact(bundle)

    def submit(self, task, *, session_id=None, source="user", attachments=None,
               request_id=None, metadata=None):
        if self.runs:
            if not isinstance(session_id, str) or not session_id:
                return 400, {"error": "session_id is required"}
            try:
                # No frontend lock here: start emits committed run events.
                run = self.runs.start(task, session_id=session_id, source=source, timeout=self._timeout,
                                      attachments=attachments, request_id=request_id, metadata=metadata)
                return 202, {"ok": True, "run": run, "session_id": run["session_id"], "run_id": run["id"]}
            except ValueError as e:
                return 400, {"error": str(e)}
            except RuntimeError as e:
                return 409, {"error": str(e)}
            except Exception:
                return 503, {"error": "run could not be started"}
        task = (task or "").strip() if isinstance(task, str) else ""
        try:
            # The legacy single-agent path has no image channel; it gets the file paths.
            task = uploads.task_text(task, uploads.resolve(attachments))
        except ValueError as e:
            return 400, {"error": str(e)}
        if not task:
            return 400, {"error": "empty task"}
        with self.lock:
            if self.running:
                return 409, {"error": "a task is already running"}
            agent = self.ctx.get("ga.agent")
            backend = getattr(getattr(agent, "llmclient", None), "backend", None)
            model = getattr(backend, "model", "") or getattr(backend, "name", "") or ""
            effort = None
            if backend is not None and hasattr(backend, "reasoning_effort"):
                effort = backend.reasoning_effort
                if self.sessions:
                    # Match apply_effort without mutating the client before the task is saved.
                    effort = getattr(agent, "gah_reasoning_effort", None) or default_effort(backend)
                effort = effort or "default"
            created_at = time.time()
            metadata = {"model": model, "reasoning_effort": effort, "created_at": created_at}
            messages = self.messages + [{"role": "user", "text": task, "status": "done", "created_at": created_at},
                                        {"role": "assistant", "text": "", "status": "running", **metadata}]
            if self.sessions:
                try:
                    self.sessions.save(messages)
                except Exception:
                    return 503, {"error": "session could not be saved; task was not started"}
            self.messages = messages
            self.running, self.aborting = True, False
            self._broadcast("start", {"task": task, **metadata})
        threading.Thread(target=self._work, args=(task,), name="ui-web-turn", daemon=True).start()
        return 202, {"ok": True}

    def _work(self, task):
        status, error = "done", None
        try:
            ga = self.ctx.get("ga.agent")
            if self.sessions and ga is not None:
                apply_effort(ga)
            self.ctx.get("agent").run(task, timeout=self._timeout)
        except BaseException as e:  # report it; never take the server down
            status, error = "error", f"{type(e).__name__}: {e}"
        with self.lock:
            if status == "done" and self.aborting:
                status = "aborted"
            last = self.messages[-1]
            last["status"] = status
            if error:
                last["error"] = error
            # GA never fires turn.end for the final, tool-less turn (and an
            # abort/error can cut any turn short): settle whatever is open.
            turns = last.get("turns") or []
            for i, turn in enumerate(turns):
                if not isinstance(turn, dict):
                    continue
                open_tools = [t for t in turn.get("tools", []) if t.get("status") == "running"]
                if turn.get("status") != "running" and not open_tools:
                    continue
                if turn.get("status") == "running":
                    turn["status"] = status
                for t in open_tools:
                    t["status"] = status
                self._push(turns, i)
            if self.sessions:
                try:
                    self.sessions.save(self.messages)
                    self.persistence_error = None
                except Exception:
                    self.persistence_error = "会话保存失败，请勿关闭页面；重试切换会话可再次保存"
            self.running = self.aborting = False
            if self.models:
                try:
                    self.models.apply_pending()
                except Exception as e:
                    # Models raises RuntimeError with credential-free text; keep others opaque.
                    reason = str(e) if isinstance(e, RuntimeError) else type(e).__name__
                    logging.getLogger(__name__).error("deferred model reload failed: %s", reason)
                    self._broadcast("notice", {"text": f"模型配置重载失败，请重新打开设置检查配置（{reason}）"})
            self._broadcast("done", {"status": status, "error": error})
            if self.sessions:
                self._broadcast("snapshot", self.snapshot())
            self._apply_queued(self.sessions.current(light=True)["id"] if self.sessions else "")

    def abort(self, body=None):
        if self.runs:
            body = body or {}
            rid, sid = body.get("run_id"), body.get("session_id")
            if not isinstance(rid, str) or not rid or not isinstance(sid, str) or not sid:
                return 400, {"error": "run_id and session_id are required"}
            try:
                if self.runs.get(rid)["session_id"] != sid:
                    return 400, {"error": "run does not belong to this session"}
                return 202, {"ok": True, "run": self.runs.cancel(rid)}
            except ValueError as e:
                return 400, {"error": str(e)}
            except Exception:
                return 503, {"error": "run could not be cancelled"}
        with self.lock:
            if not self.running:
                return 202, {"ok": True, "running": False}
            self.aborting = True
        self.ctx.get("agent").abort()
        return 202, {"ok": True, "running": True}

    # ---- server lifecycle ----
    def start(self):
        fe = self

        class Handler(_Handler):
            frontend = fe
        self.server = None
        # port 0 = any free port, but prefer the one used last time so the page keeps its
        # origin (and with it localStorage: theme, language...) across restarts.
        last = _remembered_port(self.host) if not self.port else 0
        if last:
            try:
                self.server = _Server((self.host, last), Handler)
            except OSError:
                self.server = None
        if self.server is None:
            self.server = _Server((self.host, self.port), Handler)
        self.server.daemon_threads = True
        host, port = self.server.server_address[:2]
        if not self.port:
            _remember_port(self.host, port)
        if host in WILDCARD_HOSTS:
            host = "127.0.0.1"                 # a wildcard is not browsable; open the loopback alias
        self.bound_port = port
        self.url = f"http://{f'[{host}]' if ':' in host else host}:{port}/"
        threading.Thread(target=self.server.serve_forever, name="ui-web-http", daemon=True).start()
        return self.url

    # ---- external access ----
    def origins(self):
        with self.lock:
            runtime = list(self._runtime_origins)
        return list(dict.fromkeys(self._static_origins + runtime))

    def add_origin(self, origin):
        norm = normalize_origin(origin)
        if norm is None:
            raise ValueError(f"invalid origin: {origin!r}")
        with self.lock:
            self._runtime_origins[norm] = self._runtime_origins.get(norm, 0) + 1
        done = []

        def undo():
            with self.lock:
                if done or norm not in self._runtime_origins:
                    return
                done.append(True)
                self._runtime_origins[norm] -= 1
                if self._runtime_origins[norm] <= 0:
                    del self._runtime_origins[norm]
        return undo

    @property
    def cookie_name(self):
        """Keyed by the token, not the port: cookies ignore ports, the port is random per start,
        and a stable name keeps phones signed in across restarts while instances stay apart."""
        return "gah_token_" + hashlib.sha256((self.token or "").encode()).hexdigest()[:12]

    @staticmethod
    def cookie_name_of(token):
        return "gah_token_" + hashlib.sha256((token or "").encode()).hexdigest()[:12]

    @staticmethod
    def _check_token(token):
        if len(token) < 16 or any(c.isspace() or c in ";,\"" for c in token):
            raise ValueError("token must be at least 16 characters without spaces, ';', ',' or quotes")

    def tokens(self):
        """Every token that signs a client in: the main one, then one per remote entry."""
        with self.lock:
            extra = list(self._access_tokens.values())
        return list(dict.fromkeys(t for t in (self.token, *extra) if t))

    def access_token(self, name):
        with self.lock:
            return self._access_tokens.get(name)

    def set_access_token(self, name, token):
        """A token of its own for one remote entry (LAN, tailnet, ...), so that entry can revoke its
        visitors without signing out the local window. Not persisted here: the owner keeps it."""
        name, token = str(name or "").strip(), (token or "").strip() or None
        if not name:
            raise ValueError("access token needs a name")
        if token is not None:
            self._check_token(token)
            if token == self.token:
                # Sharing the main token would make this entry impossible to revoke on its own.
                raise ValueError("an access token must differ from the main token")
        with self.lock:
            if token is None:
                self._access_tokens.pop(name, None)
            else:
                self._access_tokens[name] = token
        return True

    def set_token(self, token):
        token = (token or "").strip() or None
        if token is None and not self.loopback_only and not self.allow_no_token:
            raise ValueError("a token is required while the server is reachable from other machines")
        if token is not None:
            self._check_token(token)
        if token is not None and self.token_file:
            self._persist_token(token)
        self.token = token
        return True

    def _persist_token(self, token):
        """Best effort: the new token still applies now even if it cannot be saved."""
        try:
            path = Path(self.token_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
            os.replace(tmp, path)
        except OSError as e:
            print(f"ui-web: could not save token to {self.token_file}: {e}", file=sys.stderr)

    def origin_allowed(self, origin, host_header=None):
        """CSRF gate for POSTs: no Origin (non-browser), the page itself, loopback aliases,
        configured/registered origins, or (wildcard bind) a literal-IP origin matching Host."""
        if origin is None:
            return True
        norm = normalize_origin(origin)
        if norm is None:
            return False
        if norm == normalize_origin(self.url or "") or norm in self.origins():
            return True
        parts = urlsplit(norm)
        host, port = (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)
        if port != self.bound_port:
            return False
        bind = str(self.host).strip("[]").lower()
        if _is_loopback(host) and (self.loopback_only or bind in WILDCARD_HOSTS):
            return True
        # Literal IPs cannot be DNS-rebound, so a LAN address typed into the browser is safe.
        if bind in WILDCARD_HOSTS or bind == host:
            return _is_ip(host) and normalize_origin(f"{parts.scheme}://{host_header or ''}") == norm
        return False

    def _write_ready(self):
        if not self.ready_file:
            return
        target = Path(self.ready_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps({"url": self.url, "pid": os.getpid()}), encoding="utf-8")
        os.replace(tmp, target)

    def _watch_stdin(self):
        stream = getattr(sys.stdin, "buffer", None)
        if stream is None:
            return

        def watch():
            try:
                if not _peek_pipe_until_closed(stream):
                    while stream.read(4096):
                        pass
            except (OSError, ValueError):
                pass
            # The parent is gone, so stdout/stderr pipes are usually closed too: a failing
            # log line must never skip the shutdown, or the backend lives on as an orphan.
            try:
                self.log("[web] parent closed stdin; stopping")
            except Exception:
                pass
            try:
                if self.running:
                    self.abort()
            finally:
                self.stop()
        threading.Thread(target=watch, name="ui-web-stdin", daemon=True).start()

    def stop(self):
        server, self.server = self.server, None
        if server is None:
            return
        with self._clients_lock:
            clients = list(self.clients)
        for q in clients:
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
            q.put(None)        # end every open SSE stream
        server.shutdown()
        server.server_close()
        self.stopped.set()

    def _subscribe(self):
        offs = [self.ctx.events.on("agent.chunk", self._on_chunk)]
        for name in EVENTS:
            offs.append(self.ctx.events.on(name, lambda d=None, _n=name: self._on_event(_n, d)))
        return offs

    def main(self, task=None, timeout=None) -> int:
        self._timeout = timeout
        offs = self._subscribe()
        try:
            url = self.start()
            self.log(f"[GenericAgent-Harness web] {url}  (Ctrl+C to stop)")
            progress("ready", url)
            self._write_ready()
            self.ctx.emit("frontend.ready", {"url": url})
            if self.exit_on_stdin_eof:
                self._watch_stdin()
            if task:
                self.submit(task)
            if self.open_browser:
                # A token-protected page must be entered once with the token to get its cookie.
                webbrowser.open(url + (f"?gah_token={self.token}" if self.token else ""))
            try:
                while not self.stopped.wait(0.5):
                    pass
            except KeyboardInterrupt:
                if self.running:
                    self.log("[web] aborting running task...")
                    self.abort()
            return 0
        finally:
            for off in offs:
                off()
            self.stop()



def apply(ctx, config):
    fe = WebFrontend(ctx, config or {})
    ctx.provide("frontend", fe)
    ctx.provide("web.host", fe.web)
    ctx.scope.add(fe.stop)
