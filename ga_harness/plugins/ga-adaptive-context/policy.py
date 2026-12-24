"""Window policy in GA's own cost units. No GA imports or message storage."""
import json
import math
import re
from typing import NamedTuple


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


def ceiling(capacity, original, rate):
    """Largest window, in GA units, that fits ``capacity`` tokens.

    Stays at the native window until a rate is measured. A quarter of the
    capacity is left for output and estimation error.
    """
    if rate is None:
        return original
    return max(1, int(capacity * 0.75 / rate) // 3)


GROWTH = 11_000  # Cost units one call adds, fitted on recorded sessions.
READ_PRICE = 10  # Cached input price in percent when a rule does not set one.


class Plan(NamedTuple):
    window: int
    keep: float  # Share of the window GA keeps when it cuts.
    reason: str


def plan(floor, limit, share, hits=(), price=None):
    """The window that spends least on input over many calls.

    A cut keeps ``share`` of the floor window and reads it uncached once.
    Headroom above that postpones the next cut, but each call then pays the
    cached price for the extra history. The square root is where the two costs
    meet. ``hits`` are the shares of earlier requests read back from cache:
    poor hits make history expensive and pull the window to the floor. Fewer
    than three readings count as full hits.
    """
    low, high = 3 * min(floor, limit), 3 * limit
    kept = share * low
    hit = sum(hits) / len(hits) if len(hits) > 2 else 1
    saved = min(0.99, hit * (1 - (READ_PRICE if price is None else price) / 100))
    best = kept + math.sqrt(2 * kept * GROWTH * saved / (1 - saved))
    window = int(min(high, max(low, best))) // 3
    reason = ("capacity" if limit < floor else "floor" if best <= low
              else "limit" if best >= high else "cache")
    return Plan(window, kept / (3 * window), reason)


def cut_cold(plan, cost):
    """Whether an expired cache makes this the cheapest moment to cut.

    Everything is read uncached anyway, so a cut costs no extra replay.
    """
    return cost > 3 * plan.window * (1 + plan.keep) / 2
