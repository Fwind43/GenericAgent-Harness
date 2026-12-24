"""One isolated GA runtime per run. No host session database is opened here."""
from __future__ import annotations

import copy
import logging
import multiprocessing
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from . import model_keys

# Stable namespace for deriving per-conversation LLM cache/session routing keys across
# isolated worker processes (GA's llmcore generates random uuid4s at import/init time).
_CACHE_KEY_NS = uuid.UUID("7f3b5c1a-4b2e-4f8d-9c10-6e8a2f4b1d90")


def _pin_session_cache_keys(raw, session_id: str) -> None:
    """Bind GA's per-process cache/session IDs deterministically to ``session_id``.

    Each run spawns a fresh worker process, so GA's module-level ``_RESP_CACHE_KEY``
    (OpenAI Responses ``prompt_cache_key`` / ``session-id``) and per-session
    ``NativeClaudeSession._session_id`` would otherwise rotate on every user message,
    cold-missing prompt caches and sticky upstream routes.
    """
    if not isinstance(session_id, str) or not session_id:
        return
    session_uuid = str(uuid.uuid5(_CACHE_KEY_NS, f"session:{session_id}"))
    home = os.path.expanduser("~")
    install_uuid = str(uuid.uuid5(_CACHE_KEY_NS, f"installation:{home}"))
    device_id = (
        uuid.uuid5(_CACHE_KEY_NS, f"device-a:{home}").hex
        + uuid.uuid5(_CACHE_KEY_NS, f"device-b:{home}").hex
    )[:64]

    llmcore = sys.modules.get("llmcore")
    if llmcore is not None:
        if hasattr(llmcore, "_RESP_CACHE_KEY"):
            llmcore._RESP_CACHE_KEY = session_uuid
        if hasattr(llmcore, "_RESP_CODEX_KEY"):
            llmcore._RESP_CODEX_KEY = install_uuid

    seen = set()
    clients = list(getattr(raw, "llmclients", None) or ())
    current = getattr(raw, "llmclient", None)
    if current is not None:
        clients.append(current)
    for client in clients:
        backend = getattr(client, "backend", None)
        if backend is None:
            continue
        nodes = getattr(backend, "_sessions", None) or (backend,)
        for node in nodes:
            if id(node) in seen:
                continue
            seen.add(id(node))
            if hasattr(node, "_session_id"):
                node._session_id = session_uuid
            if hasattr(node, "_device_id"):
                node._device_id = device_id

EMPTY_REPLY = "The model returned an empty response; the run stopped. Send a message to continue."
LLM_FAILED = "The model call failed; the run stopped. "
# GA's own markers for a failed model call, written into the reply text.
LLM_ERROR_MARKS = ("!!!Error:", "[!!! \u6d41\u5f02\u5e38\u4e2d\u65ad")
# Run sources that are automatic wake-ups rather than something a person typed.
WAKE_SOURCES = frozenset({"conductor", "swarm"})


def _llm_failed(text):
    """True when a tool-less reply is (or ends in) GA's model-error marker."""
    text = (text or "").strip()
    return text.startswith(LLM_ERROR_MARKS[0]) or any(mark in text[-400:] for mark in LLM_ERROR_MARKS)
EVENTS = ("assistant.delta", "assistant.text", "tool.call", "tool.result", "turn.start", "turn.end",
          "usage", "usage.total", "llm.start", "llm.timed", "llm.prompt",
          # Whether a turn's words are for the user or stay in the process view.
          "assistant.audience",
          # Plugins that take over a reply (e.g. another CLI backend) correct the
          # message's display model after the host's initial metadata.
          "assistant.metadata")
# Host/UI/storage plugins must never be mounted in a worker. DEFAULT_PLUGINS are
# the runtime infrastructure every run needs; they follow the host (mounted with
# the host config while active there). Everything the agent can do beyond that,
# tools and prompt additions alike, comes from the run's mode: an agent preset
# lists its plugins (``plugins``), and the Standard mode is the built-in
# ``standard`` preset (``plugins = ["*"]``: whatever the host has enabled).
# Further execution plugins come from run-store.worker_plugins or
# Runs.register_worker_plugin.
DEFAULT_PLUGINS = frozenset(("ga-hooks", "ga-stdout", "ga-timing",
                             "ga-events", "ga-usage", "ga-file-changes", "ga-core", "ga-prompt",
                             "ga-tools"))
