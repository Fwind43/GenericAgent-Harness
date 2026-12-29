"""GA-Harness worker adapter. Only a matching native trim consumes a budget."""
import copy
import inspect
import json
import sys
import threading
import time
from collections import OrderedDict, deque
from functools import cache, wraps
from pathlib import Path
from types import FunctionType

from .policy import (KEEP_RANGE, MAX_RULES, WINDOW_RANGE, ceiling, check_rules, compress_pays,
                     cut_cold, discount, learn, match_rule, parse_limits, parse_rules, plan,
                     read_price, usual_capacity)
from .prices import find, keep_fresh, load

CAPACITY = 80_000  # Default token capacity assumed for models that no table lists.
# Tokens per GA cost unit assumed for listed models until measured. Long prompts peak at
# 0.9 in recorded sessions, which the quarter that ceiling() leaves free absorbs.
RATE = 0.8
# Input tokens per request to stay under. Recorded sessions had more mistakes beyond it.
FOCUS = 64_000
# Tokens per cost unit assumed for that cap until measured. Guessing high would shrink the
# window, and so cut the history, at the start of every run.
FOCUS_RATE = 0.4
CAPACITY_RANGE = (1_000, 2_000_000)
GA_DEFAULT_WINDOW = 38_000           # llmcore.BaseSession default context_win
GA_DEFAULT_WINDOW_DEEPSEEK = 80_000  # llmcore default for deepseek models
CACHE_LIFE = 3_600  # Idle seconds after which most providers have dropped a prompt cache.
CACHE_LIFE_DEEPSEEK = 3 * 86_400     # DeepSeek keeps it on disk for hours to days.


def official_floor(model, original):
    """Lowest automatic window: GA's native default, unless the user configured less."""
    default = GA_DEFAULT_WINDOW_DEEPSEEK if "deepseek" in str(model or "").lower() else GA_DEFAULT_WINDOW
    return min(original, default)


def cache_life(model):
    """Idle seconds after which the provider has most likely dropped the prompt cache."""
    return CACHE_LIFE_DEEPSEEK if "deepseek" in str(model or "").lower() else CACHE_LIFE


NAME = "ga-adaptive-context"
EVENT = "plugin." + NAME + ".budget"


def reading(data):
    if not isinstance(data, dict) or data.get("reason") not in (
            "cache", "floor", "focus", "limit", "idle", "manual", "capacity"):
        return None
    keys = ("original", "window", "limit", "cost")
    if any(type(data.get(k)) is not int or data[k] < 0 for k in keys):
        return None
    if not data["original"] or not 0 < data["window"] <= data["limit"]:
        return None
    return {k: data[k] for k in (*keys, "reason")}


def mount_indicator(ctx, config, owner=None):
    """Host UI. ``config`` is the plugin's own live settings dict, ``owner`` its context."""
    owner = owner or ctx
    if not isinstance(config, dict):
        config = {}
    # Keep one small reading per recent run so a refresh needs no history scan.
    recent = OrderedDict()
    lock = threading.Lock()

    def rules_get(request):
        models = []
        try:
            catalog = owner.get("models")
            for item in (catalog.catalog().get("items") or []) if catalog else []:
                key = item.get("key")
                model = item.get("model")
                model = model.strip() if isinstance(model, str) else ""
                key = key if isinstance(key, str) else ""
                if model or key:
                    models.append({"model": model, "key": key, "name": str(item.get("name") or model)})
        except Exception:
            models = []  # The panel still works; it only loses suggestions.
        return 200, {"rules": parse_rules(config.get("manual_rules", "[]")), "models": models,
                     "window": list(WINDOW_RANGE), "keep": list(KEEP_RANGE), "max": MAX_RULES}

    def rules_post(request):
        body = request.get("body")
        try:
            if isinstance(body, (str, bytes)):
                body = json.loads(body)
            rules = check_rules(body.get("rules") if isinstance(body, dict) else None)
            raw = json.dumps(rules, ensure_ascii=False, separators=(",", ":"))
            if len(raw) > 8000:
                raise ValueError("too many rules to save")
        except (ValueError, TypeError, RecursionError) as error:
            return 400, {"error": str(error)}
        manager = owner.get("plugin.manager")
        if manager is not None:
            # Saves without remounting, so a running task does not block it.
            try:
                manager.update_config(NAME, {"manual_rules": raw})
            except (ValueError, RuntimeError) as error:
                return 409 if isinstance(error, RuntimeError) else 400, {"error": str(error)}
        # The same dict the next run's worker settings are copied from.
        config["manual_rules"] = raw
        return 200, {"ok": True, "rules": rules, "persisted": manager is not None}

    def remember(event):
        if event.get("name") != EVENT:
            return
        sid, rid = event.get("session_id"), event.get("run_id")
        value = reading(event.get("data"))
        if not sid or not rid or value is None:
            return
        with lock:
            recent[sid, rid] = dict(value, session_id=sid, run_id=rid, seq=event["seq"])
            recent.move_to_end((sid, rid))
            if len(recent) > 128:
                recent.popitem(last=False)

    def snapshot(state, nxt):
        messages = state.get("messages") or []
        rid = state.get("run_id") or (messages and messages[-1].get("run_id"))
        if rid:
            with lock:
                value = recent.get((state.get("session_id"), rid))
            if value:
                state[NAME] = value.copy()
        return nxt(state)

    ctx.on("run.event", remember)
    ctx.on("web.snapshot", snapshot)
    assets = Path(__file__).parent
    ctx.scope.add(ctx.get("web.host").register(
        NAME, script=assets / "client.js", style=assets / "client.css",
        routes={("GET", "rules"): rules_get, ("POST", "rules"): rules_post}))


