"""claude-optimize: fewer max_tokens truncations on native Claude sessions.

GA defaults Claude to max_tokens=8192, and thinking counts against it. This plugin wraps
(GA source is not modified; originals are restored on unload):

* ``NativeClaudeSession.raw_ask``: raise max_tokens for the call, use the model maximum
  after a truncation, and retry with a lower value if the endpoint rejects the limit.
* ``GenericAgentHandler.dispatch``: a tool call cut off by max_tokens is not executed;
  the model is told why. Also makes GA's retry counter consecutive for Claude.

NativeOAISession has its own raw_ask, so non-Claude models are unaffected.
"""
from __future__ import annotations
import importlib
import re
import sys

MARK = "Response truncated: max_tokens"
GA_DEFAULT = 8192
MAX_CUT_TOOLS = 3
_MISSING = object()


def log(msg):
    sys.stderr.write(f"[claude-optimize] {msg}\n")


def model_cap(model: str) -> int:
    m = (model or "").lower().replace(".", "-").replace("_", "-")
    if re.search(r"claude-3-[57]", m):
        return 64000 if "3-7" in m else 8192
    if re.search(r"claude-3(?!\d)", m):
        return 4096
    if re.search(r"opus-4(-[01])?(?!-?\d(?!\d))", m):
        return 32000
    return 64000


def rejected_limit(err: str, sent: int):
    """None: not a max_tokens rejection. 0: rejected, limit unknown. N: stated limit."""
    if not err.lstrip().startswith("!!!Error") or not re.search(r"max_?(output_)?tokens", err, re.I):
        return None
    if re.search(r"context", err, re.I):
        return 0
    nums = [int(x) for x in re.findall(r"(?<![\w-])\d{4,6}(?![\w-])", err)]
    return max((n for n in nums if 1024 <= n < sent), default=0)


def make_raw_ask(orig, floor: int, escalate: bool):
    learned = {}

    def raw_ask(self, messages, *args, **kwargs):  # newer GA also passes a stats dict
        saved = self.max_tokens
        base = saved or GA_DEFAULT
        key = (self.api_base, self.model)
        cap = min(model_cap(self.model), learned.get(key, 1 << 30))
        want = cap if escalate and getattr(self, "_co_cut", False) else min(floor, cap)
        tries = [max(base, want)]
        try:
            while True:
                sent = self.max_tokens = tries.pop(0)
                gen, first, again = orig(self, messages, *args, **kwargs), True, False
                try:
                    while True:
                        chunk = next(gen)
                        if first and chunk:
                            first = False
                            lim = rejected_limit(chunk, sent) if isinstance(chunk, str) and sent > base else None
                            if lim is not None:
                                if lim > base:
                                    learned[key] = lim
                                    tries = [lim]
                                else:
                                    if lim:
                                        learned[key] = base
                                    tries = [base]
                                log(f"max_tokens={sent} rejected, retrying with {tries[0]}")
                                again = True
                                break
                        yield chunk
                except StopIteration as e:
                    blocks = e.value or []
                finally:
                    gen.close()
                if again:
                    continue
                self._co_cut = any(isinstance(b, dict) and b.get("type") == "text"
                                   and MARK in b.get("text", "")[-100:] for b in blocks)
                if self._co_cut:
                    log(f"reply truncated at max_tokens={sent} ({self.model})")
                return blocks
        finally:
            self.max_tokens = saved
    return raw_ask


def is_claude(handler, cls) -> bool:
    b = getattr(getattr(getattr(handler, "parent", None), "llmclient", None), "backend", None)
    if type(b).__name__ == "MixinSession":
        b = b.current
    return type(b) is cls


def make_dispatch(orig, claude_cls):
    def dispatch(self, tool_name, args, response, index=0, tool_num=1):
        if tool_name != "no_tool" and is_claude(self, claude_cls):
            real = {k: v for k, v in args.items() if k not in ("_index", "_tool_num")}
            cut = (index == tool_num - 1 and MARK in (getattr(response, "content", "") or "")
                   and (not real or set(real) == {"_raw"}))
            if cut:
                self._co_cuts = n = getattr(self, "_co_cuts", 0) + 1
                yield f"[Warn] {tool_name} was cut off by max_tokens; not executed ({n}/{MAX_CUT_TOOLS}).\n"
                Outcome = importlib.import_module("agent_loop").StepOutcome
                return Outcome("[ERROR] This tool call was cut off by the output token limit and was NOT executed. "
                               "Send it again in smaller pieces, e.g. write long files in several appends.",
                               next_prompt="\n", should_exit=n >= MAX_CUT_TOOLS)
            self._co_cuts = 0
            if getattr(self, "_empty_ct", 0):
                self._empty_ct = 0
        return (yield from orig(self, tool_name, args, response, index=index, tool_num=tool_num))
    return dispatch


def patch(ctx, cls, name, wrapper):
    saved = cls.__dict__.get(name, _MISSING)
    setattr(cls, name, wrapper)

    def dispose():
        if cls.__dict__.get(name) is not wrapper:
            return  # replaced by someone else afterwards; leave theirs alone
        if saved is _MISSING:
            delattr(cls, name)
        else:
            setattr(cls, name, saved)
    ctx.scope.add(dispose)


def apply(ctx, config):
    agent = ctx.get("ga.agent")
    if agent is None:
        return
    claude = getattr(importlib.import_module("llmcore"), "NativeClaudeSession", None)
    handler = getattr(sys.modules.get(type(agent).__module__), "GenericAgentHandler", None)
    if claude is None or handler is None:
        log("GA classes not found; inactive")
        return
    config = config or {}
    try:
        floor = int(config.get("max_tokens", 32000))
    except (TypeError, ValueError):
        floor = 32000
    patch(ctx, claude, "raw_ask", make_raw_ask(claude.raw_ask, floor, bool(config.get("auto_escalate", True))))
    patch(ctx, handler, "dispatch", make_dispatch(handler.dispatch, claude))