# A mode listing HOST_PLUGINS ("*") also gets every agent plugin enabled in the
# host at run start (live: toggling a plugin affects the next run). That is how the
# Standard mode works.
HOST_PLUGINS = "*"
HOST_ONLY = frozenset(("frontend", "web.host", "sessions", "runs", "workspaces", "models"))


def host_only(manifest):
    return bool(set(manifest.provides) & HOST_ONLY
                or "web.host" in {key.rstrip("?") for key in manifest.inject})


def host_agent_plugins(ctx, manifests):
    """Names of plugins active in the host right now that can run inside a worker.

    Host-only plugins (UI, storage, services) are excluded, and so is any plugin
    whose required capabilities a worker cannot provide (e.g. ``runs``,
    ``plugin.catalog``, ``channel_manager``); what remains are agent extensions
    such as tools, prompt additions and hooks.
    """
    active = {name for name, handle in ctx.runtime.handles.items()
              if handle.state == "active" and name in manifests}
    caps = set()
    for name in DEFAULT_PLUGINS & active:
        caps.update(manifests[name].provides)
    pending = {name for name in active - DEFAULT_PLUGINS
               if not host_only(manifests[name]) and not getattr(manifests[name], "worker_only", False)}
    chosen = set()
    while True:
        ready = {name for name in pending
                 if {k for k in manifests[name].inject if not k.endswith("?")} <= caps}
        if not ready:
            return chosen
        chosen |= ready
        pending -= ready
        for name in ready:
            caps.update(manifests[name].provides)


def _recipe_sort_key(manifest):
    if manifest.name in DEFAULT_PLUGINS:
        group = 0
    elif getattr(manifest, "worker_only", False):
        group = 2
    else:
        group = 1
    return (group, manifest.name)


def _order_recipe(items):
    """Order worker plugins deterministically by dependency topology then (group, name).

    Host ``runtime.handles`` reflects live reload/toggle history; deriving worker order
    from it would permute tool schemas and system-prompt waterfalls after any plugin
    reload, invalidating prompt caches across active sessions.
    """
    remaining = list(items)
    ordered = []
    caps = {"run.context", "run.host"}
    while remaining:
        ready = [
            item for item in remaining
            if {k for k in item[0].inject if not k.endswith("?")} <= caps
        ]
        if not ready:
            ordered.extend(sorted(remaining, key=lambda item: _recipe_sort_key(item[0])))
            break
        ready.sort(key=lambda item: _recipe_sort_key(item[0]))
        chosen = ready[0]
        ordered.append(chosen)
        remaining.remove(chosen)
        caps.update(chosen[0].provides)
    return ordered


def recipe_for(ctx, extra=(), mode=()):
    """Plugins for one run: infrastructure, the mode's plugins and ``extra``.

    ``HOST_PLUGINS`` in ``mode`` expands to ``host_agent_plugins`` at call time.

    A mode plugin that also runs in the host follows the host: it is mounted
    with the host config while active there and skipped when the user disabled
    it. A ``worker_only`` mode plugin has no host state and is mounted from the
    catalog with its default config.
    """
    catalog = ctx.get("plugin.catalog")
    if catalog is None:
        raise RuntimeError("run-store requires the plugin catalog")
    manifests = catalog["preferences"].manifests
    mode = set(mode)
    if HOST_PLUGINS in mode:
        mode = (mode - {HOST_PLUGINS}) | host_agent_plugins(ctx, manifests)
    wanted = DEFAULT_PLUGINS | mode | set(extra)
    recipe = []

    def add(manifest, config):
        if host_only(manifest):
            raise ValueError(f"host plugin {manifest.name!r} cannot run in a worker")
        recipe.append((manifest, config))

    for name in sorted(ctx.runtime.handles):
        handle = ctx.runtime.handles[name]
        if name not in wanted or handle.state != "active":
            continue
        add(manifests[name], copy.deepcopy(handle.config))
    # The full prompt text (llm.prompt) is large and only the trace view shows it:
    # record it only while web-trace is active, unless ga-events was configured.
    trace = ctx.runtime.handles.get("web-trace")
    for manifest, config in recipe:
        if manifest.name == "ga-events":
            config.setdefault("record_prompt", trace is not None and trace.state == "active")
    if not any(manifest.name == "ga-core" for manifest, _ in recipe):
        raise RuntimeError("ga-core must be active before run-store")
    # Worker-only plugins requested by a host plugin (run-store.worker_plugins or
    # Runs.register_worker_plugin) need not be active in the host: they only make
    # sense inside a run. Mount them from the catalog with their default config.
    present = {manifest.name for manifest, _ in recipe}
    missing = []
    for name in sorted(set(extra) - present):
        if name in manifests:
            add(manifests[name], {})
        else:
            missing.append(name)
    for name in sorted(mode - present - set(extra)):
        if name not in manifests:
            missing.append(name)
        elif getattr(manifests[name], "worker_only", False):
            add(manifests[name], {})
    if missing:
        raise ValueError("worker plugins are not installed: " + ", ".join(missing))
    return _order_recipe(recipe)


