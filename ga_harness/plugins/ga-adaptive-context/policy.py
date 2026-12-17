"""Window policy in GA's own cost units. No GA imports or message storage."""
from dataclasses import dataclass
import json
import re


def parse_limits(raw):
    """Exact model keys mapped to the model's capacity in tokens."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate model key")
        return result

    try:
        limits = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError):
        return {}
    if not isinstance(limits, dict):
        return {}
    return {k: n for k, n in limits.items()
            if k.strip() and k != "*" and type(n) is int and 0 < n <= 2_000_000}


WINDOW_RANGE = (1_000, 2_000_000)  # Manual window, in GA's context_win units.
KEEP_RANGE = (10, 100)             # Manual trim keep rate, in percent.
MAX_RULES = 40


def check_rules(rules):
    """Strictly validate manual rules from the settings panel.

    Fixed: window + keep. Adaptive: window floor + max_window, optional cache price %.
    """
    if not isinstance(rules, list):
        raise ValueError("rules must be a list")
    if len(rules) > MAX_RULES:
        raise ValueError(f"at most {MAX_RULES} rules")
    result, seen = [], set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("each rule must be an object")
        pattern = rule.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 120:
            raise ValueError("pattern must be 1-120 characters")
        pattern = pattern.strip()
        if pattern.lower() in seen:
            raise ValueError(f"duplicate pattern: {pattern}")
        seen.add(pattern.lower())
        window, keep = rule.get("window"), rule.get("keep")
        if type(window) is not int or not WINDOW_RANGE[0] <= window <= WINDOW_RANGE[1]:
            raise ValueError(f"window must be an integer in {WINDOW_RANGE[0]}-{WINDOW_RANGE[1]}")
        if 'max_window' in rule:
            high = rule['max_window']
            if type(high) is not int or not window < high <= WINDOW_RANGE[1]:
                raise ValueError('max_window must exceed window and be at most 2000000')
            item = {'pattern': pattern, 'window': window, 'max_window': high}
            if 'cache_price' in rule:
                price = rule['cache_price']
                if type(price) is not int or not 0 <= price <= 100:
                    raise ValueError('cache_price must be an integer percentage from 0 to 100')
                item['cache_price'] = price
            result.append(item)
            continue
        if 'cache_price' in rule:
            raise ValueError('cache_price requires max_window')
        if type(keep) is not int or not KEEP_RANGE[0] <= keep <= KEEP_RANGE[1]:
            raise ValueError(f"keep must be an integer in {KEEP_RANGE[0]}-{KEEP_RANGE[1]}")
        result.append({"pattern": pattern, "window": window, "keep": keep})
    return result


def parse_rules(raw):
    """Saved manual rules; anything malformed means no manual rules at all."""
    try:
        return check_rules(json.loads(raw))
    except (ValueError, TypeError, RecursionError):
        return []


def glob(pattern):
    """Case-insensitive matcher where only ``*`` and ``?`` are wildcards."""
    body = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.compile(body, re.IGNORECASE | re.DOTALL).fullmatch


def match_rule(rules, key):
    """The rule for a model key: an exact pattern first, then the first glob hit."""
    if not isinstance(key, str) or not key:
        return None
    for rule in rules:
        if rule["pattern"].lower() == key.lower():
            return rule
    for rule in rules:
        if glob(rule["pattern"])(key):
            return rule
    return None


def learn(tokens, cost):
    """Provider tokens per GA cost unit, from one request's reported input.

    The system prompt and tool schemas are billed too, so this errs high and
    the resulting ceiling errs small. Clamped against a stray reading.
    """
    if type(tokens) is not int or tokens <= 0 or cost <= 0:
        return None
    return min(1.5, max(0.25, tokens / cost))


def ceiling(capacity, original, rate, explicit):
    """Window ceiling for a model that holds ``capacity`` tokens.

    Stays at the native window until a rate is measured. A quarter of the
    capacity is left for output and estimation error. Only an explicit
    per-model capacity may go below the native window.
    """
    if not capacity or rate is None:
        return original
    window = max(1, int(capacity * 0.75 / rate) // 3)
    return window if explicit else max(original, window)


def keep_rate(native, cap, growth):
    """Share of ``cap`` to keep so the next cut is about 12 turns away."""
    if len(growth) < 3 or cap <= 0:
        return native
    step = sorted(growth)[len(growth) // 2]
    return round(min(0.8, max(0.3, 1 - 12 * step / cap)), 2)


@dataclass(frozen=True)
class Budget:
    window: int
    quiet: int = 0
    reason: str = "start"


def decide(previous, original, limit, percent, cost, busy, floor=None):
    """Grow before GA sees a full window. Delay contraction across quiet turns."""
    base = min(limit, floor or max(1, original * percent // 100))
    current = min(limit, max(base, previous.window if previous else base))
    # GA uses 3 cost units per window unit. Leave more headroom for tools.
    load = 65 if busy else 80
    need = (cost * 100 + 3 * load - 1) // (3 * load)
    step = max(1, (original + 4) // 5)
    if need > current:
        target = min(limit, max(current + step, need))
        return Budget(target, 0, "tools" if busy else "pressure")
    if not busy and current > base and cost * 100 <= current * 3 * 40:
        quiet = (previous.quiet if previous else 0) + 1
        if quiet >= 3:
            # Contraction must never trigger a history cut on its own.
            return Budget(max(base, need, current - step), 0, "quiet")
        return Budget(current, quiet, "hold")
    return Budget(current, 0, "hold" if previous else "start")


def worth_expanding(samples, price, keep):
    """Approximate relative input costs around the next cut, not a bill.

    A cut replays the retained prefix cold once. Keeping the extra history
    bills it for three more calls at the observed blended hit/miss price.
    Common suffix and token conversion cancel. No samples: stay adaptive.
    """
    if price is None or len(samples) < 3:
        return True
    hit = sum(cached for _, cached in samples) / sum(total for total, _ in samples)
    discount = hit * (1 - price / 100)
    replay = keep * discount
    extra = 3 * (1 - keep) * (1 - discount)
    return replay > extra
