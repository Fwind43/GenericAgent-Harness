"""GA-Harness worker adapter. Only a matching native trim consumes a budget."""
import json
import sys
import threading
from collections import OrderedDict, deque
from functools import wraps
from pathlib import Path

from .policy import (Budget, worth_expanding, KEEP_RANGE, MAX_RULES, WINDOW_RANGE, ceiling, check_rules, decide,
                     keep_rate, learn, match_rule, parse_limits, parse_rules)

CAPACITY = 80_000  # Default token capacity assumed for unlisted models.
CAPACITY_RANGE = (1_000, 2_000_000)
GA_DEFAULT_WINDOW = 38_000           # llmcore.BaseSession default context_win
GA_DEFAULT_WINDOW_DEEPSEEK = 80_000  # llmcore default for deepseek models


def official_floor(model, original):
    """Lowest automatic window: GA's native default, unless the user configured less."""
    default = GA_DEFAULT_WINDOW_DEEPSEEK if "deepseek" in str(model or "").lower() else GA_DEFAULT_WINDOW
    return min(original, default)


NAME = "ga-adaptive-context"
EVENT = "plugin." + NAME + ".budget"


def reading(data):
    if not isinstance(data, dict) or data.get("reason") not in (
            "start", "hold", "pressure", "tools", "quiet", "manual", "economy", "capacity"):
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