class RpcError(RuntimeError):
    """A host RPC failed, was refused, timed out or the run was cancelled."""


class WorkerUserError(RuntimeError):
    """A known, non-sensitive failure whose message is safe to show to the user.

    Never construct this from arbitrary third-party exception text, file paths,
    or configuration values; pass only predefined or strictly sanitized text.
    """

    def __init__(self, message: str, *, preserve_state: bool = False):
        super().__init__(message)
        self.user_message = message
        self.preserve_state = preserve_state


def _safe_model_label(name, key) -> str:
    raw = name if isinstance(name, str) and name.strip() else (key if isinstance(key, str) else "")
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in raw).split())
    if not cleaned or "://" in cleaned or "=" in cleaned:
        return ""
    return cleaned[:64] + ("..." if len(cleaned) > 64 else "")


def _missing_model_message(name, key) -> str:
    label = _safe_model_label(name, key)
    if label:
        return f"The session's model ({label}) is no longer configured. Select an available model to continue."
    return "The session's model is no longer configured. Select an available model to continue."


def _emit_assistant_metadata(send, raw, *, missing_model: bool = False) -> None:
    if missing_model:
        send("event", name="assistant.metadata", data={"model": "", "reasoning_effort": None})
        return
    backend = getattr(getattr(raw, "llmclient", None), "backend", None)
    model = getattr(backend, "model", "") or getattr(backend, "name", "") or ""
    effort = getattr(backend, "reasoning_effort", None)
    send("event", name="assistant.metadata", data={
        "model": model if isinstance(model, str) else "",
        "reasoning_effort": effort if isinstance(effort, str) else None,
    })


