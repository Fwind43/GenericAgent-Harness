"""project-memory: layered project memory (shared global L0 / project L1-L3).

Activation follows GA's official ``plugins/project_mode``: the active project is
``agent._ga_project_mode_name`` (set per request by workspace-store, both in the
host and in isolated run workers).  For that project this plugin

* seeds ``<GA>/temp/projects/<name>/memory/`` with L1 ``project_mem_insight.txt``
  and L2 ``project_mem.txt`` (create-only, never overwriting existing knowledge;
  L0 follows GA's shared global ``<GA>/memory/memory_management_sop.md`` rather
  than duplicating a per-project copy), and
* appends a ``[project memory]`` block whenever GA passes a ``role="system"``
  message (turn 1 of each run): identity, shared global L0 path, project L1 in
  full and paths to project L2/L3 and the official ``project_memory.md``.
  Consistent with global memory, L2 and ``project_memory.md`` are read on demand
  by default (optional excerpts are only pre-injected when ``facts_limit`` /
  ``legacy_limit`` > 0). Later turns omit the system message so GA's
  ``backend.system`` stays intact and prompt-cacheable.

The block is delimited, so it is replaced rather than duplicated on each call and
coexists with other system-prompt plugins regardless of hook order.  GA's own
project_mode injection (L1 pointer appended to the user message) stays active.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

BEGIN = "[project memory]"
END = "[/project memory]"
_BLOCK = re.compile(r"\n*" + re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)

INDEX = '# [Project Memory Insight]\nL2: project_mem.txt\nL3:\n[RULES]\n'
SEEDS = (("project_mem_insight.txt", INDEX), ("project_mem.txt", "# [Project Facts]\n"))


def ga_root(hooks) -> Path:
    try:
        from plugins import project_mode
        root = getattr(project_mode, "_PROJECT_ROOT", None)
        if root:
            return Path(root)
    except Exception:
        pass
    return Path(hooks.__file__).resolve().parents[1]


def global_l0_path(hooks) -> Path:
    return ga_root(hooks) / "memory" / "memory_management_sop.md"


def project_dir(hooks, name):
    """Same directory as GA's official project_mode (``<GA>/temp/projects/<name>``)."""
    try:
        from plugins import project_mode
        return Path(project_mode._project_dir(name))
    except Exception:
        return ga_root(hooks) / "temp" / "projects" / name


def seed(workspace: Path) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        with (workspace / "project_memory.md").open("x", encoding="utf-8"):
            pass
    except FileExistsError:
        pass
    memory = workspace / "memory"
    memory.mkdir(parents=True, exist_ok=True)
    for filename, heading in SEEDS:
        try:
            with (memory / filename).open("x", encoding="utf-8") as handle:
                handle.write(heading)
        except FileExistsError:
            pass
    return memory


def excerpt(path: Path, limit: int) -> str:
    try:
        with path.open("r", encoding="utf-8") as handle:
            content = handle.read(limit + 1)
    except FileNotFoundError:
        return "[Not saved: %s]" % path
    except (OSError, UnicodeError) as exc:
        return "[Unavailable: %s: %s]" % (path, exc)
    if len(content) > limit:
        content = content[:limit] + "\n[Excerpt truncated; read the source for remaining history.]"
    return "Source: %s\n%s" % (path, content)


def _limit(config, key: str, default: int = 0) -> int:
    raw = config.get(key)
    if raw is None or raw == "":
        return default
    return max(0, int(raw))


