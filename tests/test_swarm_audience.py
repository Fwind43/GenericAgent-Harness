"""One rule decides whether the swarm boss answered the user; every view just reads its mark."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.run_output import apply_event
from ga_harness.worker import EVENTS

ROOT = Path(__file__).resolve().parents[1]


def _load():
    path = ROOT / "ga_harness" / "plugins" / "swarm-worker" / "main.py"
    spec = importlib.util.spec_from_file_location("gah_test_swarm_audience", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Ctx:
    def __init__(self, services):
        self.services, self.handlers, self.marks = services, {}, []
        self.scope = SimpleNamespace(add=lambda fn: None)

    def get(self, name):
        return self.services[name]

    def has(self, name):
        return name in self.services

    def provide(self, name, value):
        self.services[name] = value

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def emit(self, event, data):
        if event == "assistant.audience":
            self.marks.append((data["turn"], data["audience"]))
        for fn in list(self.handlers.get(event) or ()):
            fn(data, lambda d: d)


@pytest.fixture
def boss(monkeypatch):
    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(
        StepOutcome=lambda data, next_prompt=None: SimpleNamespace(data=data, next_prompt=next_prompt)))
    tools = {}

    class Tools:
        def names(self):
            return list(tools)

        def register(self, schema, fn):
            tools[schema["function"]["name"]] = fn
            return lambda: None

    class Host:
        session_id = "s"

        def call(self, _service, body, timeout=30.0):
            if body["op"] == "role":
                return {"role": "boss", "name": "boss", "members": [], "team_dir": "/t", "rules_path": "/t/R", "rules": ""}
            return {"ok": True}

    ctx = Ctx({"run.host": Host(), "ga.tools": Tools()})
    _load().apply(ctx, {})

    def start(text):
        ctx.emit("ga.agent_before", {"user_input": text})

    def say(turn, text, *names):
        calls = [SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=n)) for i, n in enumerate(names)]
        response = SimpleNamespace(content=text, tool_calls=calls)
        ctx.emit("ga.llm_after", {"turn": turn, "response": response})
        return response

    def end(response):
        return tools["swarm_end_turn"](None, {}, response)

    return SimpleNamespace(ctx=ctx, tools=tools, start=start, say=say, end=end)


def test_words_beside_handing_out_work_are_the_answer(boss):
    boss.start("build a team")
    boss.say(1, "On it, the editor starts now.", "swarm_send")
    assert boss.end(boss.say(2, "", "swarm_end_turn")).next_prompt is None
    assert boss.ctx.marks == [(1, "user")]


@pytest.mark.parametrize("text", ["", "<summary>ending</summary>", "<thinking>never closed, ending"])
def test_nothing_visible_is_not_an_answer(boss, text):
    boss.start("hello")
    out = boss.end(boss.say(1, text, "swarm_end_turn"))
    assert out.next_prompt is not None and "reply_required" in out.data
    assert boss.ctx.marks == []


def test_recap_after_report_stays_in_process_until_new_work(boss):
    boss.start("status?")
    boss.say(1, "", "swarm_report")
    boss.tools["swarm_report"](None, {"text": "The cut is finished and has been reviewed twice."}, None)
    boss.say(2, "Reported to the user.", "swarm_end_turn")
    boss.say(3, "Want subtitles too?")
    boss.say(4, "", "file_read")
    boss.say(5, "Checked the file.")
    assert boss.ctx.marks == [(2, "process"), (3, "user"), (5, "user")]


def test_words_beside_the_report_yield_to_the_report(boss):
    boss.start("status?")
    boss.say(1, "Let me tell the user.", "swarm_report")
    boss.tools["swarm_report"](None, {"text": "All done."}, None)
    assert boss.ctx.marks == [(1, "user"), (1, "process")]


def test_background_wake_up_is_process(boss):
    boss.start(_load().WAKE_TAG + " editor finished")
    assert boss.end(boss.say(1, "Noted, waiting for review.", "swarm_end_turn")).next_prompt is None
    assert boss.ctx.marks == [(1, "process")]


def test_mark_is_forwarded_and_saved_with_the_turn():
    assert "assistant.audience" in EVENTS
    messages = [{"role": "assistant", "status": "running", "text": "", "turns": []}]
    apply_event(messages, "turn.start", {"turn": 1})
    apply_event(messages, "assistant.audience", {"turn": 1, "audience": "process"})
    apply_event(messages, "assistant.text", {"turn": 1, "reply": "noted"})
    turn = json.loads(json.dumps(messages))[0]["turns"][0]
    assert (turn["audience"], turn["reply"]) == ("process", "noted")