def price_file():
    """Online prices on disk. The host keeps the file current, workers only read it."""
    from ga_harness import paths
    return paths.home() / (NAME + "-prices.json")


def serve_idle(ctx, _=None):
    """Host side: tell a worker how long its session has gone without a request."""
    runs = ctx.get("runs")

    def answer(body, call):
        # A run without an end time is still open and may be keeping the cache warm.
        ends = [row["ended"] for row in runs.listing(call.session_id, limit=2)
                if row["id"] != call.run_id]
        return time.time() - max(ends) if ends and all(ends) else None

    ctx.scope.add(runs.register_rpc(NAME, answer))


def compression_due(core, sess):
    """Whether the coming trim runs GA's periodic compression."""
    native = core.compress_history_tags
    # Some versions count calls on this function for all sessions, others on each session.
    counter = native if "interval" in inspect.signature(native).parameters else sess
    return (vars(counter).get("_cd", 0) + 1) % getattr(sess, "cut_msg_interval", 7) == 0


def compression_effect(core, history, cost):
    """Try GA's compression on a copy of ``history``, which takes up ``cost`` units.

    Returns the units saved and the units to reread: everything from the first
    changed message on is no longer in the cache.
    """
    native = core.compress_history_tags
    # A private copy of the function cannot print or move the shared call counter.
    scope = dict(native.__globals__, print=lambda *args, **kwargs: None)
    trial = scope[native.__name__] = FunctionType(native.__code__, scope, native.__name__,
                                                  native.__defaults__, native.__closure__)
    after = copy.deepcopy(history)
    trial(after, **({"interval": 1} if "interval" in inspect.signature(native).parameters else {}))
    costs = [core._message_cost(message) for message in after]
    first = next((n for n, message in enumerate(after) if message != history[n]), len(after))
    return cost - sum(costs), sum(costs[first:])