def apply(ctx, config):
    show = config.get("show_indicator", True) is True
    if ctx.get("run.context") is None:
        # A web.host dependency on the manifest would exclude us from workers.
        if show and ctx.has("plugin.catalog"):
            from ga_harness.kernel import Plugin
            view = Plugin(NAME + ".ui", lambda sub, _=None: mount_indicator(sub, config, ctx),
                          inject=["web.host"])
            ctx.scope.add(ctx.runtime.add(view))
        return

    host = ctx.get("run.host") if show else None
    limits = parse_limits(config.get("model_limits", "{}"))
    rules = parse_rules(config.get("manual_rules", "[]"))
    percent = config.get("base_percent", 60)
    if type(percent) is not int or not 20 <= percent <= 100:
        percent = 60
    default_capacity = config.get("default_capacity", CAPACITY)
    if type(default_capacity) is not int or not CAPACITY_RANGE[0] <= default_capacity <= CAPACITY_RANGE[1]:
        default_capacity = CAPACITY
    debug = config.get("debug") is True
    local = threading.local()
    installed = None
    active = True

    def adjust(core, history, sess, key, busy):
        original = sess.context_win
        if type(original) is not int or original <= 0:
            return None
        track = getattr(local, "track", None)
        model = getattr(sess, "model", None)
        if not track or track["sess"] is not sess or track["key"] != key or track["model"] != model:
            local.last = None
            track = local.track = {"sess": sess, "key": key, "rates": deque(maxlen=5),
                                   "model": model, "samples": deque(maxlen=5),
                                   "growth": deque(maxlen=8), "sent": None, "fresh": False}
        # The median ignores one reading that leaked in from a parallel session.
        rates = sorted(track["rates"])
        rate = rates[len(rates) // 2] if rates else None
        limit = ceiling(limits.get(key, default_capacity), original, rate, True)
        # Automatic mode never goes below GA's own default window (or a smaller configured one).
        minimum = official_floor(model, original)
        if key not in limits:
            limit = max(limit, minimum)
        # Both native ask paths have appended the new input by this point.
        cost = sum(core._message_cost(message) for message in history)
        if track["sent"] is not None and cost > track["sent"]:
            track["growth"].append(cost - track["sent"])
        # Match the request model first. Old panels saved configuration keys.
        rule = match_rule(rules, model.strip() if isinstance(model, str) else None)
        if rule is None:
            rule = match_rule(rules, key)
        if rule is not None and "max_window" not in rule:
            # Manual: the user's fixed window and keep rate. Nothing adapts or is learned.
            changed = track.get("manual") is not True
            track["manual"] = True
            local.last = None
            window = limit = rule["window"]
            keep, reason = rule["keep"] / 100, "manual"
        else:
            track["manual"] = False
            last = getattr(local, "last", None)
            previous = None
            if last and last[0] is sess and last[1:3] == (key, original):
                previous = last[3]
            floor = rule["window"] if rule else max(min(minimum, limit), original * percent // 100)
            if rule:
                known = limits.get(model) if isinstance(model, str) and model in limits else limits.get(key)
                # Start at the requested floor before calibration. Known capacity wins.
                if known is not None:
                    safe = ceiling(known, floor, rate or 1.0, True)
                    limit = min(rule["max_window"], safe, floor if rate is None else safe)
                else:
                    limit = floor if rate is None else rule["max_window"]
            budget = decide(previous, original, limit, percent, cost, busy, floor)
            native = getattr(sess, "trim_keep_rate", 0.6)
            valid = type(native) in (int, float) and 0 < native <= 1
            growth = list(track["growth"])
            if rule and limit < floor:
                budget = Budget(limit, 0, "capacity")
            elif rule and valid and previous and floor <= previous.window < budget.window:
                retained = keep_rate(native, previous.window * 3, growth)
                if not worth_expanding(track["samples"], rule.get("cache_price"), retained):
                    budget = Budget(previous.window, 0, "economy")
            local.last = (sess, key, original, budget)
            window, reason = budget.window, budget.reason
            changed = previous is None or previous.window != window
            keep = keep_rate(native, window * 3, growth) if valid else None
        if debug and changed:
            print(f"[ga-adaptive-context] original={original} window={window} "
                  f"limit={limit} cost={cost} reason={reason} "
                  f"rate={rate} keep={keep}", file=sys.stderr)
        if host is not None:
            # Usage changes even when the budget holds. Never send history or model keys.
            try:
                host.emit(EVENT, {
                    "original": original, "window": window, "limit": limit,
                    "cost": cost, "reason": reason,
                })
            except Exception:
                pass  # An unavailable UI channel must not change the native trim.
        # Native history cost uses three units per window unit, not raw tokens.
        defer = config.get("cache_first", True) is True and cost * 100 < window * 3 * 85
        return window, keep, track, defer

    def install(core):
        nonlocal installed
        if installed is not None:
            return installed[0] is core
        trim = getattr(core, "trim_messages_history", None)
        if not callable(trim) or not callable(getattr(core, "_message_cost", None)):
            return False

        @wraps(trim)
        def wrapped(history, sess):
            pending = getattr(local, "pending", None)
            if not active or not pending or pending[0] is not sess:
                return trim(history, sess)
            local.pending = None
            # Never retry a native trim: it edits history in place, even on error.
            try:
                plan = adjust(core, history, sess, *pending[1:])
            except Exception:
                plan = None
            if plan is None:
                return trim(history, sess)
            window, keep, track, defer = plan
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
                track["sent"] = sum(core._message_cost(m) for m in history)
                track["mark"] = getattr(core, "STATS", {}).get("t_start")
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
            busy = any(isinstance(m, dict) and m.get("tool_results")
                       for m in (g.get("messages") or ()))
            local.pending = (sess, key, busy)
        return nxt(g)

    def after(g, nxt):
        local.pending = None
        track = getattr(local, "track", None)
        if active and installed and track and track["fresh"]:
            track["fresh"] = False
            try:
                sess = track["sess"]
                stats = getattr(installed[0], "STATS", None)
                # STATS is process-wide: accept only a request this session just made.
                if (getattr(g.get("client"), "backend", None) is sess
                        and isinstance(stats, dict)
                        and stats.get("session") == getattr(sess, "name", None)
                        and stats.get("t_start") != track.get("mark")):
                    rate = learn(stats.get("inp"), track["sent"])
                    if rate is not None:
                        track["rates"].append(rate)
                        cached = stats.get("cached")
                        if type(cached) is int and 0 <= cached <= stats["inp"]:
                            track["samples"].append((stats["inp"], cached))
                        else:
                            track["samples"].clear()
            except Exception:
                pass  # Learning is optional. The ceiling stays where it was.
        return nxt(g)

    def dispose():
        nonlocal active
        active = False
        local.pending = local.last = local.track = None
        if installed:
            core, trim, wrapped = installed
            if core.trim_messages_history is wrapped:
                core.trim_messages_history = trim

    ctx.scope.add(dispose)
    ctx.on("ga.llm_before", before)
    ctx.on("ga.llm_after", after)
