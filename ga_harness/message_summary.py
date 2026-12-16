"""Lightweight history entries shared by persisted and live web snapshots."""
import hashlib
from dataclasses import dataclass

OUTLINE_TEXT = 200


@dataclass(frozen=True)
class SnapshotTail:
    """Opt in to stored summaries. Integer tails still retain complete message text."""
    size: int


@dataclass(frozen=True)
class MessageTail:
    """Only the newest messages, with absolute page coordinates on the session row."""
    size: int


def text_digest(message):
    text = message.get("text")
    if isinstance(text, str):
        return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def clip_outline(text):
    return text[:OUTLINE_TEXT] if isinstance(text, str) and len(text) > OUTLINE_TEXT else text


_STATS_INT_KEYS = ("runs", "steps", "ttft_n", "gen_out", "input", "output", "cached", "usage_n")
_STATS_FLOAT_KEYS = ("llm", "tools", "ttft", "gen_sec")
_STATS_SUM_KEYS = ("steps", "llm", "tools", "ttft", "ttft_n", "gen_out", "gen_sec", "input", "output", "cached")


def empty_stats():
    """Zeroed accumulator for session-level stats (includes internal ``usage_n`` for subtraction)."""
    return dict(runs=0, steps=0, llm=0, tools=0, ttft=0, ttft_n=0,
                gen_out=0, gen_sec=0, input=0, output=0, cached=0, usage_n=0, usage_seen=False)


def message_stats(message):
    """Per-assistant-message stats dict (same shape as ``page_stub()['stats']``), or None."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    if message.get("page_stub") and isinstance(message.get("stats"), dict):
        s = message["stats"]
        return {**{k: s.get(k) or 0 for k in _STATS_SUM_KEYS}, "usage_seen": bool(s.get("usage_seen"))}
    stats = dict(steps=0, llm=0, tools=0, ttft=0, ttft_n=0,
                 gen_out=0, gen_sec=0, input=0, output=0, cached=0, usage_seen=False)
    turns = message.get("turns") or []
    stats["steps"] = len(turns)
    turn_usage = False
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        stats["tools"] += sum(tool.get("seconds") or 0 for tool in turn.get("tools", []) if isinstance(tool, dict))
        timing = turn.get("llm") or {}
        seconds, first = timing.get("seconds") or 0, timing.get("ttft")
        stats["llm"] += seconds
        if isinstance(first, (int, float)):
            stats["ttft"] += first
            stats["ttft_n"] += 1
        usage = turn.get("usage")
        if isinstance(usage, dict):
            turn_usage = stats["usage_seen"] = True
            for target, source in (("input", "input"), ("output", "output"), ("cached", "cache_read")):
                stats[target] += usage.get(source) or 0
            generated = seconds - (first if isinstance(first, (int, float)) else 0)
            if seconds > 0 and generated > 0:
                stats["gen_out"] += usage.get("output") or 0
                stats["gen_sec"] += generated
    if not turn_usage and isinstance(message.get("usage"), dict):
        stats["usage_seen"] = True
        for target, source in (("input", "input"), ("output", "output"), ("cached", "cache_read")):
            stats[target] += message["usage"].get(source) or 0
    return stats


def add_stats(total, message, sign=1):
    """Add (``sign=1``) or subtract (``sign=-1``) one message into ``total`` in place."""
    s = message_stats(message)
    if s is None:
        return total
    total["runs"] += sign
    for k in _STATS_SUM_KEYS:
        total[k] += sign * s[k]
    if s["usage_seen"]:
        total["usage_n"] += sign
    total["usage_seen"] = total["usage_n"] > 0
    return total


def finalize_stats(total, *, end=None, keep_internal=False):
    """Clamp subtraction noise and produce a clean dict (wire-ready when ``keep_internal=False``)."""
    out = {}
    for k in _STATS_INT_KEYS:
        if k == "usage_n" and not keep_internal:
            continue
        out[k] = max(0, int(total.get(k) or 0))
    for k in _STATS_FLOAT_KEYS:
        v = float(total.get(k) or 0)
        out[k] = 0.0 if v < 1e-9 else v
    out["usage_seen"] = (total.get("usage_n") or 0) > 0 if "usage_n" in total else bool(total.get("usage_seen"))
    if end is not None:
        out["end"] = int(end)
    return out


def accumulate_stats(messages, *, end=None, keep_internal=False):
    """Aggregate stats across a sequence of full or page-stub messages."""
    total = empty_stats()
    for m in messages:
        add_stats(total, m)
    return finalize_stats(total, end=end, keep_internal=keep_internal)


def subtract_stats(total, tail_messages, *, end):
    """Return ``total - sum(tail_messages)`` as a wire-ready ``history_stats`` dict."""
    out = dict(total)
    for m in tail_messages:
        add_stats(out, m, sign=-1)
    return finalize_stats(out, end=end)


def page_stub(message):
    """Keep absolute message positions and totals without transferring historical turns."""
    if not isinstance(message, dict) or message.get("page_stub") or message.get("status") == "running":
        return message
    out = {k: message[k] for k in ("role", "run_id", "created_at", "status", "source", "model")
           if k in message}
    out.update(partial=True, page_stub=True)
    for key in ("text", "error"):
        if key in message:
            out[key] = clip_outline(message[key])
    # A head still has the complete text. Use it to identify user messages whose
    # previews may be identical, including old transcripts without created_at.
    if (digest := text_digest(message)) is not None:
        out["text_digest"] = digest
    if (stats := message_stats(message)) is not None:
        out["stats"] = stats
    return out