def apply(ctx, config):
    show = config.get("show_indicator", True) is True
    online = config.get("online_prices", True) is True
    if ctx.get("run.context") is None:
        # Requiring these services in the manifest would exclude us from workers.
        if ctx.has("plugin.catalog"):
            from ga_harness.kernel import Plugin
            parts = [Plugin(NAME + ".idle", serve_idle, inject=["runs"])]
            if show:
                parts.append(Plugin(NAME + ".ui", lambda sub, _=None: mount_indicator(sub, config, ctx),
                                    inject=["web.host"]))
            for part in parts:
                ctx.scope.add(ctx.runtime.add(part))
            if online:
                stop = threading.Event()
                ctx.scope.add(stop.set)
                threading.Thread(target=keep_fresh, args=(price_file(), stop),
                                 name=NAME + ".prices", daemon=True).start()
        return

    host = ctx.get("run.host")
    table = load(price_file())[1] if online else {}
    limits = parse_limits(config.get("model_limits", "{}"))
    rules = parse_rules(config.get("manual_rules", "[]"))

    def token_setting(name, default):
        value = config.get(name, default)
        valid = type(value) is int and CAPACITY_RANGE[0] <= value <= CAPACITY_RANGE[1]
        return value if valid else default

    default_capacity = token_setting("default_capacity", CAPACITY)
    focus_tokens = token_setting("focus_tokens", FOCUS)
    debug = config.get("debug") is True
    local = threading.local()
    installed = None
    active = True
    sent_at = None  # When this process last sent a request. Every run is a new process.

    def idle(since):
        """Seconds since the session's last request. Unknown is 0, as if still cached."""
        if since is not None:
            return time.time() - since
        try:
            return float(host.call(NAME, timeout=2.0))
        except Exception:
            return 0.0

    def adjust(core, history, sess, key, since):
        original = sess.context_win
        if type(original) is not int or original <= 0:
            return None
        track = getattr(local, "track", None)
        model = getattr(sess, "model", None)
        if not track or track["sess"] is not sess or track["key"] != key or track["model"] != model:
            track = local.track = {"sess": sess, "key": key, "model": model, "window": None,
                                   "rates": deque(maxlen=5), "hits": deque(maxlen=5),
                                   "sent": None, "fresh": False}
        # The median ignores one reading that leaked in from a parallel session.
        rates = sorted(track["rates"])
        rate = rates[len(rates) // 2] if rates else None
        price, usual = find(table, model) or (read_price(model), usual_capacity(model))
        capacity = limits.get(key, default_capacity)
        if usual and key not in limits and default_capacity == CAPACITY:
            capacity = usual  # A default the user changed applies to listed models too.
        # Every run starts unmeasured. Without an assumed rate, a run would open at the
        # native window and cut the history the previous run kept.
        limit = ceiling(capacity, original, rate or (RATE if usual else None))
        # Automatic mode never goes below GA's own default window (or a smaller configured one).
        minimum = official_floor(model, original)
        if key not in limits:
            limit = max(limit, minimum)
        # Both native ask paths have appended the new input by this point.
        cost = track["cost"] = sum(core._message_cost(message) for message in history)
        # Match the request model first. Old panels saved configuration keys.
        rule = match_rule(rules, model.strip() if isinstance(model, str) else None)
        if rule is None:
            rule = match_rule(rules, key)
        if rule and rule.get("cache_price") is not None:
            price = rule["cache_price"]
        manual = track["manual"] = rule is not None and "max_window" not in rule
        if manual:
            # The user's fixed window and keep rate. Nothing adapts or is learned.
            window = limit = rule["window"]
            keep, reason = rule["keep"] / 100, "manual"
        else:
            # The floor decides what a cut keeps. The plan only adds headroom above it.
            floor = rule["window"] if rule else min(minimum, limit)
            focused = False
            if rule:
                known = limits.get(model) if isinstance(model, str) and model in limits else limits.get(key)
                # Every run is a new process. Waiting for a measured rate would drop to the
                # floor, and so cut the history, at the start of each run. Known capacity wins.
                limit = rule["max_window"]
                if known is not None:
                    limit = min(limit, ceiling(known, floor, rate or 1.0))
            else:
                # Longer input is less accurate, however little the cached part costs.
                focus = max(minimum, int(focus_tokens / (rate or FOCUS_RATE)) // 3)
                focused, limit = focus < limit, min(focus, limit)
            native = getattr(sess, "trim_keep_rate", 0.6)
            valid = type(native) in (int, float) and 0 < native <= 1
            best = plan(floor, limit, native if valid else 0.6, track["hits"], price)
            window, reason = best.window, best.reason
            if focused and reason == "limit":
                reason = "focus"
            keep = best.keep if valid else None  # GA deals with its own invalid rate.
        changed, track["window"] = track["window"] != window, window

        @cache
        def expired():
            """Whether the cache is gone. May ask the host, once, so check it last."""
            return idle(since) > cache_life(model)

        cap, share = window, keep
        # Native history cost uses three units per window unit, not raw tokens.
        if (not manual and keep is not None and cost <= 3 * window
                and cut_cold(best, cost) and expired()):
            # The cache is gone, so everything sent now costs full price. GA cuts only
            # above its cap: set that just below the history and keep the same target.
            cap = (cost - 1) // 3
            share, reason = keep * window / cap, "idle"
        if debug and (changed or reason == "idle"):
            print(f"[ga-adaptive-context] original={original} window={window} "
                  f"limit={limit} cost={cost} reason={reason} "
                  f"rate={rate} keep={keep}", file=sys.stderr)
        if show and host is not None:
            # Usage changes even when the budget holds. Never send history or model keys.
            try:
                host.emit(EVENT, {
                    "original": original, "window": window, "limit": limit,
                    "cost": cost, "reason": reason,
                })
            except Exception:
                pass  # An unavailable UI channel must not change the native trim.
        defer = False
        if config.get("cache_first", True) is True and reason != "idle":
            # Periodic compression rewrites cached history. Hold it back unless it pays.
            try:
                if compression_due(core, sess):
                    saved, redo = compression_effect(core, history, cost)
                    defer = not compress_pays(window, keep or best.keep,
                                              discount(track["hits"], price),
                                              cost, saved, 0 if expired() else redo)
            except Exception:
                pass  # An unknown GA version keeps its own schedule.
        return cap, share, track, defer

    def live_stats(core, sess):
        """Newer GA keeps stats on the session; older GA only has the global STATS."""
        own = getattr(sess, "stats", None)
        return own if isinstance(own, dict) else getattr(core, "STATS", None)

    def install(core):
        nonlocal installed
        if installed is not None:
            return installed[0] is core
        trim = getattr(core, "trim_messages_history", None)
        if not callable(trim) or not callable(getattr(core, "_message_cost", None)):
            return False

        @wraps(trim)
        def wrapped(history, sess):
            nonlocal sent_at
            pending = getattr(local, "pending", None)
            if not active or not pending or pending[0] is not sess:
                return trim(history, sess)
            local.pending = None
            since, sent_at = sent_at, time.time()
            # Never retry a native trim: it edits history in place, even on error.
            try:
                chosen = adjust(core, history, sess, *pending[1:], since)
            except Exception:
                chosen = None
            if chosen is None:
                return trim(history, sess)
            window, keep, track, defer = chosen
            # GA holds the session lock throughout this call. Restore before I/O.
            original = sess.context_win
            own = vars(sess)
            had = "trim_keep_rate" in own
            kept = own.get("trim_keep_rate")
            had_interval = "cut_msg_interval" in own
            interval = own.get("cut_msg_interval")
            try:
                sess.context_win = window
                if keep is not None:
                    sess.trim_keep_rate = keep
                if defer:
                    # GA checks call_count % interval. Leave forced compression
                    # and the shared counter alone; change only this session.
                    own["cut_msg_interval"] = sys.maxsize
                result = trim(history, sess)
            finally:
                if defer:
                    if had_interval:
                        own["cut_msg_interval"] = interval
                    else:
                        own.pop("cut_msg_interval", None)
                sess.context_win = original
                if keep is not None:
                    if had:
                        sess.trim_keep_rate = kept
                    else:
                        own.pop("trim_keep_rate", None)
            try:
                # What is about to be sent, to pair with the usage it reports.
                sent = sum(core._message_cost(m) for m in history)
                # Only a request that extends the previous one shows the steady hit rate.
                track["steady"] = track["sent"] is not None and sent >= track["cost"]
                track["sent"] = sent
                track["mark"] = (live_stats(core, sess) or {}).get("t_start")
                track["fresh"] = not track.get("manual")
            except Exception:
                track["sent"], track["fresh"] = None, False
            return result

        installed = (core, trim, wrapped)
        core.trim_messages_history = wrapped
        return True

    def before(g, nxt):
        local.pending = None
        core = sys.modules.get("llmcore")
        client = g.get("client")
        sess = getattr(client, "backend", None)
        if (core is not None and isinstance(sess, getattr(core, "BaseSession", ()))
                and not isinstance(sess, getattr(core, "MixinSession", ())) and install(core)):
            key = getattr(client, "_gah_key", None)
            local.pending = (sess, key)
        return nxt(g)

    def after(g, nxt):
        local.pending = None
        track = getattr(local, "track", None)
        if active and installed and track and track["fresh"]:
            track["fresh"] = False
            try:
                sess = track["sess"]
                stats = live_stats(installed[0], sess)
                # The old STATS is process-wide: accept only a request this session just made.
                if (getattr(g.get("client"), "backend", None) is sess
                        and isinstance(stats, dict)
                        and stats.get("session") == getattr(sess, "name", None)
                        and stats.get("t_start") != track.get("mark")):
                    rate = learn(stats.get("inp"), track["sent"])
                    if rate is not None:
                        track["rates"].append(rate)
                        cached = stats.get("cached")
                        if type(cached) is not int or not 0 <= cached <= stats["inp"]:
                            track["hits"].clear()
                        elif track["steady"]:
                            track["hits"].append(cached / stats["inp"])
            except Exception:
                pass  # Learning is optional. The ceiling stays where it was.
        return nxt(g)

    def dispose():
        nonlocal active
        active = False
        local.pending = local.track = None
        if installed:
            core, trim, wrapped = installed
            if core.trim_messages_history is wrapped:
                core.trim_messages_history = trim

    ctx.scope.add(dispose)
    ctx.on("ga.llm_before", before)
    ctx.on("ga.llm_after", after)