class WorkerHost:
    """The ``run.host`` capability: a worker plugin's channel to the host process.

    ``call(service, body, timeout)`` blocks until the host's registered RPC
    handler answers (see ``Runs.register_rpc``); ``emit(name, data)`` sends a
    durable ``plugin.*`` run event to host subscribers; ``on_push(topic, fn)``
    receives ``Runs.push`` messages. Push listeners run on one dispatch thread.
    """

    def __init__(self, send, run_id, session_id):
        import queue
        self._send, self.run_id, self.session_id = send, run_id, session_id
        self.cancelled = threading.Event()
        self._pending, self._listeners, self._lock = {}, {}, threading.Lock()
        self._queue = queue.Queue()
        threading.Thread(target=self._dispatch, name="run-host-push", daemon=True).start()

    def call(self, service, body=None, timeout=60.0):
        import uuid
        if not isinstance(service, str) or not service:
            raise ValueError("rpc service name is required")
        if self.cancelled.is_set():
            raise RpcError("run was cancelled")
        rid = uuid.uuid4().hex
        slot = {"event": threading.Event(), "reply": None}
        with self._lock:
            self._pending[rid] = slot
        try:
            self._send("rpc", id=rid, service=service, body=body)
            if not slot["event"].wait(timeout):
                raise RpcError(f"host did not answer {service!r} within {timeout}s")
        except (OSError, ValueError, EOFError) as exc:
            raise RpcError(f"host unreachable ({type(exc).__name__})") from None
        finally:
            with self._lock:
                self._pending.pop(rid, None)
        reply = slot["reply"]
        if reply is None:
            raise RpcError("run was cancelled")
        if reply.get("error"):
            raise RpcError(reply["error"])
        return reply.get("result")

    def emit(self, name, data=None):
        if not isinstance(name, str) or not name:
            raise ValueError("event name is required")
        if not name.startswith("plugin."):
            name = "plugin." + name
        self._send("event", name=name, data=data)

    def on_push(self, topic, listener):
        if not callable(listener):
            raise TypeError("push listener must be callable")
        with self._lock:
            self._listeners.setdefault(topic, []).append(listener)

        def dispose():
            with self._lock:
                items = self._listeners.get(topic, [])
                if listener in items:
                    items.remove(listener)
        return dispose

    # -- called by the worker control thread -------------------------------------
    def _resolve(self, packet):
        with self._lock:
            slot = self._pending.get(packet.get("id"))
        if slot is not None:
            slot["reply"] = packet
            slot["event"].set()

    def _push(self, packet):
        self._queue.put((packet.get("topic"), packet.get("data")))

    def _dispatch(self):
        while True:
            topic, data = self._queue.get()
            if topic is None:
                return
            with self._lock:
                # Topic listeners get ``(data)``; ``"*"`` listeners get ``(topic, data)``.
                calls = [(fn, (data,)) for fn in self._listeners.get(topic, ())]
                calls += [(fn, (topic, data)) for fn in self._listeners.get("*", ())]
            for listener, args in calls:
                try:
                    listener(*args)
                except Exception:
                    logging.getLogger("gah.worker").exception("listener for %s failed", topic)

    def _close(self):
        self.cancelled.set()
        with self._lock:
            slots = list(self._pending.values())
        for slot in slots:
            slot["event"].set()
        self._queue.put((None, None))