def build(
    name: str,
    workspace: Path,
    memory: Path,
    facts_limit: int = 0,
    legacy_limit: int = 0,
    global_l0: Path | None = None,
) -> str:
    try:
        l1 = (memory / "project_mem_insight.txt").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        l1 = "[Project L1 unavailable: %s]" % exc
    official = workspace / "project_memory.md"
    l0 = str(global_l0) if global_l0 is not None else "../memory/memory_management_sop.md"
    parts = [
        BEGIN + "\nCurrent project: " + name,
        "Project workspace: " + str(workspace),
        "This conversation belongs to the current project above. Use this identity, "
        "not a project inferred from global memory or previous conversation content. "
        "The workspace is project context, not evidence of a repository location or a changed process cwd. "
        "Saved project memory describes prior work, not necessarily current deployment state. "
        "Before answering questions about earlier work, consult L1 and read relevant L2/L3 files on demand. "
        "Missing or partial memory does not mean no work was done. Never invent unsaved history.",
        "Memory directory: " + str(memory),
        "L0 (shared global meta-SOP; read before writing any project memory): " + l0,
        "Project layers: L1: project_mem_insight.txt; L2: project_mem.txt; "
        "L3: topic SOP .md/.py files in this memory directory. No L4. "
        "Follow the shared global L0 rules for all project memory writes (patch only, never overwrite or code_run); "
        "project memory supplements, not replaces, global memory. Read L2/L3 on demand. "
        "Preserve official project storage.",
        "Official memory source (preserve the original; read and distill relevant "
        "knowledge into L1-L3 as needed): " + str(official),
        "[Project L1]\n" + l1,
    ]
    if facts_limit > 0:
        parts.append("[Saved project facts \u2014 L2]\n" + excerpt(memory / "project_mem.txt", facts_limit))
    if legacy_limit > 0:
        parts.append("[Legacy project history \u2014 read-only source]\n" + excerpt(official, legacy_limit))
    parts.append(END)
    return "\n".join(parts)


def apply_block(messages, text):
    """Replace (or remove, when text is None) this plugin's block in an existing system message.

    GA only carries a ``role="system"`` entry on turn 1; later turns omit it so
    ``NativeToolClient`` keeps ``backend.system`` intact. Never insert a bare system
    message when none is present, or it would overwrite GA's base prompt and bust caching.
    """
    index = next((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "system"), None)
    if index is None:
        return
    message = messages[index]
    content = message.get("content")
    if isinstance(content, str):
        clean = _BLOCK.sub("\n", content).rstrip("\n") if BEGIN in content else content
        new = clean + ("\n\n" + text if text else "")
    elif isinstance(content, list):
        new = [b for b in content if not (isinstance(b, dict) and BEGIN in str(b.get("text", "")))]
        if text:
            new.append({"type": "text", "text": text})
    else:
        return
    if new != content:
        messages[index] = {**message, "content": new}


OFFICIAL_MODULE = "plugins.project_mode"


def suppress_official(hooks):
    """Detach GA's official project_mode injection so the model receives one memory policy.

    The official plugin appends its own project context (single project_memory.md, write-back
    reminder) to the user message on ``agent_before``; that contradicts the layered L1-L3 rules.
    GA source is untouched: only its callbacks are removed from GA's hook registry.
    Returns the removed callbacks so they can be restored when this plugin unloads.
    """
    registry = getattr(hooks, "_registry", None)
    if not isinstance(registry, dict):
        return []
    removed = []
    for event, callbacks in list(registry.items()):
        for fn in list(callbacks or ()):
            if getattr(fn, "__module__", None) == OFFICIAL_MODULE:
                hooks.unregister(event, fn)
                removed.append((event, fn))
    return removed


def apply(ctx, config):
    hooks = ctx.get("ga.hooks")
    removed = []

    def detach():
        removed.extend(suppress_official(hooks))

    def restore():
        for event, fn in removed:
            if fn not in hooks._registry.get(event, []):
                hooks.register(event)(fn)
        removed.clear()

    detach()
    ctx.scope.add(restore)
    facts_limit = _limit(config, "facts_limit", 0)
    legacy_limit = _limit(config, "legacy_limit", 0)

    def before(g, nxt):
        messages = g.get("messages")
        handler = g.get("handler")
        agent = getattr(handler, "parent", None)
        if isinstance(messages, list) and agent is not None:
            if not any(isinstance(m, dict) and m.get("role") == "system" for m in messages):
                return nxt(g)
            name = getattr(agent, "_ga_project_mode_name", None)
            text = None
            if name:
                try:
                    workspace = project_dir(hooks, name)
                    text = build(
                        name,
                        workspace,
                        seed(workspace),
                        facts_limit,
                        legacy_limit,
                        global_l0=global_l0_path(hooks),
                    )
                except OSError as exc:
                    text = BEGIN + "\n[Project memory unavailable for %s: %s]\n" % (name, exc) + END
            apply_block(messages, text)
        return nxt(g)

    def agent_before(g, nxt):
        detach()  # official plugin may load after this one; effective from the next hook dispatch
        return nxt(g)

    ctx.on("ga.agent_before", agent_before)
    ctx.on("ga.llm_before", before)
    ctx.provide("project.memory", {"project_dir": lambda name: project_dir(hooks, name)})
