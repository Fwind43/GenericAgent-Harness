import importlib, sys, threading, time, types
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "ga-live" / "main.py"


def load():
    return importlib.import_module("ga_harness.plugins.ga-live.main")


class Proc:
    stdin = None
    def __init__(self):
        self.code = None
    def poll(self):
        return self.code
    def communicate(self, data=None, timeout=None):
        self.code = 0
    def kill(self):
        self.code = -9
    def wait(self):
        return self.code


@pytest.fixture
def fake_live(monkeypatch, tmp_path):
    procs = []
    class Reader:
        def __init__(self, exe, path, video):
            self.path = path
        def read(self, audio):
            return [{"type": "text", "text": "frame"}, {"type": "image", "source": {"data": "jpeg"}}]
        def wait_for_change(self, proc, audio, interrupted):
            return None
    def launch(exe, path, audio, demo, video):
        p = Proc()
        procs.append(p)
        return p
    monkeypatch.setitem(sys.modules, "plugins.ga_live", None)
    monkeypatch.setitem(sys.modules, "ga_media", None)
    mod = load()
    monkeypatch.setattr(mod.media, "Reader", Reader)
    monkeypatch.setattr(mod.capture, "launch", launch)
    monkeypatch.setattr(mod.capture, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(mod.capture, "devices", lambda exe: '"Microphone" (audio)')
    return procs


def handler(tmp_path):
    parent = types.SimpleNamespace()
    return types.SimpleNamespace(parent=parent, cwd=str(tmp_path), code_stop_signal=False,
                                 _done_hooks=[], _media=[], max_turns=50)


def wait(pred, t=3):
    end = time.time() + t
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_start_live_feeds_media_and_stops_cleanly(fake_live, tmp_path):
    mod = load()
    h = handler(tmp_path)
    ended = threading.Event()
    live = mod.start_live(h, on_end=ended.set)
    hook = h.parent._turn_end_hooks[("ga_live", id(h))]
    messages = [{"role": "user", "content": "look"}]
    live.attach(messages)
    prompt, rules, frame, image = messages[0]["content"]
    assert prompt == {"type": "text", "text": "look"}
    assert "屏幕" in rules["text"] and "麦克风声音" in rules["text"]
    assert frame == {"type": "text", "text": "frame"} and image["type"] == "image"
    hook({"self": h, "exit_reason": None, "next_prompt": "x", "turn": 1, "tool_calls": []})
    assert not h._media
    assert mod.IDLE in h._done_hooks
    live.stop()
    assert wait(ended.is_set)
    assert ("ga_live", id(h)) not in h.parent._turn_end_hooks
    assert mod.IDLE not in h._done_hooks
    assert fake_live[0].code is not None


def test_start_live_refuses_double_attach(fake_live, tmp_path):
    mod = load()
    h = handler(tmp_path)
    live = mod.start_live(h)
    with pytest.raises(RuntimeError):
        mod.start_live(h)
    live.stop()


class Runs:
    def __init__(self):
        self.pushed, self.rpc, self.active = [], {}, None
    def active_for(self, sid):
        return {"id": self.active} if self.active else None
    def push(self, run_id, topic, data=None):
        self.pushed.append((run_id, topic)); return True
    def register_rpc(self, name, fn):
        self.rpc[name] = fn; return lambda: None
    def register_worker_plugin(self, name):
        return lambda: None


class Host:
    def register(self, name, **kw):
        self.routes = kw["routes"]; return lambda: None


class Scope:
    def add(self, x):
        return x


class Ctx:
    def __init__(self, **svc):
        self.svc, self.scope, self.handlers = svc, Scope(), {}
    def provide(self, k, value):
        self.svc[k] = value
    def get(self, k):
        return self.svc[k]
    def has(self, k):
        return k in self.svc
    def on(self, name, fn):
        self.handlers[name] = fn


def test_host_toggle_rpc_and_push():
    mod = load()
    runs, host = Runs(), Host()
    ctx = Ctx(**{"web.host": host, "runs": runs})
    mod.mount_web(ctx, {"video": "camera", "audio": "none"})
    mode = ctx.get("ga-live.mode")
    assert not mode.enabled("s")
    rpc, routes = runs.rpc["ga-live"], host.routes
    assert rpc({"op": "config", "session_id": "s"}) == {"enabled": False, "video": "camera", "audio": "none", "demo": False}
    runs.active = "r1"
    code, body = routes[("POST", "toggle")]({"body": {"session_id": "s", "enabled": True}})
    assert code == 200 and body["enabled"] is True and runs.pushed == [("r1", "live_start")]
    assert rpc({"op": "config", "session_id": "s"})["enabled"] is True
    assert mode.enabled("s") and not mode.enabled("other")  # even during recorder startup
    rpc({"op": "status", "session_id": "s", "live": True, "path": "/x/live.ts"})
    code, body = routes[("GET", "state")]({"query": {"session_id": "s"}})
    assert body["live"] is True and body["path"] == "/x/live.ts"
    routes[("POST", "toggle")]({"body": {"session_id": "s", "enabled": False}})
    assert not mode.enabled("s")
    assert runs.pushed[-1] == ("r1", "live_stop")
    assert routes[("GET", "state")]({"query": {}})[0] == 400


def test_live_input_listing_windows(monkeypatch):
    capture = load().capture
    monkeypatch.setattr(capture.sys, 'platform', 'win32')
    monkeypatch.setattr(capture, 'ffmpeg', lambda: 'ffmpeg')
    monkeypatch.setattr(capture, 'devices', lambda exe: '''
        [dshow] "麦克风 (USB)" (audio)
        [dshow] Alternative name "@device_pnp_123"
        [dshow] "Webcam" (video)
        [dshow] "Duplicate" (audio)
        [dshow] "Duplicate" (audio)
        [dshow] "Bad:audio=Mic" (video)
    ''')
    assert capture.available_inputs() == {'audio': ['麦克风 (USB)'], 'video': ['Webcam']}
    args = capture.inputs('ffmpeg', '5', '麦克风 (USB)', False, 'Webcam')
    assert [args[i+1] for i, arg in enumerate(args) if arg == '-i'] == ['video=Webcam', 'audio=麦克风 (USB)']


def test_live_session_choices(monkeypatch):
    mod, runs, host = load(), Runs(), Host()
    devices = {'audio': ['USB Mic'], 'video': ['USB Camera']}
    monkeypatch.setattr(mod.capture, 'available_inputs', lambda: devices)
    mod.mount_web(Ctx(**{'web.host': host, 'runs': runs}), {})
    toggle, state = host.routes['POST', 'toggle'], host.routes['GET', 'state']
    assert host.routes['GET', 'inputs']({}) == (200, devices)
    assert not runs.pushed
    runs.active = 'r1'
    choice = {'audio': 'USB Mic', 'video': 'USB Camera'}
    enable = {'session_id': 'a', 'enabled': True, **choice}
    assert toggle({'body': enable})[0] == 200
    config = runs.rpc['ga-live']
    assert config({'op': 'config', 'session_id': 'a'}) == {**choice, 'enabled': True, 'demo': False}
    assert config({'op': 'config', 'session_id': 'b'}) == {
        'video': 'screen', 'audio': 'default', 'enabled': False, 'demo': False}
    assert toggle({'body': {**enable, 'video': 'screen'}})[0] == 409
    devices['audio'].clear()
    assert toggle({'body': {'session_id': 'a', 'enabled': False}})[0] == 200
    assert state({'query': {'session_id': 'a'}})[1]['audio'] == 'USB Mic'
    for invalid in (enable, {**enable, 'video': []}, {**enable, 'audio': 'Bad:audio=Mic'}):
        assert toggle({'body': invalid})[0] == 400
    assert not config({'op': 'config', 'session_id': 'a'})['enabled']
    assert runs.pushed == [('r1', 'live_start'), ('r1', 'live_stop')]
    assert toggle({'body': {**enable, 'audio': 'none', 'video': 'screen'}})[0] == 200
    assert config({'op': 'config', 'session_id': 'a'})['audio'] == 'none'


def test_live_device_errors_and_demo(monkeypatch):
    mod = load()
    def fail():
        raise mod.subprocess.TimeoutExpired('ffmpeg', 8)
    monkeypatch.setattr(mod.capture, 'available_inputs', fail)
    for demo in (True, False):
        runs, host = Runs(), Host()
        mod.mount_web(Ctx(**{'web.host': host, 'runs': runs}), {'demo': demo})
        assert host.routes['GET', 'inputs']({})[0] == (200 if demo else 503)
        body = {'session_id': 's', 'enabled': True, 'audio': 'Mic', 'video': 'camera'}
        assert host.routes['POST', 'toggle']({'body': body})[0] == (400 if demo else 503)
        assert not runs.pushed


def test_demo_forces_screen():
    mod = load()
    assert mod._opts({"video": "camera", "demo": True})["video"] == "screen"


class ControlRuns(Runs):
    def __init__(self):
        super().__init__()
        self.starts, self.cancelled = [], []

    def start(self, task, *, session_id, source):
        self.starts.append((task, session_id, source))
        self.active = f'control-{len(self.starts)}'
        run = {'id': self.active, 'source': source, 'status': 'running'}
        self.ctx.handlers['run.started']({'session_id': session_id, 'run_id': self.active, 'run': run})
        return run

    def cancel(self, run_id):
        self.cancelled.append(run_id)
        return True


def test_control_is_explicit_and_bound_to_one_run():
    mod, host, runs = load(), Host(), ControlRuns()
    runs.ctx = Ctx(**{'web.host': host, 'runs': runs})
    mod.mount_web(runs.ctx, {})
    start, toggle = host.routes['POST', 'control'], host.routes['POST', 'toggle']
    rpc, mode = runs.rpc['ga-live'], runs.ctx.get('ga-live.mode')
    request = {'body': {'session_id': 's', 'enabled': True, 'audio': 'none', 'video': 'screen'}}
    config = {'op': 'config', 'session_id': 's'}
    runs.active = 'ordinary'
    assert start(request)[0] == 409 and not runs.starts and not mode.enabled('s')
    runs.active = None
    code, state = start(request)
    assert code == 200 and state['control_run'] == 'control-1' and mode.enabled('s')
    assert runs.starts == [(mod.CONTROL_TASK, 's', 'ga-live')]
    assert start(request)[0] == toggle(request)[0] == 409
    owner = types.SimpleNamespace(session_id='s', run_id=runs.active)
    other = types.SimpleNamespace(session_id='s', run_id='other')
    assert not rpc(config, other)['enabled'] and not rpc(config)['enabled']
    assert not rpc({**config, 'session_id': 'other'}, owner)['enabled']
    assert rpc(config, owner)['control'] and rpc(config, owner)['audio'] == 'none'
    status = {'op': 'status', 'session_id': 's', 'live': True}
    assert not rpc(status, other)['ok'] and rpc(status, owner)['ok']
    finish = runs.ctx.handlers['run.finished']
    finish({'session_id': 's', 'run_id': other.run_id})
    assert mode.enabled('s')
    assert toggle({'body': {'session_id': 's', 'enabled': False}})[0] == 200
    assert runs.cancelled == [owner.run_id] and not mode.enabled('s')
    assert not rpc(status, owner)['ok']
    finish({'session_id': 's', 'run_id': owner.run_id})
    runs.active = None
    updates = []
    host.frontend = types.SimpleNamespace(
        snapshot=lambda: {'queue_live_enabled': mode.enabled('s')},
        broadcast=lambda kind, data: updates.append((kind, data['queue_live_enabled'])),
    )
    assert start(request)[0] == 200
    finish({'session_id': 's', 'run_id': other.run_id})
    assert updates == [('snapshot', True)]
    finish({'session_id': 's', 'run_id': runs.active})
    assert updates == [('snapshot', True), ('snapshot', False)]
    assert not mode.enabled('s') and not rpc(config)['enabled']
    assert toggle(request)[0] == 200 and 'control' not in rpc(config)


def test_control_rejects_demo_and_rolls_back_failed_start(monkeypatch):
    mod, runs = load(), ControlRuns()
    request = {'body': {'session_id': 's', 'enabled': True, 'video': 'screen', 'audio': 'none'}}
    for demo in (True, False):
        host = Host()
        runs.ctx = Ctx(**{'web.host': host, 'runs': runs})
        mod.mount_web(runs.ctx, {'demo': demo})
        def fail(*args, **kwargs):
            raise RuntimeError('busy')
        monkeypatch.setattr(runs, 'start', fail)
        code, _ = host.routes['POST', 'control'](request)
        assert code == (400 if demo else 409)
        assert not runs.ctx.get('ga-live.mode').enabled('s')
        assert not runs.starts and not runs.cancelled


class WorkerHost:
    def __init__(self, enabled):
        self.enabled, self.emitted, self.calls, self.push = enabled, [], [], {}
    def call(self, svc, body, timeout=None):
        self.calls.append(body)
        if body["op"] == "config":
            return {"enabled": self.enabled, "video": "screen", "audio": "default", "demo": True}
        return {"ok": True}
    def emit(self, name, data=None):
        self.emitted.append((name, data))
    def on_push(self, topic, fn):
        self.push[topic] = fn; return lambda: None


def _dispatch_result(gen):
    with pytest.raises(StopIteration) as done:
        next(gen)
    return done.value.value


@pytest.mark.parametrize("failure", ["rpc", "denied", "recorder"])
def test_control_fails_closed_before_first_model_request(fake_live, tmp_path, monkeypatch, failure):
    mod = load()
    ctx, wh, h = Ctx(), WorkerHost(True), handler(tmp_path)
    original = h.dispatch = lambda *a: pytest.fail("unguarded tool")
    client = types.SimpleNamespace(chat=lambda **k: pytest.fail("unexpected model call"))
    chat = client.chat
    rpc = wh.call

    def call(service, body, timeout=None):
        if body["op"] == "config":
            if failure == "rpc":
                raise TimeoutError("unavailable")
            return {**rpc(service, body), "control": failure != "denied"}
        return rpc(service, body)

    def fail(*a, **kw):
        raise OSError("recorder failed")

    wh.call = call
    monkeypatch.setattr(mod.capture, "launch", fail)
    mod._worker(ctx, wh, {"session_id": "s"})
    ctx.handlers["agent.native_before"]({"source": mod.SERVICE})
    g = {"handler": h, "client": client}
    ctx.handlers["ga.agent_before"](g, lambda g: None)
    assert h.max_turns == 50 and wh.emitted[-1][1]["error"]
    assert ("recorder failed" in wh.emitted[-1][1]["error"]) is (failure == "recorder")
    ctx.handlers["ga.llm_before"](g, lambda g: None)
    response = client.chat(messages=[], tools=[])
    assert "GA Live" in next(response)
    assert not _dispatch_result(response).tool_calls and client.chat is chat
    assert _dispatch_result(h.dispatch("code_run")).should_exit
    ctx.handlers["ga.agent_after"](g, lambda g: None)
    assert h.dispatch is original and not fake_live


@pytest.mark.parametrize("end", ["eof", "stop", "abort"])
def test_control_blocks_pending_tools_after_stop(fake_live, tmp_path, end):
    mod = load()
    ctx, wh, h = Ctx(), WorkerHost(True), handler(tmp_path)
    rpc = wh.call
    wh.call = lambda svc, body, timeout=None: {**rpc(svc, body), "control": True}
    calls = []

    def dispatch(name):
        calls.append(name)
        yield from ()
        return "ran"

    h.dispatch = dispatch
    mod._worker(ctx, wh, {"session_id": "s"})
    ctx.handlers["agent.native_before"]({"source": mod.SERVICE})
    g = {"handler": h}
    ctx.handlers["ga.agent_before"](g, lambda g: None)
    try:
        assert _dispatch_result(h.dispatch("first")) == "ran"
        ctx.handlers["ga.agent_after"]({"handler": handler(tmp_path)}, lambda g: None)
        if end == "eof":
            fake_live[0].code = 1
        elif end == "abort":
            h.code_stop_signal = True
        else:
            wh.push["live_stop"]()
        assert _dispatch_result(h.dispatch("second")).should_exit
        assert calls == ["first"]
    finally:
        ctx.handlers["ga.agent_after"](g, lambda g: None)
    assert h.dispatch is dispatch and not h._done_hooks
    assert wait(lambda: not wh.emitted[-1][1]["live"])


def test_worker_starts_only_when_enabled_and_stops_after(fake_live, tmp_path):
    mod = load()
    for enabled in (False, True):
        ctx, wh = Ctx(), WorkerHost(enabled)
        mod._worker(ctx, wh, {"session_id": "s"})
        h = handler(tmp_path)
        ctx.handlers["ga.agent_before"]({"handler": h}, lambda g: "ran")
        hooks = getattr(h.parent, "_turn_end_hooks", {})
        assert bool(hooks) is enabled
        if enabled:
            assert wh.emitted[-1][1]["live"] is True
            ctx.handlers["ga.agent_after"]({"handler": h}, lambda g: None)
            assert wait(lambda: wh.emitted[-1][1]["live"] is False)
            assert not h.parent._turn_end_hooks


def test_live_first_request_preserves_user_and_isolates_tasks(fake_live, tmp_path):
    ctx, wh = Ctx(), WorkerHost(True)
    load()._worker(ctx, wh, {"session_id": "s"})
    h = handler(tmp_path)
    ctx.handlers["ga.agent_before"]({"handler": h}, lambda g: None)
    def request(owner, content):
        user = {"role": "user", "content": content, "tool_results": [{"tool_use_id": "id"}]}
        messages = [{"role": "system", "content": "rules"}, user]
        g = {"handler": owner, "messages": messages}
        assert ctx.handlers["ga.llm_before"](g, lambda c: c["messages"]) is messages
        assert messages[0]["content"] == "rules" and messages[1]["tool_results"] == user["tool_results"]
        assert user["content"] is content
        return messages[1]["content"]
    try:
        assert request(handler(tmp_path), "other") == "other"
        first = request(h, "what's on screen?")
        assert first[0] == {"type": "text", "text": "what's on screen?"}
        assert first[-1]["type"] == "image"
        original = [{"type": "text", "text": "compare"}, {"type": "image_ref", "id": "upload"}]
        second = request(h, original)
        assert len(original) == 2 and second[:2] == original and second[-1]["type"] == "image"
        assert not h._media
        wh.push["live_stop"]()
        assert request(h, "stopped") == "stopped"
    finally:
        ctx.handlers["ga.agent_after"]({"handler": h}, lambda g: None)


@pytest.mark.parametrize("authorized", [False, True])
@pytest.mark.parametrize("continuous", [False, True])
def test_live_rules_follow_host_grant_even_without_media(fake_live, monkeypatch, tmp_path, authorized, continuous):
    mod, h, ctx, wh = load(), handler(tmp_path), Ctx(), WorkerHost(True)
    h.dispatch = lambda *a: pytest.fail("unexpected tool")
    config = dict(enabled=True, video="screen", audio="none", demo=False,
                  continuous=continuous, control=authorized)
    wh.call = lambda svc, body, timeout=None: config if body["op"] == "config" else {"ok": True}
    monkeypatch.setattr(mod.media.Reader, "read", lambda self, audio: [])
    if continuous:
        controller = importlib.import_module("ga_harness.plugins.ga-live.continuous").Controller
        monkeypatch.setattr(controller, "take", lambda self, *, listen: [])
    mod._worker(ctx, wh, {"session_id": "s"})
    g = {"handler": h}
    ctx.handlers["ga.agent_before"](g, lambda c: None)
    try:
        for prompt in ("查看当前画面", mod.IDLE):
            user = {"role": "user", "content": prompt, "tool_results": [{"tool_use_id": "id"}]}
            g["messages"] = [user]
            ctx.handlers["ga.llm_before"](g, lambda c: None)
            delivered = g["messages"][-1]
            assert user["content"] == prompt and delivered["tool_results"] == user["tool_results"]
            original, rules, *media = delivered["content"]
            assert media == ([] if continuous else [mod.media._text("first frame unavailable")])
            assert original == {"type": "text", "text": prompt}
            text = rules["text"]
            assert "无待办" in text and "不调用任何工具" in text and "<summary>" in text
            assert "麦克风已关闭" in text
            assert ("电脑控制" in text) is authorized
            assert ("UIA 控件树" in text) is authorized
            assert ("computer_use.md" in text) is authorized
            assert "无需另读" not in text and "物理坐标" not in text
            assert ("下一帧核对" in text) is authorized
            assert "toast.at(" not in text
            assert ("引导当前任务" in text) is not authorized
    finally:
        ctx.handlers["ga.agent_after"](g, lambda c: None)


@pytest.mark.parametrize("video, demo, source", [
    ("USB Camera", False, "摄像头画面"),
    ("screen", True, "演示画面"),
])
def test_live_control_does_not_treat_other_sources_as_desktop(video, demo, source):
    rules = load()._live_rules(computer_control=True, video=video, audio="USB Mic", demo=demo,
                               listen=False, transcribe=False, describe=True)
    text = rules["text"]
    assert source in text and "文字观察" in text and "当前模型不接收音频" in text
    assert "不据此定位点击" in text and "UIA 控件树" not in text and "toast.at(" not in text
    assert "USB Camera" not in text and "USB Mic" not in text


@pytest.mark.parametrize("first_request", [True, False])
def test_live_collects_late_text_once_before_request(fake_live, monkeypatch, tmp_path, first_request):
    mod, h, wh = load(), handler(tmp_path), WorkerHost(True)
    live_ctx, steer_ctx = Ctx(), Ctx(**{"run.host": wh})
    importlib.import_module("ga_harness.plugins.ga-steer.main").apply(steer_ctx, {})
    mod._worker(live_ctx, wh, {"session_id": "s"})
    h.history_info = []
    h.turn_end_callback = lambda response, calls, results, turn, prompt, reason: prompt
    audio = {"type": "input_audio", "input_audio": {"data": "speech"}}
    upload = {"type": "image_ref", "id": "upload"}

    def read(reader, listen):
        # Arrives while preparing media, after the turn callback (if any).
        wh.push["steer"]({"id": "b", "text": "改选蓝色"})
        return [{"type": "image"}, audio]

    monkeypatch.setattr(mod.media.Reader, "read", read)
    g = {"handler": h}
    steer_ctx.handlers["ga.agent_before"](g, lambda g: None)
    live_ctx.handlers["ga.agent_before"](g, lambda g: None)
    try:
        if not first_request:
            assert h.turn_end_callback(None, [{}], [], 1, "tool output", {}) == "tool output"
        wh.push["steer"]({"id": "a", "text": "选第二个"})
        user = {"role": "user", "content": [upload], "tool_results": [{"tool_use_id": "id"}]}
        g["messages"] = [user]
        live_ctx.handlers["ga.llm_before"](g, lambda g: None)
        delivered = g["messages"][-1]
        assert delivered["tool_results"] == user["tool_results"] and user["content"] == [upload]
        blocks = delivered["content"]
        assert upload in blocks and audio in blocks
        text = "".join(block.get("text", "") for block in blocks)
        assert text.count("选第二个") == text.count("改选蓝色") == 1
        assert text.index("选第二个") < text.index("改选蓝色")
        assert h.turn_end_callback(None, [{}], [], 2, "next", {}) == "next"
        assert h.history_info == ["[USER]: 选第二个", "[USER]: 改选蓝色"]
        assert [(e, d["ids"]) for e, d in wh.emitted if e.startswith("steer.")] == [("steer.applied", ["a", "b"])]
    finally:
        live_ctx.handlers["ga.agent_after"](g, lambda g: None)
        steer_ctx.handlers["ga.agent_after"](g, lambda g: None)


def test_live_first_frame_retry_and_no_audio_backend(fake_live, monkeypatch, tmp_path):
    mod = load()
    calls = []
    def read(self, audio):
        calls.append(audio)
        return [] if len(calls) == 1 else [{"type": "image"}]
    monkeypatch.setattr(mod.media.Reader, "read", read)
    ctx, wh = Ctx(), WorkerHost(True)
    mod._worker(ctx, wh, {"session_id": "s"})
    client = types.SimpleNamespace(backend=types.SimpleNamespace(accepts_audio=False))
    g = {"handler": handler(tmp_path), "client": client, "messages": [{"role": "user", "content": "hi"}]}
    ctx.handlers["ga.agent_before"](g, lambda g: None)
    try:
        ctx.handlers["ga.llm_before"](g, lambda g: None)
        assert calls == [False, False]
        assert wh.emitted[-1][1]['audio_mode'] == 'unsupported'
        client.backend.accepts_audio = True
        ctx.handlers['ga.llm_before'](g, lambda g: None)
        assert calls[-1] is True and wh.emitted[-1][1]['audio_mode'] == 'on'
        assert g["messages"][0]["content"][-1]["type"] == "image"
    finally:
        ctx.handlers["ga.agent_after"](g, lambda g: None)


def test_live_windows_audio(monkeypatch):
    cap = load().capture
    monkeypatch.setattr(cap, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cap, "devices", lambda exe: '"Webcam" (video)\n"Line" (audio)\n"麦克风 (USB)" (audio)')
    assert cap.resolve_audio("ffmpeg", "default", False) == "麦克风 (USB)"
    assert cap.inputs("ffmpeg", "5", "none", False, "camera")[-1] == "video=Webcam"
    monkeypatch.setattr(cap, "devices", lambda exe: "")
    with pytest.raises(RuntimeError, match="audio=none"):
        cap.resolve_audio("ffmpeg", "default", False)
    monkeypatch.setattr(cap, "devices", lambda exe: pytest.fail("unexpected device probe"))
    assert cap.resolve_audio("ffmpeg", "none", False) == "none"
    assert cap.resolve_audio("ffmpeg", "USB", False) == "USB"
    assert cap.resolve_audio("ffmpeg", "default", True) == "default"


def test_live_start_failure_reported(fake_live, monkeypatch, tmp_path):
    mod = load()
    ctx, wh = Ctx(), WorkerHost(True)
    def fail(*args):
        raise RuntimeError("invalid device")
    monkeypatch.setattr(mod.capture, "launch", fail)
    mod._worker(ctx, wh, {"session_id": "s"})
    h = handler(tmp_path)
    ctx.handlers["ga.agent_before"]({"handler": h}, lambda g: "ran")
    assert wh.emitted[-1][1]["live"] is False
    assert "invalid device" in wh.emitted[-1][1]["error"]
    assert not h.parent._turn_end_hooks


def test_live_isolated_plugin_demo(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    package = tmp_path / "standalone_live"
    package.mkdir()
    for name in ("main.py", "reader.py", "capture.py"):
        shutil.copyfile(MAIN.parent / name, package / name)
    script = r"""
import base64, sys, time, types
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
sys.modules['ga_media'] = sys.modules['plugins.ga_live'] = None
from standalone_live import main
h = types.SimpleNamespace(parent=types.SimpleNamespace(), cwd=str(Path.cwd()),
                          code_stop_signal=False, _done_hooks=[], _media=[], max_turns=5)
handle = main.start_live(h, demo=True)
try:
    key = ('ga_live', id(h))
    for turn in (1, 2):
        messages = [{'role': 'user', 'content': 'look'}]
        handle.attach(messages)
        blocks = {b['type']: b for b in messages[0]['content']}
        assert messages[0]['content'][0]['text'] == 'look'
        h.parent._turn_end_hooks[key](dict(self=h, turn=turn, tool_calls=[], next_prompt='next', exit_reason=None))
        assert not h._media
        assert base64.b64decode(blocks['image']['source']['data']).startswith(bytes.fromhex('ffd8'))
        assert base64.b64decode(blocks['input_audio']['input_audio']['data']).startswith(b'OggS')
finally:
    handle.stop()
    assert handle.closed.wait(7)
assert not h.parent._turn_end_hooks and not h._done_hooks
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", script], cwd=tmp_path, check=True, timeout=90)


@pytest.mark.parametrize("timing", ["before_pass", "during_pass", "during_idle"])
def test_live_steer_and_audio_reach_same_request(fake_live, monkeypatch, tmp_path, timing):
    mod, h, wh = load(), handler(tmp_path), WorkerHost(True)
    steer = importlib.import_module("ga_harness.plugins.ga-steer.main")
    ctx = Ctx(**{"run.host": wh})
    steer.apply(ctx, {})
    h.history_info = []
    upload = {"type": "image_ref", "id": "upload"}
    audio = {"type": "input_audio", "input_audio": {"data": "speech"}}
    sent = {"id": "s1", "text": "打开第二个文件"}
    waits = []

    def original(response, tool_calls, tool_results, turn, next_prompt, exit_reason):
        h.history_info.append("[Agent] ready")
        h.parent._turn_end_hooks["ga_live", id(h)](dict(self=h, turn=turn, tool_calls=tool_calls,
            next_prompt=next_prompt, exit_reason=exit_reason))
        if timing == "during_pass":
            return [{"type": "text", "text": next_prompt}, upload]
        return next_prompt

    def probe(reader, proc, listen, interrupted):
        waits.append(listen)
        assert not interrupted()
        wh.push["steer"](sent)
        assert interrupted()

    monkeypatch.setattr(mod.media.Reader, "wait_for_change", probe)
    monkeypatch.setattr(mod.media.Reader, "read", lambda reader, listen: [audio] if listen else [])
    h.turn_end_callback = original
    ctx.handlers["ga.agent_before"]({"handler": h}, lambda g: None)
    live = mod.start_live(h)
    try:
        if timing == "before_pass":
            wh.push["steer"](sent)
        if timing == "during_idle":
            # GA pops the idle continuation *before* running turn_end_callback.
            prompt = h.turn_end_callback(None, [], [], 1, h._done_hooks.pop(0), {"result": "CURRENT_TASK_DONE"})
        else:
            calls = [{"tool_name": "code_run", "args": {"script": "pass"}}]
            prompt = h.turn_end_callback(None, calls, [], 1, "tool output", {})
        assert waits == ([] if timing == "before_pass" else [True])
        messages = [{"role": "user", "content": prompt}]
        live.attach(messages)
        content = messages[-1]["content"]
        assert "".join(b.get("text", "") for b in content).count(sent["text"]) == 1
        assert content.count(audio) == 1
        if timing == "during_pass":
            assert upload in content
        assert h._done_hooks == [mod.IDLE]
        assert h.history_info == ["[Agent] ready", "[USER]: " + sent["text"]]
        assert [(event, data["ids"]) for event, data in wh.emitted] == [("steer.applied", ["s1"])]
    finally:
        live.stop()
        ctx.handlers["ga.agent_after"]({"handler": h}, lambda g: None)


def test_live_plain_first_reply_rearms_and_steer_interrupts(fake_live, monkeypatch, tmp_path):
    mod, h = load(), handler(tmp_path)
    checks = []
    def probe(reader, proc, audio, interrupted):
        checks.append(audio)
        assert not interrupted()
        h._done_hooks.insert(0, 'new instruction')
        assert interrupted()
    monkeypatch.setattr(mod.media.Reader, 'wait_for_change', probe)
    live = mod.start_live(h)
    try:
        hook = h.parent._turn_end_hooks['ga_live', id(h)]
        # agent_runner_loop breaks if there is no hook before turn_end.
        assert h._done_hooks == [mod.IDLE]
        hook(dict(self=h, turn=1, tool_calls=[], next_prompt=h._done_hooks.pop(0),
                  exit_reason={'result': 'CURRENT_TASK_DONE'}))
        assert checks == [True]
        assert h._done_hooks == ['new instruction', mod.IDLE]
        hook(dict(self=h, turn=2, tool_calls=[], next_prompt=h._done_hooks.pop(0),
                  exit_reason={'result': 'CURRENT_TASK_DONE'}))
        assert checks == [True] and h._done_hooks == [mod.IDLE]
    finally:
        live.stop()
    assert live.closed.wait(2) and not h._done_hooks


def test_live_idle_pass_but_not_real_tools(fake_live, monkeypatch, tmp_path):
    mod, h = load(), handler(tmp_path)
    checks = []
    monkeypatch.setattr(mod.media.Reader, 'wait_for_change',
                        lambda reader, proc, audio, interrupted: checks.append(audio))
    live = mod.start_live(h)
    try:
        live.attach([{'role': 'user', 'content': 'start'}], accepts_audio=False)
        hook = h.parent._turn_end_hooks['ga_live', id(h)]
        def run(script, **extra):
            hook(dict(self=h, turn=1, exit_reason=None, next_prompt='result',
                      tool_calls=[{'tool_name': 'code_run', 'args': {'script': script}}], **extra))
        run('print(123)')
        run('pass', injprompt='intervention')
        run('pass', injkeyinfo='new context')
        assert checks == []
        run(' pass\n')
        assert checks == [False] and h._done_hooks == [mod.IDLE]
        hook(dict(self=h, turn=h.max_turns, exit_reason=None, next_prompt='limit'))
        assert not h._done_hooks and live.closed.wait(2)
    finally:
        live.stop()


def test_live_stop_during_wait_does_not_rearm_or_send_tail(fake_live, monkeypatch, tmp_path):
    mod, h = load(), handler(tmp_path)
    waiting, interrupted_ok = threading.Event(), threading.Event()
    def probe(reader, proc, audio, interrupted):
        waiting.set()
        if wait(interrupted):
            interrupted_ok.set()
    monkeypatch.setattr(mod.media.Reader, 'wait_for_change', probe)
    live = mod.start_live(h)
    hook = h.parent._turn_end_hooks['ga_live', id(h)]
    thread = threading.Thread(target=hook, args=(dict(self=h, turn=1, exit_reason=True,
                              next_prompt=h._done_hooks.pop(0)),))
    thread.start()
    try:
        assert waiting.wait(2)
    finally:
        live.stop()
        thread.join(4)
    assert interrupted_ok.is_set() and live.closed.wait(2)
    assert not h._done_hooks and not h.parent._turn_end_hooks
    msgs = [{'role': 'user', 'content': 'stopped'}]
    live.attach(msgs)
    assert msgs[-1]['content'] == 'stopped'


def test_live_natural_end_delivers_last_frame_once(fake_live, tmp_path):
    mod, h = load(), handler(tmp_path)
    live = mod.start_live(h)
    try:
        Path(live.path).write_bytes(b'tail')
        fake_live[-1].code = 0
        hook = h.parent._turn_end_hooks['ga_live', id(h)]
        hook(dict(self=h, turn=1, exit_reason=True, next_prompt=h._done_hooks.pop(0)))
        assert not h._done_hooks
        msgs = [{'role': 'user', 'content': 'last'}]
        live.attach(msgs)
        assert msgs[-1]['content'][-2]['type'] == 'image'
        assert msgs[-1]['content'][-1]['text'] == '[Live ended]'
        assert live.closed.wait(2)
        msgs = [{'role': 'user', 'content': 'after'}]
        live.attach(msgs)
        assert msgs[-1]['content'] == 'after'
    finally:
        live.stop()


def test_live_model_consent_scoped_and_revalidated(monkeypatch):
    mod, runs, host = load(), Runs(), Host()
    models = [('claude_v', 'Camera'), ('oai_a', 'Audio')]
    monkeypatch.setattr(mod, '_model_choices', lambda: models)
    mod.mount_web(Ctx(**{'web.host': host, 'runs': runs}), {})
    assert host.routes['GET', 'models']({}) == (200, {'vision_model': models, 'speech_model': models[1:]})
    toggle = host.routes['POST', 'toggle']
    config = runs.rpc['ga-live']
    enable = {'session_id': 'a', 'enabled': True}
    both = dict(enable, vision_model='claude_v', speech_model='oai_a', continuous=True)
    for invalid in ({'vision_model': 'unknown'}, {'speech_model': 'claude_v'}, {'vision_model': []},
                    {'continuous': 'false'}, {'continuous': 1}):
        assert toggle({'body': {**enable, **invalid}})[0] == 400
    direct = dict(enable, continuous=True)
    assert toggle({'body': direct})[0] == 200
    assert config({'op': 'config', 'session_id': 'a'}) == {
        'enabled': True, 'audio': 'default', 'video': 'screen', 'demo': False, 'continuous': True}
    assert toggle({'body': dict(enable, enabled=False)})[0] == 200
    assert toggle({'body': both})[0] == 200
    assert config({'op': 'config', 'session_id': 'a'})['continuous'] is True
    assert config({'op': 'config', 'session_id': 'a'})['speech_model'] == 'oai_a'
    assert 'vision_model' not in config({'op': 'config', 'session_id': 'b'})
    assert toggle({'body': {**enable, 'vision_model': 'oai_a'}})[0] == 409
    assert toggle({'body': {**enable, 'enabled': False}})[0] == 200
    models.clear()
    assert toggle({'body': both})[0] == 400
    # Old clients must not silently reuse either destination.
    assert toggle({'body': enable})[0] == 200
    assert not {'speech_model', 'vision_model'}.intersection(config({'op': 'config', 'session_id': 'a'}))


def test_live_split_worker_text_only_for_non_audio_chat(fake_live, monkeypatch, tmp_path):
    from ga_harness import llmconfig
    mod, ctx, wh = load(), Ctx(), WorkerHost(True)
    original = wh.call
    def call(svc, body, timeout=None):
        reply = original(svc, body, timeout)
        if body['op'] == 'config':
            reply.update(vision_model='claude_v', speech_model='oai_a')
        return reply
    wh.call = call
    image = {'type': 'image', 'source': {'data': 'jpeg'}}
    sound = {'type': 'input_audio', 'input_audio': {'format': 'wav', 'data': 'sound'}}
    def read(reader, audio):
        assert reader.wav and audio
        return [sound, {'type': 'text', 'text': 'timestamp'}, image]
    monkeypatch.setattr(mod.media.Reader, 'read', read)
    entries = {'claude_v': {'model': 'eyes'}, 'oai_a': {'model': 'ears'}}
    monkeypatch.setattr(llmconfig, 'model_entries', lambda: entries)
    calls = []
    class Session:
        accepts_audio = False
        def __init__(self, cfg):
            self.model = cfg['model']
        def ask(self, message):
            prompt, block = message['content']
            calls.append((self.model, self.accepts_audio, message['role'], prompt['type'], block))
            yield 'private reasoning'
            return types.SimpleNamespace(content=self.model + ' result', tool_calls=[])
    monkeypatch.setitem(sys.modules, 'llmcore', types.SimpleNamespace(NativeOAISession=Session,
                                                                     NativeClaudeSession=Session))
    mod._worker(ctx, wh, {'session_id': 's'})
    client = types.SimpleNamespace(backend=types.SimpleNamespace(accepts_audio=False))
    messages = [{'role': 'user', 'content': 'private question'}]
    g = {'handler': handler(tmp_path), 'messages': messages, 'client': client}
    ctx.handlers['ga.agent_before'](g, lambda g: None)
    try:
        ctx.handlers['ga.llm_before'](g, lambda g: None)
        assert wh.emitted[-1][1]['audio_mode'] == 'transcribe'
        assert calls == [('ears', True, 'user', 'text', sound), ('eyes', False, 'user', 'text', image)]
        question, rules, *results = messages[0]['content']
        assert question == {'type': 'text', 'text': 'private question'}
        assert '演示画面的文字观察' in rules['text'] and '演示音频的转写' in rules['text']
        assert results == [{'type': 'text', 'text': t} for t in (
            '[Live transcript]\nears result', 'timestamp', '[Live visual observation]\neyes result')]
        assert entries == {'claude_v': {'model': 'eyes'}, 'oai_a': {'model': 'ears'}}
    finally:
        ctx.handlers['ga.agent_after'](g, lambda g: None)


def test_live_split_channel_error_and_stop(monkeypatch):
    routing = importlib.import_module('ga_harness.plugins.ga-live.routing')
    image = {'type': 'image', 'source': {'data': 'jpeg'}}
    sound = {'type': 'input_audio', 'input_audio': {'data': 'sound'}}
    calls = []
    def fail(key, block):
        calls.append((key, block))
        raise RuntimeError('private error')
    monkeypatch.setattr(routing, '_observe', fail)
    for vision, speech, direct in [('v', '', sound), ('', 's', image)]:
        result = routing.route([image, sound], vision, speech, lambda: False)
        assert direct in result
        failure = next(b for b in result if b['type'] == 'text')
        assert 'failed' in failure['text'] and 'private' not in failure['text']
        assert len(result) == 2
    assert calls == [('v', image), ('s', sound)]
    calls.clear()
    assert routing.route([image, sound], 'v', 's', lambda: bool(calls)) == []
    assert calls == [('v', image)]


def test_live_transcriber_wav_header_and_cursor(monkeypatch, tmp_path):
    import base64, io, wave
    media = load().media
    reader = media.Reader('ffmpeg', tmp_path / 'dummy.ts')
    reader.wav = True
    pcm = b'\x10\x00' * 320
    def samples(start, filters, *args):
        assert start == 0 and 'pcm_s16le' in args
        return types.SimpleNamespace(stdout=pcm, stderr=b'pts:16 n:0 nb_samples:320')
    monkeypatch.setattr(reader, '_audio_from', samples)
    _, block = reader._audio()
    assert reader.cursor == 336 and block['input_audio']['format'] == 'wav'
    with wave.open(io.BytesIO(base64.b64decode(block['input_audio']['data']))) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, media.AUDIO_HZ)
        assert wav.getnframes() == 320 and wav.readframes(320) == pcm


def dispatch_result(h, name="code_run", **kwargs):
    with pytest.raises(StopIteration) as stop:
        next(h.dispatch(name, {}, None, **kwargs))
    return stop.value.value


def test_continuous_queue_and_dispatch_boundaries(tmp_path):
    control = importlib.import_module("ga_harness.plugins.ga-live.continuous").Controller()
    h = handler(tmp_path)
    def original(name, args, response, **kw):
        if name == "running":
            yield "progress"
        return name
    h.dispatch = original
    restore = control.guard(h)
    try:
        running = h.dispatch("running", {}, None)
        assert next(running) == "progress"
        control.publish("video", ["old"])
        control.publish("video", ["latest"])
        assert dispatch_result(h) == "code_run"  # frames alone never cancel
        control.publish("audio", ["raw"])
        assert control.ready.is_set() and dispatch_result(h) == "code_run"  # nor does untranscribed audio
        assert control.take() == ["raw", "latest"]
        control.publish("video", ["latest"])
        for n in range(10):
            control.publish("audio", [n], spoken=True)
        with pytest.raises(StopIteration) as stop:
            next(running)
        assert stop.value.value == "running"
        for i in range(2):
            result = dispatch_result(h, index=i, tool_num=2)
            assert not result.should_exit and "Not executed" in result.data
        assert dispatch_result(h, "no_tool") == "no_tool"
        warning, *blocks = control.take()
        assert "omitted" in warning["text"] and blocks == [*range(2, 10), "latest"]
        assert not control.ready.is_set() and not control.take()
        assert dispatch_result(h) == "code_run"
        control.publish("audio", ["error"], failed=True)
        assert control.take() == ["error"]
        control.publish("audio", ["error"], failed=True)
        assert not control.ready.is_set()  # no repeated idle wakes
    finally:
        restore()
    assert h.dispatch is original and not hasattr(h, "_gah_live_steer")
    control.publish("audio", ["late"])
    assert not control.take()


def test_continuous_steer_owns_delivery_across_request_boundary(fake_live, tmp_path):
    mod, h, wh = load(), handler(tmp_path), WorkerHost(True)
    ctx = Ctx(**{"run.host": wh})
    importlib.import_module("ga_harness.plugins.ga-steer.main").apply(ctx, {})
    h.history_info = []
    h.turn_end_callback = lambda response, calls, results, turn, prompt, reason: prompt
    def original(*args):
        yield from ()
        return "ran"
    h.dispatch = original
    ctx.handlers["ga.agent_before"]({"handler": h}, lambda g: None)
    live = mod.start_live(h, continuous=True, audio="none")
    try:
        wh.push["steer"]({"id": "s1", "text": "第二个"})
        messages = [{"role": "user", "content": "old prompt"}]
        live.attach(messages)
        prompt_block, rules = messages[0]["content"]
        assert prompt_block == {"type": "text", "text": "old prompt"}
        assert "麦克风已关闭" in rules["text"] and "第二个" not in rules["text"]
        assert not wh.emitted
        assert "Not executed" in dispatch_result(h).data
        prompt = h.turn_end_callback(None, [{}], [], 1, "tool output", {})
        assert prompt.count("第二个") == 1
        assert [(e, d["ids"]) for e, d in wh.emitted] == [("steer.applied", ["s1"])]
        assert dispatch_result(h) == "ran"
    finally:
        live.stop()
        ctx.handlers["ga.agent_after"]({"handler": h}, lambda g: None)
    assert h.dispatch is original and not h._done_hooks


@pytest.mark.parametrize("continuous", [False, True])
@pytest.mark.parametrize("vision", ["", "eyes"])
def test_live_direct_audio_with_optional_vision(fake_live, monkeypatch, tmp_path, continuous, vision):
    mod, h = load(), handler(tmp_path)
    h.dispatch = lambda *a: iter(())
    routing = importlib.import_module("ga_harness.plugins.ga-live.routing")
    audio = {"type": "input_audio", "input_audio": {"format": "opus", "data": "voice"}}
    frame = {"type": "image", "source": {"data": "frame"}}
    observed = []

    def observe(key, block):
        observed.append((key, block))
        return "description"

    def read(reader, listen):
        assert not getattr(reader, "wav", False)
        return ([audio] if listen else []) + [frame]

    def speech(reader, *, final):
        assert not getattr(reader, "wav", False)
        return next(utterances, [])

    utterances = iter([[audio]])
    frames = iter([[frame]])
    monkeypatch.setattr(routing, "_observe", observe)
    monkeypatch.setattr(mod.media.Reader, "read", read)
    monkeypatch.setattr(mod.media.Reader, "speech", speech, raising=False)
    monkeypatch.setattr(mod.media.Reader, "_video", lambda self: next(frames, []), raising=False)
    live = mod.start_live(h, continuous=continuous, vision_model=vision)
    try:
        if continuous:
            control = h._gah_live_steer.__self__
            Path(live.path).write_bytes(b"fake")
            assert wait(lambda: control.speech and control.frame)
        messages = [{"role": "user", "content": "hello"}]
        live.attach(messages)
        prompt, rules, sound, visual = messages[-1]["content"]
        assert prompt["text"] == "hello" and "麦克风声音" in rules["text"]
        assert sound == audio and not live.transcribe
        assert observed == ([("eyes", frame)] if vision else [])
        assert visual == ({"type": "text", "text": "[Live visual observation]\ndescription"} if vision else frame)
    finally:
        live.stop()


def test_continuous_unsupported_audio_does_not_steer(fake_live, tmp_path):
    mod, h = load(), handler(tmp_path)
    h.dispatch = lambda *a: iter(())
    live = mod.start_live(h, continuous=True)
    try:
        control = h._gah_live_steer.__self__
        audio = {"type": "input_audio"}
        control.publish("audio", [audio])
        control.publish("video", [{"type": "image"}])
        msgs = [{"role": "user", "content": "typed"}]
        live.attach(msgs, accepts_audio=False)
        assert [b["type"] for b in msgs[-1]["content"]] == ["text", "text", "image"]
        assert "当前模型不接收音频" in msgs[-1]["content"][1]["text"]
        control.publish("audio", [audio])
        assert not control.ready.is_set() and not control.speech
        live.attach(msgs, accepts_audio=True)
        assert audio not in msgs[-1]["content"]
        control.publish("audio", [audio])
        assert control.ready.is_set() and control.take() == [audio]
    finally:
        live.stop()


def test_continuous_slow_vision_does_not_block_speech_or_close(fake_live, monkeypatch, tmp_path):
    mod, h = load(), handler(tmp_path)
    routing = importlib.import_module("ga_harness.plugins.ga-live.routing")
    entered, release = threading.Event(), threading.Event()
    h.dispatch = lambda *a: iter(())
    audio = iter([[{"type": "input_audio"}], [{"type": "input_audio"}]])
    def observe(model, block):
        if model == "eyes":
            entered.set()
            release.wait(5)
            return "late frame"
        return "改选蓝色"
    monkeypatch.setattr(routing, "_observe", observe)
    monkeypatch.setattr(mod.media.Reader, "_video", lambda self: [{"type": "image"}], raising=False)
    monkeypatch.setattr(mod.media.Reader, "speech", lambda self, final: next(audio, []), raising=False)
    live = mod.start_live(h, continuous=True, vision_model="eyes", speech_model="ears")
    control = h._gah_live_steer.__self__
    try:
        Path(live.path).write_bytes(b"fake")
        assert entered.wait(3) and control.ready.wait(3)
        msgs = [{"role": "user", "content": "typed"}]
        live.attach(msgs, accepts_audio=False)
        blocks = msgs[-1]["content"]
        prompt, rules, *results = blocks
        assert prompt["text"] == "typed" and "麦克风声音的转写" in rules["text"]
        assert results and "改选蓝色" in results[0]["text"]
        assert all(b["type"] == "text" for b in blocks)
        live.stop()
        assert live.closed.wait(2) and not control.finished.is_set()
    finally:
        live.stop()
        release.set()
    assert control.finished.wait(2) and not control.take()


def test_continuous_ffmpeg_splits_speech_and_flushes_tail(tmp_path):
    import shutil, subprocess
    if not (exe := shutil.which("ffmpeg")):
        pytest.skip("system FFmpeg unavailable")
    media = load().media
    path = tmp_path / "synthetic.ts"
    # No devices, network, speech recognition or wall-clock playback.
    subprocess.run([exe, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        f"sine=frequency=550:sample_rate={media.AUDIO_HZ}:duration=4",
        "-af", "volume=0:enable='lt(t,0.5)+between(t,1.1,3.5)'", "-c:a", "aac",
        "-muxdelay", "0", "-f", "mpegts", str(path)], check=True, timeout=15)
    reader = media.Reader(exe, path)
    reader.wav = True
    first = reader.speech()
    assert first[1]["input_audio"]["format"] == "wav"
    assert 1.2 < reader.cursor / media.AUDIO_HZ < 1.8
    assert not reader.speech()  # trailing tone still active
    assert 3 < reader.cursor / media.AUDIO_HZ < 3.6
    assert reader.speech(final=True)[1]["type"] == "input_audio"
    assert reader.cursor / media.AUDIO_HZ >= 4
    assert not reader.speech(final=True)


def test_overlay_feed_shows_reply_not_tool_output():
    ov = importlib.import_module("ga_harness.plugins.ga-live.overlay")
    assert ov.clean("<thinking>plan</thinking><summary>点开设置</summary>\n\n\n已打开。") == "点开设置\n已打开。"
    assert ov.clean("好的<thinking>unfinished") == "好的"
    assert ov.clean("字" * 2000).startswith("…") and len(ov.clean("字" * 2000)) == ov.TAIL + 1
    shown, now = [], [0.0]
    feed = ov.Feed(shown.append, interval=1, clock=lambda: now[0])
    feed.final("上一条")
    feed.begin()
    assert shown == ["上一条"]  # the previous reply stays until new text arrives
    now[0] = 2
    feed.chunk("好的，")
    feed.chunk("马上")  # throttled, delivered by the next update
    assert shown[-1] == "好的，"
    feed.final("好的，马上打开。")
    feed.chunk("tool output")
    assert shown[-1] == "好的，马上打开。" and feed.text == "好的，马上打开。"
    feed.begin()
    feed.final("")  # a tool-only reply keeps the last text
    assert shown[-1] == "好的，马上打开。"


def test_overlay_process_is_optional_and_latest_wins():
    ov = importlib.import_module("ga_harness.plugins.ga-live.overlay")
    def missing(*a, **kw):
        raise OSError("no python")
    off = ov.Overlay(popen=missing)
    assert off.open() is False
    off.show("ignored"); off.close()

    class Pipe:
        def __init__(self):
            self.lines, self.closed, self.gate = [], False, threading.Event()
        def write(self, data):
            self.gate.wait(3)
            self.lines.append(data.decode("utf-8"))
        def flush(self):
            pass
        def close(self):
            self.closed = True
    class Child(Proc):
        def __init__(self):
            super().__init__(); self.stdin = Pipe()
        def wait(self, timeout=None):
            self.code = 0; return 0
    made = []
    def popen(cmd, **kw):
        made.append((cmd, kw)); return Child()
    window = ov.Overlay(popen=popen, executable=sys.executable)
    assert window.open()
    cmd, kw = made[0]
    assert cmd[1] == "-I" and cmd[2].endswith("overlay.py") and kw["stdin"] == ov.subprocess.PIPE
    pipe = window.proc.stdin
    window.show("一")
    assert wait(lambda: window.latest is None)  # the writer holds "一" and is stalled
    window.show("二"); window.show("三")  # never blocks; only the newest survives
    pipe.gate.set()
    assert wait(lambda: len(pipe.lines) == 2)
    assert [__import__("json").loads(line)["text"] for line in pipe.lines] == ["一", "三"]
    window.close()
    assert wait(lambda: pipe.closed) and window.proc is None
    window.show("after close")
    assert len(pipe.lines) == 2


def test_worker_overlay_follows_live_and_reply(fake_live, tmp_path):
    mod = load()
    class Window:
        def __init__(self):
            self.events = []
        def open(self):
            self.events.append("open"); return True
        def show(self, text):
            self.events.append(text)
        def close(self):
            self.events.append("close")
    window, ctx, wh = Window(), Ctx(), WorkerHost(True)
    mod._worker(ctx, wh, {"session_id": "s"}, window)
    h = handler(tmp_path)
    g = {"handler": h, "client": types.SimpleNamespace(backend=None), "messages": [{"role": "user", "content": "hi"}]}
    ctx.handlers["ga.agent_before"](g, lambda g: None)
    try:
        assert window.events == ["open"]
        ctx.handlers["ga.llm_before"](g, lambda g: None)
        ctx.handlers["agent.chunk"]("好的")
        assert window.events[-1] == "好的"
        other = {"handler": handler(tmp_path), "response": types.SimpleNamespace(content="别的任务")}
        assert ctx.handlers["ga.llm_after"](other, lambda g: "next") == "next"
        assert window.events[-1] == "好的"
        ctx.handlers["ga.llm_after"]({**g, "response": types.SimpleNamespace(content="好的，已打开。")}, lambda g: None)
        ctx.handlers["agent.chunk"]("tool output")
        assert window.events[-1] == "好的，已打开。"
    finally:
        ctx.handlers["ga.agent_after"](g, lambda g: None)
    assert wait(lambda: "close" in window.events)

    plain = Ctx()
    mod._worker(plain, WorkerHost(True), {"session_id": "s"})
    assert "agent.chunk" not in plain.handlers and "ga.llm_after" not in plain.handlers