def run_worker(connection, recipe, payload):
    # Importing/mounting GA only happens after spawn, never in the host's thread.
    from . import logfile
    if threading.current_thread() is threading.main_thread() and multiprocessing.parent_process() is not None:
        logfile.setup("worker")  # only in a real spawned worker, not when tests call it inline
    logging.getLogger("gah.worker").info("run %s start session=%s", payload.get("run_id"), payload.get("session_id"))
    from . import cacerts
    cacerts.install()  # every model call opens a new HTTPS connection
    from .kernel import Runtime
    from .sessions import apply_effort, capture, restore
    from .workspaces import Workspaces

    runtime = Runtime()
    send_lock = threading.Lock()
    started = False
    delta_buf = None      # [turn, part, [chunks...], base_data]
    delta_timer = None
    delta_sent_at = 0.0
    DELTA_COALESCE_SEC = 0.04  # coalesce consecutive assistant.delta bursts (first chunk immediate)

    def _flush_delta_locked():
        nonlocal delta_buf, delta_timer, delta_sent_at
        if delta_timer is not None:
            delta_timer.cancel()
            delta_timer = None
        if delta_buf is None:
            return
        turn, part, chunks, base_data = delta_buf
        delta_buf = None
        delta_sent_at = time.monotonic()
        merged = {**base_data, "turn": turn, "part": part, "text": "".join(chunks)}
        connection.send({"kind": "event", "name": "assistant.delta", "data": merged})

    def _flush_delta_timer():
        with send_lock:
            try:
                _flush_delta_locked()
            except (EOFError, OSError):
                pass

    def send(kind, **data):
        nonlocal delta_buf, delta_timer, delta_sent_at
        with send_lock:
            if (kind == "event" and data.get("name") == "assistant.delta"
                    and isinstance(data.get("data"), dict)):
                payload_d = data["data"]
                turn, part = payload_d.get("turn"), payload_d.get("part")
                text = payload_d.get("text") or ""
                now = time.monotonic()
                if delta_buf is not None and (delta_buf[0] != turn or delta_buf[1] != part):
                    _flush_delta_locked()
                if delta_buf is None and now - delta_sent_at >= DELTA_COALESCE_SEC:
                    delta_sent_at = now
                    connection.send(dict(kind=kind, **data))
                    return
                if delta_buf is None:
                    delta_buf = [turn, part, [text], payload_d]
                    delay = max(0.005, DELTA_COALESCE_SEC - (now - delta_sent_at))
                    delta_timer = threading.Timer(delay, _flush_delta_timer)
                    delta_timer.daemon = True
                    delta_timer.start()
                else:
                    delta_buf[2].append(text)
                return
            if delta_buf is not None:
                _flush_delta_locked()
            connection.send(dict(kind=kind, **data))

    try:
        workspace = payload["scope"]["workspace"]
        if not Path(workspace).is_dir():
            raise WorkerUserError("Workspace is no longer available.", preserve_state=True)
        os.chdir(workspace)
        runtime.ctx.provide("run.context", {**{key: payload[key] for key in ("session_id", "run_id")},
                                            "workspace": str(workspace)})
        # Provided before any plugin mounts so worker plugins can inject it.
        host = WorkerHost(send, payload["run_id"], payload["session_id"])
        runtime.ctx.provide("run.host", host)
        for manifest, config in recipe:
            runtime.add(manifest.to_plugin(), config)
        failed = [name for name, status in runtime.status().items() if status["state"] != "active"]
        if failed:
            raise RuntimeError("worker plugins failed to activate: " + ", ".join(failed))
        agent = runtime.ctx.get("agent")
        raw = runtime.ctx.get("ga.agent")
        state = payload["state"]
        initial_state = copy.deepcopy(state if isinstance(state, dict) else {})
        requested_key = initial_state.get("model_key")
        requested_model = initial_state.get("model")
        missing_model = False
        if requested_key or requested_model:
            hit = model_keys.find(getattr(raw, "llmclients", None), requested_key, requested_model)
            if hit is None:
                # Defer raising until the request actually reaches native GA
                # execution so agent.request plugins (e.g. ACP agents) can take over.
                missing_model = True
            else:
                raw.llmclient = hit[1]
        restore(raw, state)
        session_id = payload.get("session_id") or ""
        _pin_session_cache_keys(raw, session_id)
        if not missing_model:
            apply_effort(raw)

        def capture_state():
            captured = capture(raw)
            if missing_model:
                # Keep the session's original unconfigured model identity instead of
                # overwriting it with an unrelated default native client.
                captured["model"] = initial_state.get("model", "")
                captured["model_key"] = initial_state.get("model_key")
            if getattr(getattr(raw, "llmclient", None), "backend", None) is None and "raw" in initial_state:
                captured["raw"] = copy.deepcopy(initial_state["raw"])
            return captured

        def ensure_native_model(_request):
            nonlocal missing_model
            if not missing_model:
                return
            hit = model_keys.find(getattr(raw, "llmclients", None), requested_key, requested_model)
            if hit is None:
                raise WorkerUserError(_missing_model_message(requested_model, requested_key),
                                      preserve_state=True)
            i, raw.llmclient = hit
            if hasattr(raw, "llm_no"):
                raw.llm_no = i
            backend = getattr(raw.llmclient, "backend", None)
            if backend is not None:
                backend.history = copy.deepcopy(initial_state.get("raw", []))
            apply_effort(raw)
            _pin_session_cache_keys(raw, session_id)
            missing_model = False
            _emit_assistant_metadata(send, raw, missing_model=False)

        runtime.ctx.on("agent.native_before", ensure_native_model)
        # Reuse exactly the same workspace and project prompt hooks as single-agent
        # execution, with an immutable scope and no dependency on host selection.
        binding = SimpleNamespace(sessions=SimpleNamespace(agent=raw), active=payload["scope"])
        Workspaces.ga_project(raw, payload["scope"])
        def bind_scope(g, nxt):
            _pin_session_cache_keys(raw, session_id)
            return Workspaces.bind(binding, g, nxt)

        runtime.ctx.on("ga.agent_before", bind_scope)
        runtime.ctx.on("ga.llm_before", lambda g, nxt: Workspaces.inject(binding, g, nxt))
        runtime.ctx.on("agent.chunk", lambda text: send("event", name="agent.chunk", data=text))

        # GA ends a run "normally" after an empty model reply in some setups;
        # remember whether the final LLM call produced neither text nor tools.
        # GA also reports a failed model call (timeout, 503, broken stream) as
        # ordinary reply text, so such a run would otherwise count as done.
        last = {"empty": False, "failed": "", "tools": 0}

        def track_reply(g, nxt):
            r = g.get("response")
            text = str(getattr(r, "content", "") or "").strip()
            calls = getattr(r, "tool_calls", None)
            last["empty"] = r is not None and not text and not calls
            last["failed"] = text if r is not None and not calls and _llm_failed(text) else ""
            if calls:
                last["tools"] += 1
            return nxt(g)
        runtime.ctx.on("ga.llm_after", track_reply)
        for name in EVENTS:
            runtime.ctx.on(name, lambda data, event=name: send("event", name=event, data=data))

        def snapshot(_data):
            # The model context otherwise reaches the host only when the run ends,
            # so a host crash mid-run kept the transcript but lost every turn from
            # the context. Ship it after each turn; the host checkpoints it at once.
            # A wake-up that has not run a tool yet sends none, matching the
            # "wasted" rule below that keeps the session's prior state.
            if payload.get("source") in WAKE_SOURCES and not last["tools"]:
                return
            try:
                state = capture_state()
            except Exception:
                logging.getLogger("gah.worker").warning("run %s: state snapshot failed",
                                                        payload.get("run_id"), exc_info=True)
                return
            send("state", state=state)
        runtime.ctx.on("turn.end", snapshot)

        def control():
            try:
                while True:
                    packet = connection.recv()
                    kind = packet.get("kind")
                    if kind == "cancel":
                        break
                    if kind in ("rpc_result", "plugin_result"):
                        host._resolve(packet)
                    elif kind == "push":
                        host._push(packet)
            except (EOFError, OSError):
                pass
            host._close()
            agent.abort()

        threading.Thread(target=control, name="run-control", daemon=True).start()
        # Snapshot the worker's actual selection after restore/apply_effort, not
        # the host's currently selected session or its model defaults.
        _emit_assistant_metadata(send, raw, missing_model=missing_model)
        send("ready")
        started = True
        result = agent.run(payload["task"], source=payload.get("source", "user"),
                           images=payload.get("images") or None, timeout=payload.get("timeout"))
        if last["empty"] or last["failed"]:
            logging.getLogger("gah.worker").warning(
                "run %s ended after %s", payload.get("run_id"),
                "an empty model reply" if last["empty"] else "a failed model call")
            # A plugin-written wake-up that got no usable model output and ran no
            # tool added nothing but its own prompt. Returning no state keeps the
            # session as it was before the run, so repeated failed wake-ups cannot
            # push the real conversation out of the model's context.
            wasted = payload.get("source") in WAKE_SOURCES and not last["tools"]
            send("error", error=EMPTY_REPLY if last["empty"] else LLM_FAILED + last["failed"][:300],
                 state=None if wasted else capture_state())
        else:
            send("done", text=str(result or ""), state=capture_state())
    except Exception as error:
        # Once the agent has run, its history already contains this partial turn.
        # Return it so continuing the session matches the visible output. Setup
        # and pre-flight failures keep the host's prior state rather than an
        # empty or unrelated runtime.
        state = None
        if started and not (isinstance(error, WorkerUserError) and error.preserve_state):
            try:
                state = capture_state()
            except Exception:
                state = None
        # Keep the traceback in the local worker log (data/logs/worker-*.log) so the
        # failure can be diagnosed; unclassified exceptions may contain config
        # values, so the run record and UI still get only the exception class.
        logging.getLogger("gah.worker").exception("run %s failed", payload.get("run_id"))
        message = (error.user_message
                   if isinstance(error, WorkerUserError) and error.user_message
                   else f"Worker failed ({type(error).__name__})")
        send("error", error=message, state=state)
    finally:
        with send_lock:
            if delta_timer is not None:
                delta_timer.cancel()
                delta_timer = None
        runtime.dispose()
        connection.close()
