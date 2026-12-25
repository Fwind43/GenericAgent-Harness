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
READ_PRICE = 10  # Cached input price in percent, for models not listed below.
# Cached input price in percent of uncached input, or of a cache write where one is billed.
# From LiteLLM and models.dev, 2026-12-25. The first match wins.
PRICES = tuple((re.compile(pattern), price) for pattern, price in (
    (r"claude-fable-5[-.][1-9](?!\d)", 2),
    (r"claude-(opus|sonnet)-5[-.][5-9](?!\d)", 4),
    (r"claude", 8),
    (r"gpt-[\d.]+-pro", 100),  # Bills cached input in full.
    (r"gpt-6\.\d", 4),
    (r"gpt-(5\.6|6)", 8),
    (r"gpt-4\.1", 25),
    (r"gpt-4o", 50),
    (r"gemini-(4|helium)", 5),
    (r"grok-4\.[67]", 25),
    (r"grok-4", 16),
    (r"deepseek-(v4[.\d]*-)?pro", 3),
    (r"deepseek-(v4|flash)", 2),
    (r"kimi-k3\.1-pro-(highspeed|prime)", 5),
    (r"kimi-k2", 18),
    (r"glm", 20),
    (r"minimax-m4", 6),
    (r"minimax-m3(?!\.)", 20),
    (r"minimax-m2\.7", 16),
    (r"minimax-m2", 8),
    (r"qwen-?4", 4),
    (r"qwen3\.[568]", 9),
    (r"qwen", 16),
))
# Token capacity to assume for families that hosts commonly serve with at least 200K. The
# first match wins. Haiku 5.5 costs 5x above 100K tokens and Grok 4 fast 2x above 128K. A
# window fills at most three quarters of its capacity, so these two stay below that step.
CAPACITIES = tuple((re.compile(pattern), tokens) for pattern, tokens in (
    (r"claude-(haiku-(5[-.]5|latest)|5[-.]5-haiku)", 133_000),
    (r"grok-4[.\d]*-fast", 170_000),
    (r"claude|gpt-(4\.1|[56])|gemini|grok-4|deepseek-(v4|flash)", 200_000),
))


class Plan(NamedTuple):
    window: int
    keep: float  # Share of the window GA keeps when it cuts.
    reason: str


def lookup(table, model, default):
    """Value of the first pattern in ``table`` that occurs in a model name."""
    name = str(model or "").lower()
    return next((value for pattern, value in table if pattern.search(name)), default)


def read_price(model):
    """Cached input price of a model, in percent of uncached input."""
    return lookup(PRICES, model, READ_PRICE)


def usual_capacity(model):
    """Tokens to assume for a listed model family, or None."""
    return lookup(CAPACITIES, model, None)


def discount(hits, price):
    """Share of the uncached price saved on history that is already cached.

    ``hits`` are the shares of earlier requests read back from cache. Fewer than
    three readings count as full hits.
    """
    hit = sum(hits) / len(hits) if len(hits) > 2 else 1
    return min(0.99, hit * (1 - price / 100))


def plan(floor, limit, share, hits=(), price=READ_PRICE):
    """The window that spends least on input over many calls.

    A cut keeps ``share`` of the floor window and reads it uncached once.
    Headroom above that postpones the next cut, but each call then pays the
    cached price for the extra history. The square root is where the two costs
    meet. A low hit rate makes history expensive and pulls the window to the floor.
    """
    low, high = 3 * min(floor, limit), 3 * limit
    kept = share * low
    saved = discount(hits, price)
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


def compress_pays(window, keep, off, cost, saved, redo):
    """Whether GA's periodic compression costs less than it saves.

    It rewrites old messages, so ``redo`` units that sat in the cache are read
    uncached again. In return every call until the next cut reads ``saved`` units
    less, and that cut, which rereads all it keeps, comes later. ``off`` is the
    discount on cached history.
    """
    cap, kept = 3 * window, 3 * window * keep
    calls = max(0, cap - cost) / GROWTH
    return saved * (calls * (1 - off) + off * kept / max(1, cap - kept)) > redo * off
