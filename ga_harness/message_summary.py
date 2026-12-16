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
    if message.get("role") != "assistant":
        return out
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
    out["stats"] = stats
    return out
