"""Online model prices. The host condenses them into a small file that workers only read."""
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict

URL = "https://models.dev/api.json"
TIMEOUT = 30
MAX_BODY = 50_000_000  # Bytes after decompression. The table has about 7.5 MB.
MIN_MODELS = 200  # Fewer usable models mean that the format has changed.
REFRESH, RETRY = 86_400, 3_600  # Seconds to the next check after a success or a failure.
FORMAT = 1  # Raise it when condense() changes, so that stored tables are rebuilt.
TOP_CAPACITY = 200_000  # Some hosts serve far less context than the maker. Never assume more.
# models.dev provider and the first word of the models it makes. Its price beats a reseller's.
MAKERS = {"anthropic": "claude", "openai": "gpt", "google": "gemini", "deepseek": "deepseek",
          "xai": "grok", "moonshotai": "kimi", "zai": "glm", "zhipuai": "glm",
          "minimax": "minimax", "alibaba": "qwen"}
# Words that pick a mode of the same model at the same price.
MODES = {"thinking", "reasoning", "latest", "minimal", "low", "medium", "high", "xhigh", "max"}


def words(name):
    """Letter and digit groups of a model name, without its host, date or options."""
    name = str(name or "")[:120].lower().rsplit("/", 1)[-1]
    name = re.sub(r"-v\d+:\d+$|\[.*?\]|\(.*?\)|:.*|[-@.]?20\d\d-?\d\d-?\d\d", "", name)
    return re.findall(r"[a-z]+|\d+", re.sub(r"^([a-z]+\.)+", "", name))


def key(parts):
    """Lookup key without word order: claude-5.5-opus is claude-opus-5-5."""
    return " ".join(sorted(p for p in parts if p.isalpha()) + [p for p in parts if p.isdigit()])


def offer(model):
    """(price, first long-context surcharge or 0, context) of one listing, None if unusable."""
    try:
        cost = model["cost"]
        # Rewritten history pays for a cache write where that costs more than plain input.
        full = max(cost["input"], cost.get("cache_write") or 0)
        price = round(cost["cache_read"] / full * 100, 1)
        steps = [(tier.get("tier") or {}).get("size") for tier in cost.get("tiers") or ()]
        step = int(min(filter(None, steps), default=0))
        context = int(model["limit"]["context"])
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return None
    return (price, step, context) if 0 < price <= 100 and step >= 0 and context > 0 else None


def condense(data):
    """{model key: [cached input price in percent of uncached, token capacity]}"""
    offers = defaultdict(list)
    for host, entry in data.items():
        for name, model in (entry.get("models") or {}).items():
            found, parts = offer(model), words(name)
            if found and len(parts) > 1:
                offers[key(parts)].append((MAKERS.get(host) == parts[0], *found))
    table = {}
    for name, rows in offers.items():
        # The maker's price counts. All hosts vote if it lists several prices or none.
        own = [row for row in rows if row[0]] or rows
        votes = Counter(row[1] for row in rows)
        price = max((row[1] for row in own), key=votes.get)
        step = Counter(row[2] for row in own).most_common(1)[0][0]
        # Nine in ten hosts serve at least this much. A window fills at most three quarters
        # of its capacity, so it stays below the surcharge.
        contexts = sorted(row[3] for row in rows)
        table[name] = [price, min(TOP_CAPACITY, contexts[len(contexts) // 10],
                                  step * 4 // 3 or TOP_CAPACITY)]
    return table


def find(table, model):
    """[price, capacity] of a model name in a condensed table, or None."""
    parts = words(model)
    return table.get(key(parts)) or table.get(key([p for p in parts if p not in MODES]))


def load(path):
    """(etag, table) from disk. An unreadable or outdated file counts as no table."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["format"] != FORMAT:
            return None, {}
        return data["etag"], {
            name: [price, capacity] for name, (price, capacity) in data["models"].items()
            if 0 < price <= 100 and type(capacity) is int and 0 < capacity <= TOP_CAPACITY}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, {}


def save(path, etag, table):
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        draft.write_text(json.dumps({"format": FORMAT, "etag": etag, "models": table},
                                    separators=(",", ":")), encoding="utf-8")
        os.replace(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def download(etag=None):
    """(etag, data) of the online table, or None if it still matches ``etag``."""
    headers = {"User-Agent": "ga-harness-adaptive-context", "Accept-Encoding": "gzip"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers=headers),
                                    timeout=TIMEOUT) as response:
            packed = response.headers.get("Content-Encoding") == "gzip"
            body = (gzip.GzipFile(fileobj=response) if packed else response).read(MAX_BODY + 1)
            etag = response.headers.get("ETag")
    except urllib.error.HTTPError as error:
        if error.code == 304:
            return None
        raise
    if len(body) > MAX_BODY:
        raise ValueError("price table is too large")
    return etag, json.loads(body)


def refresh(path):
    """Update the stored table once a day. Returns the seconds until the next check."""
    etag, table = load(path)
    try:
        age = time.time() - path.stat().st_mtime if table else REFRESH
        if 0 <= age < REFRESH:
            return REFRESH - age
        news = download(etag if table else None)
        if news is None:
            os.utime(path)
        else:
            etag, data = news
            table = condense(data)
            if len(table) < MIN_MODELS:
                raise ValueError("price table has an unexpected format")
            save(path, etag, table)
        return REFRESH
    except Exception:
        return RETRY  # Offline or blocked: the stored or the built-in prices stay in use.


def keep_fresh(path, stop, delay=15):
    """Body of the host thread. The first check waits until startup is over."""
    while not stop.wait(delay):
        delay = refresh(path)
