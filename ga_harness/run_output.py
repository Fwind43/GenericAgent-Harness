"""Frontend-neutral accumulation of structured agent events."""
from __future__ import annotations

import copy

USAGE_KEYS = ("calls", "input", "output", "cache_read", "cache_write")


def apply_event(messages, name, data):
    if not messages or messages[-1].get("status") != "running":
        return
    message = messages[-1]
    if name == "agent.chunk":
        message["text"] = message.get("text", "") + str(data)
        return
    data = data if isinstance(data, dict) else {}
    if name == "assistant.metadata":
        # Only display fields belong on the response; never copy worker config.
        # A later event (a plugin taking over the reply) updates only the keys it
        # sends; send ``None`` explicitly to clear one.
        for key in ("model", "reasoning_effort"):
            if key not in data:
                continue
            value = data.get(key)
            message[key] = value.strip() if isinstance(value, str) else None
        return
    if name == "usage.total":
        message["usage"] = {k: data.get(k) for k in USAGE_KEYS}
        return
    turns = message.setdefault("turns", [])
    number = data.get("turn", 0)
    turn = next((t for t in reversed(turns) if t["turn"] == number), None)
    if turn is None:
        turn = {"turn": number, "summary": "", "reply": "", "thinking": "",
                "status": "running", "tools": []}
        turns.append(turn)
    if name == "assistant.delta":
        part, text = data.get("part"), data.get("text")
        if part in ("summary", "reply", "thinking") and isinstance(text, str) and text:
            turn[part] = (turn.get(part) or "") + text
    elif name == "assistant.text":
        turn.update({k: data.get(k) or "" for k in ("summary", "reply", "thinking")})
        # The completion text is authoritative; chunks are retained as fallback.
    elif name == "assistant.audience":
        turn["audience"] = data.get("audience")
    elif name == "tool.call":
        turn["tools"].append({"id": data.get("id"), "name": data.get("name"),
                              "args": copy.deepcopy(data.get("args")), "status": "running"})
    elif name == "tool.result":
        tool = next((t for t in turn["tools"] if t["id"] == data.get("id")), None)
        if tool is None:
            tool = {"id": data.get("id"), "name": data.get("name"), "args": None}
            turn["tools"].append(tool)
        result = copy.deepcopy(data.get("data"))
        if result is not None and len(str(result)) > 16000:
            result = str(result)[:16000] + "\n[truncated]"
        tool.update(status="done", ok=bool(data.get("ok", True)), data=result,
                    seconds=data.get("seconds"))
    elif name == "turn.end":
        turn["status"] = "done"
    elif name == "usage":
        turn["usage"] = {k: data.get(k) for k in USAGE_KEYS}
    elif name == "llm.start":
        turn["llm"] = {"started": data.get("started")}
    elif name == "llm.timed":
        turn["llm"] = {k: data.get(k) for k in ("seconds", "ttft")}
    elif name == "llm.prompt":
        turn["prompt"] = {k: copy.deepcopy(data.get(k)) for k in ("kind", "chars", "injected", "text")}
