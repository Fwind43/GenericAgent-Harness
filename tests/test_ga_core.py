import textwrap
import uuid

from ga_harness.kernel import Runtime
from ga_harness.kernel.loader import discover, mount
from pathlib import Path

PLUGINS = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins"

FAKE = textwrap.dedent('''
    import queue
    class GenericAgent:
        def __init__(self):
            self.llmclients = ["fake"]; self.inc_out = False
            self.task_queue = queue.Queue(); self.aborted = 0; self.exited = False
        def put_task(self, query, source="user", images=None):
            dq = queue.Queue(); self.task_queue.put({"query": query, "output": dq}); return dq
        def abort(self): self.aborted += 1
        def run(self):
            while True:
                t = self.task_queue.get()
                if isinstance(t, str): self.exited = True; break
                q = t["query"]; acc = ""
                for ch in q:
                    acc += ch; t["output"].put({"next": acc if not self.inc_out else ch})
                t["output"].put({"done": "echo:" + q})
                self.task_queue.task_done()
''')


def _mount(tmp_path, inc_out):
    mod = "fake_agentmain_" + uuid.uuid4().hex[:8]
    (tmp_path / f"{mod}.py").write_text(FAKE, encoding="utf-8")
    rt = Runtime()
    mount(rt, [{"name": "ga-core", "disabled": False,
                "config": {"ga_root": str(tmp_path), "module": mod, "inc_out": inc_out}}], discover([PLUGINS]))
    return rt


def test_run_streams_and_returns(tmp_path):
    for inc in (True, False):
        rt = _mount(tmp_path, inc)
        assert rt.handles["ga-core"].state == "active"
        chunks, done = [], []
        rt.ctx.events.on("agent.chunk", chunks.append)
        rt.ctx.events.on("agent.done", lambda text, item: done.append(text))
        assert rt.ctx.get("agent").run("abc", timeout=5) == "echo:abc"
        assert "".join(chunks) == "abc" and done == ["echo:abc"]
        raw = rt.ctx.get("ga.agent")
        rt.dispose()
        assert raw.exited and raw.aborted == 1
        assert rt.ctx.get("agent") is None


def test_update_slash_cmd_expands_official_prompt(tmp_path):
    pkg = tmp_path / "frontends"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "slash_cmds.py").write_text(textwrap.dedent('''
        def prompt_for(cmd, args_text=""):
            if cmd == "update":
                base = "[SYSTEM COMMAND: SELF-UPDATE]"
                return f"{base}\\n\\nUser notes: {args_text}" if args_text else base
            return None
    '''), encoding="utf-8")
    (tmp_path / ".gah-ga-ref").write_text("e4d956f0207a2d268704634473196353946481bc\n", encoding="utf-8")
    rt = _mount(tmp_path, True)
    try:
        out = rt.ctx.get("agent").run("/update keep local prompt tweaks", timeout=5)
        assert out.startswith("echo:[SYSTEM COMMAND: SELF-UPDATE]")
        assert "User notes: keep local prompt tweaks" in out
        assert str(tmp_path.resolve()) in out
        assert "e4d956f0207a2d268704634473196353946481bc" in out
        assert "git reset --mixed e4d956f0207a2d268704634473196353946481bc" in out
    finally:
        rt.dispose()


def test_ga_core_seeds_empty_mykey_before_loading_agent(tmp_path):
    (tmp_path / "agentmain.py").write_text("# real GA marker\n", encoding="utf-8")
    mod = "fake_agentmain_" + uuid.uuid4().hex[:8]
    (tmp_path / f"{mod}.py").write_text(
        "import os, queue\n"
        f"MYKEY_PRESENT_AT_IMPORT = os.path.isfile(os.path.join({str(tmp_path)!r}, 'mykey.py'))\n"
        "class GenericAgent:\n"
        "    def __init__(self):\n"
        "        self.llmclients = []; self.llmclient = None; self.inc_out = False\n"
        "        self.task_queue = queue.Queue()\n"
        "    def abort(self): pass\n"
        "    def run(self):\n"
        "        while True:\n"
        "            if isinstance(self.task_queue.get(), str): break\n",
        encoding="utf-8",
    )
    rt = Runtime()
    mount(rt, [{"name": "ga-core", "disabled": False,
                "config": {"ga_root": str(tmp_path), "module": mod}}], discover([PLUGINS]))
    try:
        import sys
        assert sys.modules[mod].MYKEY_PRESENT_AT_IMPORT is True
        assert (tmp_path / "mykey.py").is_file()
    finally:
        rt.dispose()

