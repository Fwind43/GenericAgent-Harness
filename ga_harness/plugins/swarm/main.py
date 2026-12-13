"""swarm: mesh-style multi-session collaboration on a shared message board.

A swarm belongs to one *coordinator* session (the session where swarm mode is turned
on). Only the coordinator adds or removes *members*; every member is its own child
session with a role brief, optional model/effort and optional git worktree. All
participants talk through one board: ``@name``, ``@group`` and ``@all`` mentions wake
the mentioned participants (unlike conductor mode, members talk to each other
directly; the coordinator does not relay).

The host owns everything durable: swarms, members, posts, read cursors, wake queue,
concurrency limits, the ping-pong gate and the idle monitor that wakes the
coordinator once the board goes quiet. The worker half (``swarm-worker``) only exposes
tools and prompt text, talking to this plugin over the ``swarm`` RPC.

User messages sent directly to a member session are private: they run with the
ordinary user source and never appear on the board unless the member posts.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from ga_harness.worker import EMPTY_REPLY, LLM_FAILED

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
SOURCE = "swarm"
COORD = "coordinator"
RESERVED = {COORD, "all", "user", "system", "here", "everyone"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_-]{0,31})")
MAX_TEXT = 20000
MAX_POSTS = 2000
SNAPSHOT_POSTS = 200
PINGPONG_WINDOW = 10
WAKE_QUOTE_MAX = 8  # board posts quoted in one wake-up/steer; the rest are counted
# Delays before resuming the same board assignment in the same member session.
RECOVERY_DELAYS = (5, 15, 60)
WORKER_CRASH_ERRORS = frozenset({
    "Worker could not start", "Worker monitor could not start", "Worker exited before completion",
    "Worker connection closed before completion", "Run monitor stopped before completion",
    "Run output could not be saved",
})
DEFAULTS = {"max_concurrent": 3, "global_max": 6, "idle_wake": 30,
            "max_auto_wakes": 60, "turn_timeout": 3600, "stall_warn": 600}


def _store_path(sessions):
    base = getattr(sessions, "path", None)
    return Path(base).with_name("swarm.json") if base else HERE / "swarm.json"


def _git(cwd, *args, timeout=60):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=timeout,
                          creationflags=flags, stdin=subprocess.DEVNULL)
    out = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode:
        err = done.stderr.decode("utf-8", "replace").strip() or out
        raise RuntimeError(f"git {args[0]} failed: {err[:500]}")
    return out


def _add_worktree(source, root, key, branch):
    """Fresh branch of the repository at ``source`` in its own directory.
    Returns (workdir, branch, repo top, base commit, worktree root)."""
    try:
        top = _git(source, "rev-parse", "--show-toplevel")
    except (OSError, RuntimeError) as error:
        raise ValueError(f"worktree needs a git repository: {source} ({error})") from None
    top = str(Path(top).resolve())
    base = _git(top, "rev-parse", "HEAD")
    target = Path(root) / key
    target.parent.mkdir(parents=True, exist_ok=True)
    _git(top, "worktree", "add", "-b", branch, str(target), base, timeout=300)
    src = Path(source).resolve()
    rel = src.relative_to(top) if src != Path(top) else Path()
    workdir = target / rel
    return str(workdir if workdir.is_dir() else target), branch, top, base, str(target)


def _seat(name, role, brief, *, groups=(), worktree=False):
    return {"name": name, "role": role, "brief": brief, "groups": list(groups), "worktree": worktree}


TEAM_TEMPLATES = [
    {"id": "delivery", "name": "Software Delivery Squad", "name_zh": "研发交付小队",
     "description": "Plan, implement in isolation, review independently and verify the merge.",
     "description_zh": "拆解需求，隔离开发，独立验收后合流验证。",
     "workflow": "Architect posts interfaces and acceptance cases. Dev submits a commit and test log to reviewer. "
                 "After approval, integrator verifies the combined change and reports the final revision.",
     "pins": ["Dev and reviewer must be different people. Record the base, commit, test commands and remaining risks."],
     "members": [
         _seat("architect", "Architect", "Define boundaries, dependency order and executable acceptance cases. Pin interfaces."),
         _seat("dev", "Developer", "Implement the agreed slice with tests. Share your branch, commit and evidence for review.",
               worktree=True),
         _seat("reviewer", "Independent reviewer", "Inspect the submitted diff against acceptance cases. Return defects with reproduction steps."),
         _seat("integrator", "Integrator", "Check approved changes for conflicts and run the integrated suite. Report rollback points.")]},
    {"id": "research", "name": "Deep Research Squad", "name_zh": "深度调研小队",
     "description": "Gather primary sources, cross-check claims and write a cited report.",
     "description_zh": "多路检索一手资料，交叉核验，形成可追溯的报告。",
     "workflow": "Lead defines questions and scope. Researchers collect evidence. Fact checker flags contradictions. "
                 "Writer drafts the report and lead checks coverage against the original questions.",
     "pins": ["For each claim record the source, date and supporting passage. Label estimates and unresolved disagreements."],
     "members": [
         _seat("lead", "Research lead", "Break the question into testable claims. Synthesize the evidence and identify gaps."),
         _seat("researcher", "Researcher", "Search independent sources and collect primary evidence, dates and counterexamples.",
               groups=("researchers",)),
         _seat("fact_checker", "Fact checker", "Verify quotations, denominators and dates against originals. Challenge unsupported inferences."),
         _seat("writer", "Report writer", "Lead with findings. Link each claim to checked evidence and close with limitations.")]},
    {"id": "debug", "name": "Bug Investigation Squad", "name_zh": "排障对抗小队",
     "description": "Reproduce a failure, fix the cause and check for regressions.",
     "description_zh": "稳定复现并定位根因，最小修复，独立验证边界与回归。",
     "workflow": "Reproducer shares a failing case and baseline. Fixer submits a minimal patch and regression test. "
                 "Verifier reruns the original case and adjacent scenarios before sign-off.",
     "pins": ["Record environment, input, expected and observed results. Require a failing baseline and passing fixed revision."],
     "members": [
         _seat("reproducer", "Reproducer", "Minimize the failing input and isolate the first incorrect state. Document a repeatable command."),
         _seat("fixer", "Fixer", "Explain the root cause, add a failing regression test and fix only the responsible code.",
               worktree=True),
         _seat("verifier", "Verifier", "Check both revisions independently. Exercise boundary inputs and report any remaining failures.")]},
]


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.persistence_error = None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except Exception as error:
            log.warning("swarm: cannot read %s: %s", self.path, error)
            data = {}
        self.data = {"swarms": data.get("swarms") if isinstance(data.get("swarms"), dict) else {}}

    def save(self):
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".swarm-", suffix=".json", dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False)
            os.replace(tmp, self.path)
            tmp = None
            self.persistence_error = None
        except Exception as error:
            self.persistence_error = str(error)
            log.warning("swarm: cannot save %s: %s", self.path, error)
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)


def _num(config, key):
    try:
        value = int((config or {}).get(key, DEFAULTS[key]))
    except (TypeError, ValueError):
        value = DEFAULTS[key]
    return max(1, value)


def apply(ctx, config):
    host, runs, sessions = ctx.get("web.host"), ctx.get("runs"), ctx.get("sessions")
    frontend = host.frontend
    lock = threading.RLock()
    changed = threading.Condition(lock)
    stop = threading.Event()
    store = Store(_store_path(sessions))
    swarms = store.data["swarms"]  # coordinator session id -> swarm
    settings = {k: _num(config, k) for k in DEFAULTS}

    # Old state has no saved assignment. Only new member wakes can be replayed.
    for sw in swarms.values():
        sw.setdefault("tasks", {})
        sw.setdefault("task_seq", max((int(k[1:]) for k in sw["tasks"]), default=0))
        sw.setdefault("pins", {})
        sw.setdefault("escalated_pairs", [])
        # Older coordinators marked a delivered phase as finished. Keep its board and
        # leave it quiet across restarts until the user chooses to continue.
        if sw.pop("finished", None) and sw.get("enabled"):
            sw["awaiting_user"] = True
        for m in _all_parts(sw):
            if not sw.get("enabled") or m.get("removed"):
                m.pop("assignment", None)
            if m.get("status") == "starting" or (m.get("status") == "running" and not m.get("run_id")):
                m.update(status="idle", run_id=None)
        sw.setdefault("wakes", 0)

    # ---- helpers ---------------------------------------------------------
    def _sid(body, key="session_id"):
        sid = body.get(key)
        if not isinstance(sid, str) or not sid:
            raise ValueError(f"{key} is required")
        return sid

    def _text(body, key, required=True, limit=MAX_TEXT):
        value = body.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            if required:
                raise ValueError(f"{key} is required")
            return ""
        if not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
        value = value.strip()
        if len(value) > limit:
            raise ValueError(f"{key} is too long (max {limit} characters)")
        return value

    def _locate(sid):
        """(swarm, participant name) for a session, or (None, None)."""
        sw = swarms.get(sid)
        if sw is not None and sw.get("enabled"):
            return sw, COORD
        for sw in swarms.values():
            for m in sw["members"].values():
                if m["session"] == sid and not m.get("removed"):
                    return sw, m["name"]
        return None, None

    def _part(sw, name):
        return sw["coordinator"] if name == COORD else sw["members"].get(name)

    def _active_members(sw):
        return [m for m in sw["members"].values() if not m.get("removed")]

    def _groups(sw):
        out = {}
        for m in _active_members(sw):
            for g in m.get("groups") or []:
                out.setdefault(g, []).append(m["name"])
        return out

    def _public_member(m, brief=False):
        row = {k: m.get(k) for k in ("name", "role", "session", "groups", "model", "model_key",
                                     "effort", "status", "branch", "worktree", "removed",
                                     "runs", "started", "finished", "pending", "error",
                                     "last_progress", "worktree_removed")}
        row["stall"] = bool(m.get("status") == "running" and m.get("run_id")
                            and m.get("stall_warned_run") == m["run_id"])
        if m.get("previous_sessions"):
            row["previous_sessions"] = list(m["previous_sessions"])
        if m.get("pending_settings"):
            row["pending_settings"] = dict(m["pending_settings"])
        if not brief:
            row["brief"] = m.get("brief", "")
        if m.get("status") == "recovering" and m.get("assignment"):
            row["recovery"] = {"attempt": m["assignment"]["retries"], "limit": len(RECOVERY_DELAYS)}
        if m.get("status") == "running" and m.get("started"):
            row["elapsed"] = round(time.time() - m["started"], 1)
        return row

    def _roster(sw):
        return [{"name": m["name"], "role": m.get("role", ""), "groups": m.get("groups") or [],
                 "status": m.get("status", "idle"), "model": m.get("model")}
                for m in _active_members(sw)]

    def _publish():
        with lock:
            store.save()
            changed.notify_all()
        try:
            frontend.broadcast("snapshot", frontend.snapshot())
        except Exception:
            pass

    def _busy(sid):
        try:
            return bool(runs.active_for(sid))
        except Exception:
            return False

    def _running_total():
        return sum(p.get("status") == "running" for sw in swarms.values() for p in _all_parts(sw))

    def _running_workers(sw):
        return sum(m.get("status") == "running" for m in sw["members"].values())

    def _running_workers_total():
        return sum(_running_workers(sw) for sw in swarms.values())

    def _starting_workers(sw):
        # A start in flight reserves a worker slot until the ledger returns its ID.
        return sum(m.get("status") == "starting" for m in sw["members"].values())

    # ---- models ----------------------------------------------------------
    def _catalog():
        try:
            service = ctx.get("models")
        except Exception:
            service = None
        if service is None:
            return None
        try:
            return [row for row in (service.catalog().get("items") or []) if row.get("name")]
        except Exception as error:
            log.warning("swarm: model catalog unavailable: %s", error)
            return None

    def _acp():
        """The ACP agents service ({list, bind, binding}) when that plugin runs, else None."""
        try:
            return ctx.get("acp.agents")
        except Exception:
            return None

    def _acp_split(name):
        """"acp:<agent>[:<agent model>]" -> (agent, model) or None for ordinary models."""
        if not isinstance(name, str) or not name.lower().startswith("acp:"):
            return None
        agent, _, model = name[4:].partition(":")
        return agent.strip().lower(), model.strip()

    def _acp_name(value):
        agent, model = _acp_split(value)
        service = _acp()
        if service is None:
            raise ValueError("ACP agents are unavailable: enable the acp-agents plugin")
        known = {row["id"]: row for row in service["list"]()}
        if agent not in known:
            # A bare model ("acp:gemini-4-neon") is the usual slip: point at its agent.
            # Model ids may contain ":" ("provider/model:tag"), so also try the whole remainder.
            wanted = {agent, value.strip()[4:].strip().lower()}
            owners = [key for key, row in known.items()
                      if wanted & {str(m).lower() for m in row.get("models") or ()}]
            owners.sort(key=lambda key: not known[key].get("available"))
            hint = "; did you mean " + " or ".join(
                f"acp:{key}:{next(m for m in known[key]['models'] if str(m).lower() in wanted)}"
                for key in owners) + "?" if owners else ""
            raise ValueError(f"unknown ACP agent {agent!r}; agents: {', '.join(known) or 'none'}{hint} "
                             f"(format: acp:<agent>[:<model>])")
        if not known[agent].get("available"):
            raise ValueError(f"ACP agent {agent!r} is not installed on this machine "
                             f"({known[agent].get('command')})")
        return {"model": f"acp:{agent}" + (f":{model}" if model else ""), "model_key": None}

    def _model(value):
        if value in (None, ""):
            return None
        if not isinstance(value, str):
            raise ValueError("model must be a configured model key or name")
        value = value.strip()
        if _acp_split(value):
            return _acp_name(value)
        rows = _catalog()
        if rows is None:
            raise RuntimeError("model selection is unavailable (no model catalog)")
        pick = lambda row: {"model": row["name"], "model_key": row.get("key")}
        hit = [row for row in rows if row.get("key") and row["key"] == value]
        if len(hit) == 1:
            return pick(hit[0])
        for test in ((lambda row: row["name"] == value),
                     (lambda row: row["name"].lower() == value.lower()),
                     (lambda row: str(row.get("model") or "").lower() == value.lower())):
            hit = [row for row in rows if test(row)]
            if len(hit) == 1:
                return pick(hit[0])
            if len(hit) > 1:
                raise ValueError(f"model {value!r} is ambiguous; use its key: "
                                 + ", ".join(str(r.get("key")) for r in hit))
        raise ValueError(f"unknown model {value!r}; call swarm_models for the configured list")

    def _effort(value):
        if value in (None, ""):
            return None
        if not isinstance(value, str) or not re.fullmatch(r"[a-z]{2,12}", value.strip().lower()):
            raise ValueError("effort must be a reasoning level such as low, medium or high")
        return value.strip().lower()

    def _settings(body):
        """Model/effort changes from a request; a present but empty value resets to default."""
        values = {}
        if "model" in body:
            values.update(_model(body.get("model")) or {"model": None, "model_key": None})
        if "effort" in body:
            values["effort"] = _effort(body.get("effort"))
        if not values:
            raise ValueError("nothing to change: give model and/or effort")
        return values

    def _write_settings(p, values):
        """Keep the native picker and the ACP binding mutually exclusive."""
        sid = p["session"]
        service = _acp()
        target = _acp_split(values.get("model", p.get("model")))
        if target:
            if not service:
                raise ValueError("ACP agents are unavailable: enable the acp-agents plugin")
            agent, model = target
            effort = values.get("effort", p.get("effort") if "model" not in values else None)
            service["bind"](sid, agent=agent, model=model, effort=effort or "")
            sessions.remember_for(sid, model=None, model_key=None, effort=None)
            p.update(model=values.get("model", p.get("model")), model_key=None, effort=effort)
        else:
            if service and _acp_split(p.get("model")):
                service["bind"](sid, agent="")
            sessions.remember_for(sid, **values)
            p.update(values)

    def _sync(p):
        """Mirror the session's own model/effort (it may change in the session itself)."""
        try:
            service = _acp()
            if service:
                binding = service["binding"](p["session"]) or {}
                if binding.get("enabled"):
                    model = binding.get("model")
                    p.update(model="acp:" + binding["agent"] + (":" + model if model else ""),
                             model_key=None, effort=binding.get("effort") or None)
                    return
            elif _acp_split(p.get("model")):
                return  # keep the saved binding if the plugin is temporarily disabled
            state = sessions.state_of(p["session"]) or {}
        except Exception:
            return
        for k in ("model", "model_key", "effort"):
            p[k] = state.get(k)

    def _apply_pending(p):
        """Apply settings queued while the member was running; True when nothing is left."""
        values = p.get("pending_settings")
        if not values:
            return True
        try:
            _write_settings(p, values)
        except (RuntimeError, LookupError):
            return False
        except Exception:
            log.warning("swarm: applying settings for %s failed", p.get("name"), exc_info=True)
        p.pop("pending_settings", None)
        _sync(p)
        return True

    # ---- board -----------------------------------------------------------
    def _targets(sw, author, text):
        names = {m["name"] for m in _active_members(sw)}
        groups = _groups(sw)
        out = []
        for raw in MENTION_RE.findall(text):
            tag = raw.lower()
            if tag == "all":
                out += sorted(names) + [COORD]
            elif tag == COORD:
                out.append(COORD)
            elif tag in names:
                out.append(tag)
            elif tag in groups:
                out += groups[tag]
        return [t for t in dict.fromkeys(out) if t != author]

    def _add_post(sw, author, text, reply_to=None, kind="post", via=None):
        sw["seq"] = sw.get("seq", 0) + 1
        post = {"id": sw["seq"], "author": author, "text": text, "created": time.time(),
                "mentions": _targets(sw, author, text), "kind": kind}
        if reply_to:
            post["reply_to"] = reply_to
        if via:
            post["via"] = via
        sw["posts"].append(post)
        if len(sw["posts"]) > MAX_POSTS:
            del sw["posts"][:len(sw["posts"]) - MAX_POSTS]
        sw["last_activity"] = post["created"]
        return post

    def _pingpong(sw):
        """Detect a closed exchange since the last task, decision or intervention."""
        tail = []
        for post in reversed(sw["posts"]):
            if post["id"] <= sw.get("progress_seq", 0) or post["author"] in (COORD, "user"):
                break
            if post.get("kind") == "post" and post["author"] != "system":
                tail.append(post)
                if len(tail) == PINGPONG_WINDOW:
                    break
        if len(tail) != PINGPONG_WINDOW:
            return None
        authors = {p["author"] for p in tail}
        if len(authors) in (2, 3) and all(p["mentions"] for p in tail):
            targets = {name for p in tail for name in p["mentions"]}
            if targets == authors:
                return sorted(authors)
        return None

    def _resume(sw):
        sw["wakes"] = 0
        sw.pop("paused", None)
        sw["escalated_pairs"].clear()
        sw["progress_seq"] = sw["seq"]

    def _pause(sw, reason):
        if sw.get("paused"):
            return
        sw["paused"] = reason
        note = _add_post(sw, "system", f"@coordinator Swarm paused: {reason}. Automatic member "
                         "wake-ups are held until you (or the user) post to the board.", kind="system")
        _queue(sw, COORD, note["id"])

    def _queue(sw, name, post_id):
        p = _part(sw, name)
        if p is None or p.get("removed"):
            return
        if not p.get("pending"):
            p["pending_from"] = post_id
        p["pending"] = max(p.get("pending") or 0, post_id)

    def _steer_coord(sw, p):
        """Hand new mentions to the running coordinator turn via ga-steer.

        Instead of queueing a whole new turn behind a long one, the mentions are
        injected at the next step boundary. ``steering`` remembers the range so it
        can be put back in the queue if the run ends before applying it."""
        rid = p.get("run_id")
        if not rid or p.get("steering") or not p.get("pending"):
            return False
        through = p["pending"]
        item = {"id": uuid.uuid4().hex, "text": _wake_text(sw, p["name"], through), "raw": True}
        try:
            ok = runs.push(rid, "steer", item)
        except Exception:
            ok = False
        if not ok:
            return False
        p["steering"] = {"id": item["id"], "from": p.get("pending_from"), "through": through}
        p["pending"] = 0
        p.pop("pending_from", None)
        return True

    def _unsteer(p):
        """Requeue a steer that was never applied (run ended or item unused)."""
        st = p.pop("steering", None)
        if not st:
            return False
        if st.get("from") and (not p.get("pending") or st["from"] < (p.get("pending_from") or st["from"])):
            p["pending_from"] = st["from"]
        p["pending"] = max(p.get("pending") or 0, st["through"])
        return True

    def _deliver(sw, post):
        author = post["author"]
        cooled = sw["escalated_pairs"]
        if author in (COORD, "user"):
            _resume(sw)
        elif author != "system":
            loop = _pingpong(sw)
            if loop and loop not in cooled:
                cooled.append(loop)
                people = ", ".join("@" + n for n in loop)
                _notify(sw, [COORD], f"@coordinator Please resolve the repeated exchange between {people}. "
                        "Their mutual wake-ups are on hold until you or the user post.")
        # Retain mentions in history for explicit reads, but only enqueue permitted edges.
        woken = []
        for name in post["mentions"]:
            if any(author in group and name in group for group in cooled):
                continue
            _queue(sw, name, post["id"])
            woken.append(name)
        return woken

    def _wake_text(sw, name, upto):
        p = _part(sw, name)
        # Reading the board or posting a progress report can advance the read cursor
        # while this participant is busy. Use the queued range for wake delivery.
        first = p.get("pending_from") or min((p.get("cursor") or 0) + 1, upto)
        mentioned = [x for x in sw["posts"] if first <= x["id"] <= upto and name in x["mentions"]]
        # A long turn can pile up many mentions. Quote all user posts first, then
        # fill the remaining slots with the newest ones, and say what was left out.
        keep = {x["id"] for x in mentioned if x["author"] == "user"}
        for x in reversed(mentioned):
            if len(keep) >= WAKE_QUOTE_MAX:
                break
            keep.add(x["id"])
        posts = [x for x in mentioned if x["id"] in keep]
        lines = []
        for x in posts:
            body = x["text"] if len(x["text"]) <= 1500 else x["text"][:1500] + " ..."
            re_ = f" (re #{x['reply_to']})" if x.get("reply_to") else ""
            lines.append(f"#{x['id']} @{x['author']}{re_}: {body}")
        if not posts:
            head = "[Swarm] The board has news for you."
        elif len(mentioned) > len(posts):
            head = (f"[Swarm] You were mentioned in {len(mentioned)} board posts "
                    f"(#{mentioned[0]['id']}-#{mentioned[-1]['id']}). {len(mentioned) - len(posts)} "
                    f"older ones are omitted below: call board_read(since={mentioned[0]['id'] - 1}) "
                    "and handle them together in one pass.")
        else:
            head = "[Swarm] You were mentioned on the board."
        member = _part(sw, name)
        if member.get("previous_sessions") and not member.get("runs"):
            context = _context(sw, name)
            head += "\nFresh session. Handoff: " + (member.get("handoff") or "(none)")
            head += "\nPins: " + json.dumps(context["pins"], ensure_ascii=False)
            head += "\nRelated tasks: " + json.dumps(context["my_tasks"], ensure_ascii=False)
        if any(x.get("task_event") for x in mentioned):
            return (head + "\n" + "\n".join(lines) +
                    "\nCheck task_list and board_pins. Use task_claim before starting ready work, "
                    "task_update with evidence for in_review, or task_review for independent review. "
                    "End your turn after synchronizing. Do not duplicate another owner's work.")
        return (head + "\n" + "\n".join(lines) +
                "\nCatch up with board_read if needed, do your part, then board_post the result "
                "(pass reply_to=<post id> to keep it in that thread; mention only who must act) and end your turn.")

    def _discard_assignment(p):
        p.pop("assignment", None)
        if p.get("status") == "recovering":
            p["status"] = "idle"

    def _retry(sw, p, *, new_request):
        job = p["assignment"]
        count = job["retries"]
        if count >= len(RECOVERY_DELAYS):
            _discard_assignment(p)
            p["status"] = "error"
            note = _add_post(sw, "system", f"{p['name']} could not resume the assignment from "
                             f"board post #{job['through']} after {count} recovery attempts. "
                             "Automatic recovery has stopped for this assignment.", kind="system")
            if p is sw["coordinator"]:
                # The failure notice itself must not trigger another quiet-board wake.
                sw["idle_seq"] = note["id"]
            return
        # An ambiguous submit must reuse its key. A known terminal run needs a new one.
        if new_request:
            job["request_id"] = uuid.uuid4().hex
        job.update(retries=count + 1, retry_at=time.time() + RECOVERY_DELAYS[count])
        p["status"] = "recovering"

    def _settle(sw, p, record):
        status = record.get("status") or "done"
        error = record.get("error") or ""
        _unsteer(p)  # mentions steered into this run but never applied go back in the queue
        p.update(status="idle", run_id=None, finished=time.time(), last_status=status, error=error[:300])
        # Retry only explicit worker/model failures from a tracked board wake. A
        # cancelled run or an unrelated execution error must not restart the work.
        retryable = status == "interrupted" or (status == "error" and (
            error in WORKER_CRASH_ERRORS or error == EMPTY_REPLY or error.startswith(LLM_FAILED)))
        if retryable and p.get("assignment") and sw.get("enabled") and not p.get("removed"):
            _retry(sw, p, new_request=True)
        else:
            _discard_assignment(p)
        if p.get("pending_settings"):
            _apply_pending(p)
        else:
            _sync(p)
        sw["last_activity"] = time.time()

    def _reconcile():
        # Hooks handle normal finishes. The run ledger also covers a host crash,
        # plugin reload, or a finish event missed between subscription and startup.
        dirty = False
        with lock:
            if stop.is_set():
                return
            active = [(sid, p["name"], p["run_id"]) for sid, sw in swarms.items()
                      for p in _all_parts(sw) if p.get("status") == "running" and p.get("run_id")]
        for sid, name, rid in active:
            try:
                record = runs.get(rid)
            except ValueError as error:
                # A deleted run is not evidence of a worker crash.
                record = {"status": "error", "error": str(error)}
            except Exception:
                log.warning("swarm: cannot reconcile run %s", rid, exc_info=True)
                continue
            with lock:
                sw = swarms.get(sid)
                p = sw and _part(sw, name)
                if stop.is_set() or not p or p.get("run_id") != rid or p.get("status") != "running":
                    continue  # A finish hook may have settled it during the lookup.
                if record.get("status") == "cancelling":
                    if p.get("assignment"):
                        _discard_assignment(p)
                        dirty = True
                elif record.get("status") != "running":
                    _settle(sw, p, record)
                    dirty = True
        if dirty:
            _publish()

    def _reserve(sw, p):
        job = p.get("assignment")
        if job is None:
            through = p["pending"]
            job = p["assignment"] = {"through": through, "text": _wake_text(sw, p["name"], through),
                                     "request_id": uuid.uuid4().hex, "retries": 0}
            p["pending"] = 0  # subsequent mentions have their own queue
            p.pop("pending_from", None)
        # Write intent before crossing into the run service. If the host dies
        # before recording the returned ID, resubmission finds that same run.
        p["status"] = "starting"
        store.save()
        if store.persistence_error:
            p["status"] = "idle"
            return None
        return job

    def _dispatch(sw, p, job):
        text = job["text"]
        if job["retries"]:
            text = ("[Swarm] Resume your interrupted assignment in this same session and workspace. "
                    "Check your conversation, board posts and existing work first. Continue from the "
                    "last confirmed step without repeating completed actions or sending the same "
                    "assignment twice. If this assignment is already fulfilled, end this turn.\n\n" + text)
        try:
            _apply_pending(p)
            _sync(p)
            record = runs.start(text, session_id=p["session"], source=SOURCE,
                                timeout=settings["turn_timeout"], request_id=job["request_id"])
        except Exception as error:
            # A concurrent private turn can win the race with active_for().
            busy = _busy(p["session"])
            with lock:
                p["status"] = "idle"
                if not busy and p.get("assignment") is job:
                    p["error"] = str(error)[:300]
                    log.warning("swarm: wake of %s failed: %s", p.get("name"), error)
                    _retry(sw, p, new_request=False)
            return

        with lock:
            cancelled = p.get("assignment") is not job
            p.update(status="running", run_id=record["id"], last_progress=time.time(),
                     started=record.get("created") or time.time(),
                     finished=None, error="")
            p["runs"] = (p.get("runs") or 0) + 1
            if p is not sw["coordinator"]:
                sw["wakes"] = sw.get("wakes", 0) + 1
            # A synchronous failure may already have fired run.finished.
            if record.get("status") == "cancelling":
                _discard_assignment(p)
            elif record.get("status", "running") != "running":
                _settle(sw, p, record)
        # Removed or cancelled during start. Keep tracking until finished.
        if cancelled and record.get("status", "running") == "running":
            try:
                runs.cancel(record["id"])
            except Exception:
                log.warning("swarm: cannot cancel late start %s", record["id"], exc_info=True)

    def _pump():
        """Start queued wake-ups and due recoveries within the existing limits."""
        dirty = False
        with lock:
            candidates = [(sw, p) for sw in swarms.values() if sw.get("enabled")
                          for p in [sw["coordinator"], *_active_members(sw)]
                          if p.get("pending") or p.get("assignment")]
        for sw, p in candidates:
            with lock:
                if stop.is_set():
                    return
                if not sw.get("enabled") or sw.get("awaiting_user") or p.get("removed"):
                    continue
                if p.get("status") == "running":
                    if p is sw["coordinator"] and _steer_coord(sw, p):
                        dirty = True
                    continue
                job = p.get("assignment")
                if p.get("status") == "starting" or not (p.get("pending") or job):
                    continue
                if job and job.get("retry_at", 0) > time.time():
                    continue
                if p is not sw["coordinator"]:
                    starting = _starting_workers(sw)
                    if sw.get("paused") or _running_workers(sw) + starting >= settings["max_concurrent"]:
                        continue
                    reserved = sum(_starting_workers(s) for s in swarms.values())
                    if _running_workers_total() + reserved >= settings["global_max"]:
                        continue
                    if sw.get("wakes", 0) >= settings["max_auto_wakes"]:
                        _pause(sw, f"{settings['max_auto_wakes']} automatic wake-ups without "
                                   "coordinator or user input")
                        dirty = True
                        continue
                    if sw.get("wakes", 0) + starting >= settings["max_auto_wakes"]:
                        continue
                if _busy(p["session"]):
                    continue
                job = _reserve(sw, p)
            if job is not None:
                _dispatch(sw, p, job)
                dirty = True
        if dirty:
            _publish()

    def _warn_stalled(sw, members, now):
        warned = False
        for m in members:
            run_id = m.get("run_id")
            if m.get("status") != "running" or not run_id or m.get("stall_warned_run") == run_id:
                continue
            started = m.get("started") or now
            if now - (m.get("last_progress") or started) <= settings["stall_warn"]:
                continue
            m["stall_warned_run"] = run_id
            owned = [t["id"] for t in sw["tasks"].values() if t["owner"] == m["name"]
                     and t["status"] not in ("done", "cancelled")]
            _notify(sw, [COORD], f"@coordinator Possible stall: @{m['name']} running for {int(now - started)}s, "
                    f"tasks: {', '.join(owned) or 'none'}. Check progress, cancel or reassign if needed.")
            warned = True
        return warned

    def _monitor():
        """Idle monitor: once nothing is running or queued, wake the coordinator once per
        board state so it can review, re-plan or hand the results to the user."""
        while not stop.wait(2.0):
            try:
                _reconcile()
                wake = False
                with lock:
                    now = time.time()
                    for sid, sw in swarms.items():
                        if not sw.get("enabled"):
                            continue
                        members = _active_members(sw)
                        if _warn_stalled(sw, members, now):
                            wake = True
                        if sw.get("awaiting_user") or not members:
                            continue
                        parts = [sw["coordinator"]] + members
                        if any(p.get("status") == "running" or p.get("pending") or p.get("assignment") for p in parts):
                            continue
                        if any(_busy(p["session"]) for p in parts):
                            continue
                        if sw.get("idle_seq") == sw.get("seq", 0):
                            continue
                        if now - (sw.get("last_activity") or 0) < settings["idle_wake"]:
                            continue
                        note = _add_post(sw, "system", "@coordinator The board is quiet: no member is "
                                         "running and nobody is waiting on a mention. Review the "
                                         "results, assign the next step, or call swarm_await_user for user input.", kind="system")
                        sw["idle_seq"] = sw["seq"]
                        _queue(sw, COORD, note["id"])
                        wake = True
                if wake:
                    _publish()
                _pump()
            except Exception:
                log.warning("swarm: monitor failed", exc_info=True)

    # ---- operations ------------------------------------------------------
    def _swarm_of(sid, coordinator=False):
        with lock:
            sw, name = _locate(sid)
        if sw is None or not sw.get("enabled"):
            raise RuntimeError("this session is not part of an active swarm")
        if coordinator and name != COORD:
            raise RuntimeError("only the coordinator can do this")
        return sw, name

    # ---- shared tasks and decisions (mutations run under lock) -------------
    def _notify(sw, recipients, text, *, task=False):
        # Never expand @mentions from a task title, evidence or review note.
        targets = list(dict.fromkeys(n for n in recipients if _part(sw, n) and not _part(sw, n).get("removed")))
        note = _add_post(sw, "system", text, kind="system")
        note["mentions"] = targets
        if task:
            note["task_event"] = True
        for target in targets:
            _queue(sw, target, note["id"])

    def _target(sw, body, key):
        name = _text(body, key, required=False, limit=33).lower().removeprefix("@")
        if not name:
            return None
        if key == "assignee" and name in _groups(sw):
            return name
        m = _part(sw, name)
        if not m or m.get("removed"):
            raise ValueError(f"unknown {key} @{name}")
        return name

    def _eligible(sw, task, name):
        if name == COORD:
            return True
        target = task["assignee"]
        return task["reviewer"] != name and (not target or target == name or target in (
            _part(sw, name).get("groups") or []))

    def _blockers(sw, task):
        return [k for k in task["depends_on"] if sw["tasks"][k]["status"] != "done"]

    def _announce_ready(sw, tasks):
        groups = _groups(sw)
        targets, lines = [], []
        for task in tasks:
            target = task["assignee"]
            if target in groups:
                names = [n for n in groups[target] if _eligible(sw, task, n)]
                # Prefer an idle participant, also spreading a batch of newly ready tasks.
                def priority(n):
                    m = _part(sw, n)
                    busy = m.get("status") in ("starting", "running", "recovering") or _busy(m["session"])
                    return bool(busy), bool(m.get("pending") or n in targets)
                target = min(names, key=priority, default=None)
            if target and _part(sw, target) and not _part(sw, target).get("removed"):
                targets.append(target)
            else:
                target = None
            lines.append(task["id"] + (f" @{target}" if target else ""))
        if tasks:
            _notify(sw, targets, "Ready: " + ", ".join(lines) + ". Use task_list then task_claim before working.",
                    task=True)

    def _unlock(sw):
        ready = []
        for task in sw["tasks"].values():
            if task["status"] == "open" and not _blockers(sw, task):
                task.update(status="ready", updated=time.time())
                ready.append(task)
        _announce_ready(sw, ready)

    def _create_task(sw, name, body):
        seq = sw["task_seq"] + 1
        key = f"T{seq}"
        deps = body.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError("depends_on must be a list of task IDs")
        deps = list(dict.fromkeys(d.strip().upper() for d in deps))
        # Edges are immutable and can only point to existing tasks. Check the reachable
        # subgraph too, in case a restored board already has a dangling edge or cycle.
        visiting, visited = {key}, set()
        stack = [(d, False) for d in deps]
        while stack:
            dep, leaving = stack.pop()
            if leaving:
                visiting.remove(dep)
                visited.add(dep)
            elif dep in visiting:
                raise ValueError(f"dependency cycle at {dep}")
            elif dep not in sw["tasks"]:
                raise ValueError(f"unknown dependency {dep}")
            elif dep not in visited:
                visiting.add(dep)
                stack.append((dep, True))
                stack.extend((d, False) for d in sw["tasks"][dep]["depends_on"])
        now = time.time()
        task = {"id": key, "title": _text(body, "title", limit=200),
                "description": _text(body, "description", False, 4000),
                "acceptance": _text(body, "acceptance", False, 2000),
                "assignee": _target(sw, body, "assignee"), "reviewer": _target(sw, body, "reviewer"),
                "depends_on": deps, "owner": None, "deliverable": "", "evidence": "", "note": "",
                "review_note": "", "review_rounds": 0, "created_by": name, "created": now, "updated": now}
        if task["assignee"] and task["assignee"] == task["reviewer"] != COORD:
            raise ValueError("assignee cannot be their own reviewer")
        task["status"] = "open" if _blockers(sw, task) else "ready"
        sw["task_seq"] = seq
        sw["tasks"][key] = task
        if task["status"] == "ready" and task["assignee"]:
            _announce_ready(sw, [task])
        return task

    def _claim_task(sw, task, name):
        blockers = _blockers(sw, task)
        if blockers:
            raise RuntimeError("blocked by " + ", ".join(blockers))
        if task["status"] != "ready":
            raise RuntimeError(f"{task['id']} conflict: {task['status']}, owner={task['owner']}")
        if not _eligible(sw, task, name):
            raise RuntimeError("not eligible: check assignee/group and independent reviewer")
        task.update(owner=name, status="claimed")

    def _update_task(sw, task, name, body):
        if name not in (COORD, task["owner"]):
            raise RuntimeError("only the owner or coordinator may update this task")
        old = task["status"]
        if old in ("done", "cancelled"):
            raise RuntimeError(f"task already {old}")
        # Validate the complete candidate before committing any changes.
        updated = task.copy()
        for key in ("deliverable", "evidence", "note", "acceptance"):
            if key in body:
                updated[key] = _text(body, key, False, 2000)
        for key in ("reviewer", "assignee"):
            if key in body:
                updated[key] = _target(sw, body, key)
        reviewer = updated["reviewer"]
        if reviewer and reviewer != COORD and reviewer in (task["owner"], updated["assignee"]):
            raise ValueError("owner or assignee cannot be their own reviewer")
        status = body.get("status", old)
        if status == "done":
            if name != COORD or reviewer or task["reviewer"]:
                raise RuntimeError("submit in_review with evidence and use task_review to mark done")
            if _blockers(sw, task):
                raise RuntimeError("blocked by " + ", ".join(_blockers(sw, task)))
        elif status != old and status != "cancelled":
            transitions = {"claimed": ("in_review", "blocked"), "blocked": ("claimed", "in_review"),
                           "in_review": ("blocked",)}
            if status not in transitions.get(old, ()):
                raise ValueError(f"invalid transition {old} -> {status}; use task_claim or task_review")
        if status == "in_review" and not (updated["deliverable"] or updated["evidence"]):
            raise ValueError("in_review requires a deliverable or evidence")
        reassigned = updated["assignee"] != task["assignee"]
        review_changed = reviewer != task["reviewer"]
        task.update(updated, status=status)
        key = task["id"]
        if status == "in_review" and (old != status or review_changed):
            target = reviewer or COORD
            _notify(sw, [target], f"@{target} {key} is in review. Check evidence and use task_review.", task=True)
        elif status == "blocked" and old != status:
            _notify(sw, [COORD], f"@coordinator {key} blocked by @{name}: {task['note'][:500]}", task=True)
        elif status == "done":
            _unlock(sw)
        elif status == "ready" and reassigned and task["assignee"]:
            _announce_ready(sw, [task])

    def _review_task(sw, task, name, body):
        if name == task["owner"] and name != COORD:
            raise RuntimeError("owner cannot self-review")
        if name not in (COORD, task["reviewer"]):
            raise RuntimeError("only the reviewer or coordinator may review")
        if task["status"] != "in_review":
            raise RuntimeError("task must be in_review")
        decision = _text(body, "decision")
        if decision not in ("approve", "request_changes"):
            raise ValueError("decision must be approve or request_changes")
        note = _text(body, "note", decision == "request_changes", 2000)
        task["review_note"] = note
        if decision == "approve":
            task["status"] = "done"
            _unlock(sw)
            return
        task["status"] = "claimed"
        task["review_rounds"] += 1
        owner = task["owner"]
        targets = [owner]
        text = f"@{owner} {task['id']} changes requested (round {task['review_rounds']}): {note[:500]}"
        if task["review_rounds"] >= 3:
            targets.append(COORD)
            text += " @coordinator please arbitrate repeated changes."
        _notify(sw, targets, text, task=True)

    def tasks(body, call=None):
        op = body["op"]
        with lock:
            sw, name = _swarm_of(_sid(body))
            if op == "task_list":
                filters = {k: _text(body, k, False).lower().removeprefix("@")
                           for k in ("status", "owner", "assignee")}
                return {"tasks": [t.copy() for t in sw["tasks"].values()
                                  if all(not v or t[k] == v for k, v in filters.items())]}
            if op == "task_create":
                task = _create_task(sw, name, body)
            else:
                key = _text(body, "id" if "id" in body else "task_id").upper()
                task = sw["tasks"].get(key)
                if not task:
                    raise ValueError(f"unknown task {key}")
                if op == "task_claim":
                    _claim_task(sw, task, name)
                elif op == "task_update":
                    _update_task(sw, task, name, body)
                else:
                    _review_task(sw, task, name, body)
            task["updated"] = _part(sw, name)["last_progress"] = time.time()
            sw["progress_seq"] = sw["seq"]
            result = task.copy()
        _publish()
        _pump()
        return {"task": result}

    def pins(body, call=None):
        with lock:
            sw, _ = _swarm_of(_sid(body))
            return {"pins": list(sw["pins"].values())}

    def pin(body, call=None, *, user=False):
        key = _text(body, "key", limit=32).lower()
        if not NAME_RE.fullmatch(key):
            raise ValueError("invalid pin key; use a short slug such as api-contract")
        action = body.get("action", "set")
        with lock:
            sw, name = _swarm_of(_sid(body))
            author = "user" if user else name
            items = sw["pins"]
            if action == "delete":
                if key not in items:
                    raise ValueError("unknown pin")
                if not user and name not in (COORD, items[key]["author"]):
                    raise RuntimeError("only the author or coordinator may delete a pin")
                del items[key]
                result = {"deleted": key}
            elif action == "set":
                if key not in items and len(items) >= 30:
                    raise ValueError("maximum 30 pins")
                items[key] = {"key": key, "title": _text(body, "title", False, 200) or key,
                              "content": _text(body, "content", limit=2000), "author": author,
                              "updated": time.time()}
                result = {"pin": items[key]}
            else:
                raise ValueError("action must be set or delete")
            if not user:
                _part(sw, name)["last_progress"] = time.time()
            sw["progress_seq"] = sw["seq"]
        _publish()
        return result

    def _context(sw, name):
        counts, mine = {}, []
        for t in sw["tasks"].values():
            status = t["status"]
            counts[status] = counts.get(status, 0) + 1
            if (t["owner"] == name or (status == "in_review" and (t["reviewer"] or COORD) == name)
                    or (status == "ready" and _eligible(sw, t, name))):
                mine.append({k: t[k] for k in ("id", "title", "status", "owner", "assignee", "reviewer")})
        return {"pins": [{**p, "content": p["content"][:300]} for p in sw["pins"].values()],
                "my_tasks": mine, "task_counts": counts}

    def role(body, call=None):
        sid = _sid(body)
        with lock:
            sw, name = _locate(sid)
            if sw is None:
                return {"role": "none"}
            if name == COORD:
                return {"role": "coordinator", "name": COORD, "awaiting_user": bool(sw.get("awaiting_user")),
                        "paused": sw.get("paused"), "members": _roster(sw), **_context(sw, name)}
            m = sw["members"][name]
            return {"role": "member", "name": name, "member_role": m.get("role", ""),
                    "brief": m.get("brief", ""), "groups": m.get("groups") or [],
                    "handoff": m.get("handoff", ""),
                    "members": _roster(sw), **_context(sw, name)}

    def post(body, call=None):
        sw, name = _swarm_of(_sid(body))
        text = _text(body, "text")
        reply_to = body.get("reply_to")
        reply_to = reply_to if isinstance(reply_to, int) and reply_to > 0 else None
        via = None
        if call is not None and getattr(call, "run_id", None):
            try:
                via = (runs.get(call.run_id) or {}).get("source")
            except Exception:
                via = None
        with lock:
            p = _part(sw, name)
            prev_cursor = p.get("cursor") or 0
            unread = sum(x["author"] != name and x["id"] > prev_cursor for x in sw["posts"])
            item = _add_post(sw, name, text, reply_to, via=via if via and via != SOURCE else None)
            if not unread:
                p["cursor"] = item["id"]
            p["last_progress"] = item["created"]
            woken = _deliver(sw, item)
        _publish()
        _pump()
        result = {"post": item, "woken": woken, "unread_before": unread}
        if unread:
            result["unread_since"] = prev_cursor
        return result

    def _unread(sw, name, since, limit):
        p = _part(sw, name)
        cursor = p.get("cursor") or 0 if since is None else since
        items = [x for x in sw["posts"] if x["id"] > cursor][:limit]
        return items

    def read(body, call=None):
        sw, name = _swarm_of(_sid(body))
        since = body.get("since") if isinstance(body.get("since"), int) else None
        limit = body.get("limit") if isinstance(body.get("limit"), int) else 30
        limit = max(1, min(100, limit))
        with lock:
            items = _unread(sw, name, since, limit)
            p = _part(sw, name)
            if items and items[-1]["id"] > (p.get("cursor") or 0):
                p["cursor"] = items[-1]["id"]
                store.save()
            more = sum(x["id"] > (items[-1]["id"] if items else (p.get("cursor") or 0)) for x in sw["posts"])
        return {"posts": items, "more": more, "cursor": p.get("cursor") or 0}

    def wait(body, call=None):
        sw, name = _swarm_of(_sid(body))
        if name == COORD:
            raise RuntimeError("board_wait is for members only; end your turn and let @coordinator wake you")
        try:
            timeout = max(10, min(900, int(body.get("timeout") or 300)))
        except (TypeError, ValueError):
            timeout = 300
        any_post = bool(body.get("any"))
        end = time.time() + timeout
        with lock:
            p = _part(sw, name)
            while True:
                start = p.get("cursor") or 0
                if not any_post:
                    # A wake or a previous mention-only wait may have delivered
                    # mentions beyond the first unread ordinary post.
                    start = max(start, p.get("mention_cursor", 0), (p.get("assignment") or {}).get("through", 0))
                fresh = [x for x in sw["posts"] if x["id"] > start
                         and (any_post or name in x["mentions"])]
                if fresh:
                    break
                if sw.get("awaiting_user") or not sw.get("enabled") or stop.is_set() or (call is not None and call.cancelled.is_set()):
                    break
                left = end - time.time()
                if left <= 0:
                    break
                changed.wait(min(left, 1.0))
            if fresh:
                last = fresh[-1]["id"]
                mentioned = max((x["id"] for x in fresh if name in x["mentions"]), default=0)
                if mentioned and (p.get("pending") or 0) <= mentioned:
                    p["pending"] = 0
                    p.pop("pending_from", None)
                if any_post or all(x["author"] == name or name in x["mentions"] for x in sw["posts"]
                                   if (p.get("cursor") or 0) < x["id"] < last):
                    p["cursor"] = last
                else:
                    p["mention_cursor"] = last
                store.save()
            awaiting = bool(sw.get("awaiting_user"))
        return {"posts": fresh, "timed_out": not fresh and time.time() >= end, "awaiting_user": awaiting}

    def members(body, call=None):
        sw, _ = _swarm_of(_sid(body))
        with lock:
            for p in _all_parts(sw):
                _sync(p)
            return {"coordinator": _public_member(sw["coordinator"], brief=True),
                    "members": [_public_member(m) for m in _active_members(sw)],
                    "groups": _groups(sw), "paused": sw.get("paused")}

    pending_add = {}  # coordinator session -> reserved member name -> groups

    def add(body, call=None):
        sw, _ = _swarm_of(_sid(body), coordinator=True)
        name = _text(body, "name", limit=32).lower()
        if not NAME_RE.match(name) or name in RESERVED:
            raise ValueError("name must be a short handle (a-z, digits, - _), not a reserved word")
        role_title = _text(body, "role", limit=200)
        brief = _text(body, "brief", required=False, limit=8000)
        groups = body.get("groups") or []
        if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
            raise ValueError("groups must be a list of names")
        groups = list(dict.fromkeys(g.strip().lower().lstrip("@") for g in groups if g.strip()))
        for g in groups:
            if not NAME_RE.match(g) or g in RESERVED:
                raise ValueError(f"invalid group name {g!r}")
        model, effort = _model(body.get("model")), _effort(body.get("effort"))
        coord = sw["coordinator"]["session"]
        with lock:
            # Reserve both sides of the member/group namespace during slow I/O.
            in_flight = pending_add.setdefault(coord, {})
            names = {m["name"] for m in _active_members(sw)} | in_flight.keys()
            if name in names:
                raise ValueError(f"member @{name} already exists")
            group_names = set(_groups(sw)).union(*in_flight.values())
            clash = [g for g in groups if g in names or g == name]
            if name in group_names:
                clash.append(name)
            if clash:
                raise ValueError(f"name/group clash: {', '.join(clash)}")
            in_flight[name] = groups
        tree = None
        try:
            workspace = (sessions.get(coord, light=True) or {}).get("workspace") or None
            if body.get("worktree"):
                if not workspace:
                    raise ValueError("worktree needs the coordinator session to have a workspace")
                key = f"{coord[:8]}-{name}-{uuid.uuid4().hex[:4]}"
                tree = _add_worktree(workspace, store.path.parent / "swarm-worktrees", key,
                                     f"swarm/{key}")
            child = sessions.create(parent_id=coord, title=f"@{name} \u00b7 {role_title}"[:120],
                                    workspace=tree[0] if tree else workspace)
            member = {"name": name, "role": role_title, "brief": brief, "groups": groups,
                      "session": child["id"], "created": time.time(), "status": "idle", "runs": 0,
                      "cursor": 0, "pending": 0}
            if tree:
                member.update(worktree=tree[4], workdir=tree[0], branch=tree[1], repo=tree[2], base=tree[3])
            values = {}
            if model:
                values.update(model)
            if effort:
                values["effort"] = effort
            if values:
                try:
                    _write_settings(member, values)
                except LookupError:
                    if not _acp_split(values.get("model")):
                        raise
                    member["pending_settings"] = values
            with lock:
                if not sw.get("enabled") or swarms.get(coord) is not sw:
                    raise ValueError("swarm disabled during member creation")
                sw["members"][name] = member
                _add_post(sw, "system", f"@{name} joined as {role_title}"
                          + (f" (groups: {', '.join('@' + g for g in groups)})" if groups else ""), kind="system")
        except Exception:
            if tree:
                try:
                    _git(tree[2], "worktree", "remove", "--force", tree[4], timeout=120)
                    _git(tree[2], "branch", "-D", tree[1])
                except Exception:
                    log.warning("swarm: could not clean up worktree %s", tree[0], exc_info=True)
            raise
        finally:
            with lock:
                del in_flight[name]
                if not in_flight:
                    del pending_add[coord]
        _publish()
        return {"member": _public_member(member)}

    def respawn(body, call=None):
        sid = _sid(body)
        name = _text(body, "name").lower().lstrip("@")
        handoff = _text(body, "handoff", False, 4000)
        with lock:
            sw, _ = _swarm_of(sid, coordinator=True)
            old = sw["members"].get(name)
            if not old or old.get("removed"):
                raise ValueError("unknown or removed member")
            previous = old["session"]
            if old.get("status") in ("running", "starting") or _busy(previous):
                raise RuntimeError("member is busy: wait for the current turn to finish or cancel it first")
            # Stage a replacement without mutating the live roster or its pending assignment.
            fresh = {k: old[k] for k in ("name", "role", "groups", "brief", "created", "worktree", "workdir",
                                         "branch", "repo", "base", "worktree_removed", "model", "model_key", "effort")
                     if k in old}
            if "brief" in body:
                fresh["brief"] = _text(body, "brief", False, 8000)
            fresh["session"] = previous
            _sync(fresh)
            meta = sessions.get(previous, light=True) or {}
            title = meta.get("title") or f"@{name} \u00b7 {old['role']}"[:120]
            workspace = old.get("workdir") or meta.get("workspace") or None
            try:
                child = sessions.create(parent_id=sid, title=title, workspace=workspace)
                fresh.update(session=child["id"], runs=0, status="idle", pending=0,
                             previous_sessions=[*old.get("previous_sessions", []), previous])
                values = {k: fresh.get(k) for k in ("model", "model_key", "effort")}
                values.update(old.get("pending_settings") or {})
                _write_settings(fresh, values)
            except Exception as exc:
                raise RuntimeError(f"could not respawn @{name}: {exc}") from exc
            if handoff:
                fresh["handoff"] = handoff
            sw["members"][name] = fresh
            _add_post(sw, "system", f"@{name} respawned in a fresh session" +
                      (f". Handoff: {handoff[:200]}" if handoff else ""), kind="system")
            fresh["cursor"] = sw["seq"]
        _publish()
        return {"member": _public_member(fresh)}

    def templates(body, call=None):
        if call is not None or body.get("session_id"):
            _swarm_of(_sid(body), coordinator=True)
        return {"templates": TEAM_TEMPLATES}

    def apply_template(body, call=None):
        sid = _sid(body)
        sw, _ = _swarm_of(sid, coordinator=True)
        template = next((t for t in TEAM_TEMPLATES if t["id"] == body.get("template")), None)
        if not template:
            raise ValueError("unknown team template")
        for key in ("worktree", "skip_existing"):
            if key in body and not isinstance(body[key], bool):
                raise ValueError(f"{key} must be a boolean")
        choices = body.get("models", {})
        if not isinstance(choices, dict):
            raise ValueError("models must map member names or roles to model specs")
        key = "playbook-" + template["id"]
        plan, skipped, warnings = [], [], []
        with lock:
            if key not in sw["pins"] and len(sw["pins"]) >= 30:
                raise ValueError("maximum 30 pins")
            existing = {m["name"] for m in _active_members(sw)}
        for seat in template["members"]:
            name = seat["name"]
            if name in existing:
                if not body.get("skip_existing", True):
                    raise ValueError(f"member @{name} already exists")
                skipped.append(name)
                continue
            model = choices.get(name, choices.get(seat["role"]))
            _model(model)  # reject bad overrides before creating any sessions
            plan.append({**seat, "session_id": sid, "model": model, "worktree": body.get("worktree", seat["worktree"])})
        if any(p["worktree"] for p in plan):
            workspace = (sessions.get(sid, light=True) or {}).get("workspace")
            try:
                if not workspace:
                    raise ValueError("missing workspace")
                _git(workspace, "rev-parse", "--show-toplevel")
                _git(workspace, "rev-parse", "HEAD")
            except (OSError, RuntimeError, ValueError):
                warnings.append("No Git workspace with a commit. Using shared workspace without worktrees.")
                for p in plan:
                    p["worktree"] = False
        added = [add(p)["member"]["name"] for p in plan]
        pin({"session_id": sid, "key": key, "title": template["name"],
             "content": "\n".join([template["workflow"], *template["pins"]])})
        with lock:
            text = f"{template['name']}. Added: {', '.join(added) or 'none'}. Skipped: {', '.join(skipped) or 'none'}."
            _add_post(sw, "system", " ".join([text, *warnings]), kind="system")
        _publish()
        return {"added": added, "skipped": skipped, "warnings": warnings}

    def worktrees(body, call=None):
        with lock:
            sw, _ = _swarm_of(_sid(body), coordinator=True)
            trees = [m.copy() for m in sw["members"].values() if m.get("worktree")]
        rows = []
        for m in trees:
            row = {k: m.get(k) for k in ("name", "branch", "worktree")}
            row.update(removed=bool(m.get("removed")), worktree_removed=bool(m.get("worktree_removed")),
                       dirty=None, ahead_commits=None)
            try:
                ref = f"{m['base']}..refs/heads/{m['branch']}"
                row["ahead_commits"] = int(_git(m["repo"], "rev-list", "--count", ref))
                if not row["worktree_removed"]:
                    row["dirty"] = bool(_git(m["worktree"], "status", "--porcelain"))
            except Exception as error:
                row["error"] = str(error)
            rows.append(row)
        return {"worktrees": rows}

    def remove(body, call=None):
        sw, _ = _swarm_of(_sid(body), coordinator=True)
        return _remove(sw, body)

    pending_cleanup = set()  # Reserve under lock while Git works outside it.

    def _remove(sw, body):
        name = _text(body, "name", limit=32).lower().lstrip("@")
        cleanup = body.get("remove_worktree", False)
        if not isinstance(cleanup, bool):
            raise ValueError("remove_worktree must be a boolean")
        run_id = None
        with lock:
            m = sw["members"].get(name)
            if m is None or (m.get("removed") and not (cleanup and m.get("worktree"))):
                raise ValueError(f"no member @{name}")
            if not m.get("removed"):
                run_id = m.get("run_id") if m.get("status") == "running" else None
                m.update(removed=True, pending=0)
                _discard_assignment(m)
                _add_post(sw, "system", f"@{name} left the swarm", kind="system")
                store.save()
            path = m.get("worktree") if cleanup else None
            if path:
                if m.get("worktree_removed"):
                    return {"removed": name, "cancelling": False, "worktree_removed": True}
                if path in pending_cleanup:
                    raise RuntimeError(f"worktree cleanup in progress for @{name}")
                pending_cleanup.add(path)
        if run_id:
            try:
                runs.cancel(run_id)
            except Exception as error:
                log.warning("swarm: cancel %s failed: %s", run_id, error)
        result = {"removed": name, "cancelling": bool(run_id)}
        if cleanup and m.get("worktree") and not m.get("worktree_removed"):
            try:
                tree = Path(m["worktree"]).resolve()
                if tree.parent != (store.path.parent / "swarm-worktrees").resolve():
                    raise ValueError("not a managed swarm worktree")
                if _git(tree, "symbolic-ref", "HEAD") != "refs/heads/" + m["branch"]:
                    raise ValueError("member branch has changed")
                # Let Git refuse dirty/locked worktrees. Never drop the integration branch.
                _git(m["repo"], "worktree", "remove", str(tree), timeout=120)
                with lock:
                    m["worktree_removed"] = True
            except Exception as error:
                log.warning("swarm: could not remove worktree %s: %s", m["worktree"], error)
                result["worktree_error"] = str(error)
            finally:
                with lock:
                    pending_cleanup.discard(str(Path(m["worktree"]).resolve()))
            result["worktree_removed"] = bool(m.get("worktree_removed"))
        _publish()
        return result

    def set_model(body, call=None):
        sw, _ = _swarm_of(_sid(body), coordinator=True)
        return _set_model(sw, _text(body, "name", limit=32).lower().lstrip("@"), body)

    def _set_model(sw, name, body):
        values = _settings(body)
        with lock:
            m = sw["members"].get(name)
            if m is None or m.get("removed"):
                raise ValueError(f"no member @{name}")
            _sync(m)
            values = {**(m.get("pending_settings") or {}), **values}
            try:
                _write_settings(m, values)
                deferred = False
            except (RuntimeError, LookupError):
                # Running: a session's settings are fixed for its turn; apply before the next one.
                m["pending_settings"] = values
                deferred = True
            else:
                m.pop("pending_settings", None)
                _sync(m)
            label = values.get("model") if "model" in values else None
            what = ", ".join(x for x in (
                ("model " + (label or "default")) if "model" in values else "",
                ("effort " + (values["effort"] or "default")) if "effort" in values else "") if x)
            _add_post(sw, "system", f"@{name} now uses {what}"
                      + (" (from the next turn)" if deferred else ""), kind="system")
        _publish()
        return {"member": _public_member(m), "deferred": deferred}

    def models(body, call=None):
        result = web_models(body)
        if not result.pop("available"):
            raise RuntimeError("model selection is unavailable (no model catalog)")
        return result

    def await_user(body, call=None):
        summary = _text(body, "summary", limit=4000)
        with lock:
            sw, _ = _swarm_of(_sid(body), coordinator=True)
            if sw.get("awaiting_user"):
                return {"awaiting_user": True}
            _add_post(sw, COORD, summary, kind="handoff")
            # The handoff fulfills this wake even if the final model reply fails.
            _discard_assignment(sw["coordinator"])
            sw["awaiting_user"] = True
        _publish()
        return {"awaiting_user": True}

    OPS = {"role": role, "post": post, "read": read, "wait": wait, "members": members,
           "respawn": respawn, "templates": templates, "apply_template": apply_template,
           "add": add, "remove": remove, "worktrees": worktrees, "models": models, "set_model": set_model,
           "task_create": tasks, "task_list": tasks, "task_claim": tasks,
           "task_update": tasks, "task_review": tasks, "pin": pin, "pins": pins,
           "await_user": await_user}

    def rpc(body, call=None):
        body = body if isinstance(body, dict) else {}
        op = OPS.get(body.get("op"))
        if op is None:
            raise ValueError("unknown swarm operation")
        if call is not None and getattr(call, "session_id", None):
            body["session_id"] = call.session_id  # a worker speaks only for its own session
        return op(body, call)

    # ---- web routes ------------------------------------------------------
    def toggle(body):
        sid = _sid(body)
        on = bool(body.get("enabled"))
        with lock:
            sw = swarms.get(sid)
            if on:
                other, name = _locate(sid)
                if other is not None and name != COORD:
                    raise RuntimeError("a member session cannot start its own swarm")
                if sw is None:
                    sw = swarms[sid] = {"id": sid, "created": time.time(), "enabled": True,
                                        "coordinator": {"name": COORD, "session": sid, "status": "idle",
                                                        "cursor": 0, "pending": 0, "runs": 0},
                                        "members": {}, "posts": [], "seq": 0, "wakes": 0,
                                        "tasks": {}, "task_seq": 0, "pins": {}, "escalated_pairs": []}
                elif not sw.get("enabled"):
                    sw["enabled"] = True
                    sw.pop("paused", None)
                    sw["wakes"] = 0
            elif sw is not None:
                sw["enabled"] = False
                sw.pop("awaiting_user", None)
                for p in _all_parts(sw):
                    p["pending"] = 0
                    _discard_assignment(p)
        _publish()
        return {"enabled": on}

    def user_post(body):
        sid = _sid(body)
        with lock:
            sw, _ = _locate(sid)
            if sw is None or not sw.get("enabled"):
                raise RuntimeError("this session is not part of an active swarm")
            reply_to = body.get("reply_to")
            parent = next((x for x in sw["posts"] if x["id"] == reply_to), None) \
                if isinstance(reply_to, int) and reply_to > 0 else None
            item = _add_post(sw, "user", _text(body, "text"), parent["id"] if parent else None)
            awaiting = sw.pop("awaiting_user", False)
            if not item["mentions"] and parent and parent["author"] not in ("user", "system") \
                    and (parent["author"] == COORD or not (sw["members"].get(parent["author"]) or {}).get("removed")):
                item["mentions"].append(parent["author"])  # a thread reply goes back to whoever wrote that post
            if awaiting and not item["mentions"]:
                item["mentions"].append(COORD)  # a plain reply goes to the coordinator
            _deliver(sw, item)
        _publish()
        _pump()
        return {"post": item}

    def web_remove(body):
        sw, _ = _swarm_of(_sid(body))
        return _remove(sw, body)

    def web_model(body):
        sw, _ = _swarm_of(_sid(body))
        return _set_model(sw, _text(body, "name", limit=32).lower().lstrip("@"), body)

    def web_models(body):
        rows = _catalog()
        service = _acp()
        agents = [{"model": "acp:" + a["id"], "name": a["name"], "available": a.get("available"),
                   "models": [f"acp:{a['id']}:{m}" for m in a.get("models") or ()]}
                  for a in (service["list"]() if service else ())]
        return {"models": [{"key": r.get("key"), "name": r["name"], "model": r.get("model")} for r in rows or ()],
                "acp_agents": agents, "available": rows is not None or bool(agents)}

    def web_cancel(body):
        sw, _ = _swarm_of(_sid(body))
        name = _text(body, "name", limit=32).lower()
        with lock:
            p = _part(sw, name)
            if p is None:
                raise ValueError(f"no participant @{name}")
            run_id = p.get("run_id") if p.get("status") == "running" else None
            p["pending"] = 0
            _discard_assignment(p)
        _publish()
        if run_id:
            try:
                runs.cancel(run_id)
            except Exception as error:
                log.warning("swarm: cancel %s failed: %s", run_id, error)
                raise RuntimeError(f"Could not cancel @{name} (run {run_id}): {error}") from error
        return {"cancelling": bool(run_id)}

    def resume(body):
        sw, _ = _swarm_of(_sid(body))
        with lock:
            _resume(sw)
        _publish()
        _pump()
        return {"resumed": True}

    def board(body):
        sw, _ = _swarm_of(_sid(body))
        before = body.get("before") if isinstance(body.get("before"), int) else None
        with lock:
            items = [x for x in sw["posts"] if before is None or x["id"] < before][-SNAPSHOT_POSTS:]
        return {"posts": items}

    def _route(fn):
        def route(request):
            body = request.get("body") or {}
            try:
                result = fn(body)
            except ValueError as error:
                return 400, {"error": str(error)}
            except RuntimeError as error:
                return 409, {"error": str(error)}
            return 200, {"ok": True, **(result or {})}
        return route

    # ---- hooks -----------------------------------------------------------
    def _trace_direct(data):
        """Leave a board note when the user privately instructs a member in its own
        session, so the coordinator and teammates aren't working against an unseen order.
        The note mentions nobody: it informs, it doesn't wake anyone."""
        sid = data.get("session_id")
        task = ((data.get("run") or {}).get("task") or "").strip()
        if not sid or not task:
            return False
        for sw in swarms.values():
            if not sw.get("enabled"):
                continue
            for p in _active_members(sw):
                if p.get("session") == sid:
                    brief = " ".join(task.split())
                    brief = brief if len(brief) <= 300 else brief[:300] + " ..."
                    post = _add_post(sw, "user", f"(private to {p['name']}) {brief}", kind="direct")
                    post["mentions"] = []
                    return True
        return False

    def on_started(data, nxt=None):
        # Only a human turn in the coordinator chat resumes the whole swarm.
        # The turn already carries the user's message, so don't enqueue a second one.
        source = (data.get("run") or {}).get("source") or ""
        if source == "user" or source.startswith("channel:"):
            with lock:
                sw = swarms.get(data.get("session_id"))
                resumed = sw and sw.get("enabled") and sw.pop("awaiting_user", False)
                if resumed:
                    _resume(sw)
                    sw["last_activity"] = time.time()
                traced = _trace_direct(data)
            if resumed or traced:
                _publish()
        return nxt(data) if nxt else None

    def on_finished(data, nxt=None):
        try:
            sid, run_id = data.get("session_id"), data.get("run_id")
            record = data.get("run") or {}
            hit = False
            with lock:
                for sw in swarms.values():
                    for p in _all_parts(sw):
                        if p["session"] == sid and p.get("run_id") == run_id and p.get("status") == "running":
                            _settle(sw, p, record)
                            hit = True
                    # Any finished run (also a private user turn) may unblock queued wake-ups.
                    if any(p["session"] == sid for p in _all_parts(sw)):
                        hit = True
            if hit:
                _publish()
                threading.Thread(target=_pump, daemon=True, name="swarm-pump").start()
        except Exception as error:
            log.warning("swarm: run.finished handling failed: %s", error)
        return nxt(data) if nxt else None

    def on_event(data, nxt=None):
        # ga-steer reports which steered items reached the model. Applied ones are
        # done; unused ones (the loop ended first) are requeued for a fresh turn.
        try:
            name, payload, sid = data.get("name"), data.get("data") or {}, data.get("session_id")
            if name in ("plugin.steer.applied", "plugin.steer.unused") and sid:
                ids = set(payload.get("ids") or [])
                changed = False
                with lock:
                    sw = swarms.get(sid)
                    p = sw and sw["coordinator"]
                    st = p and p.get("steering")
                    if st and st.get("id") in ids:
                        if name == "plugin.steer.applied":
                            p.pop("steering", None)
                        else:
                            _unsteer(p)
                        sw["last_activity"] = time.time()
                        store.save()
                        changed = True
                if changed:
                    _publish()
                    # More mentions may have queued while this steer was in flight.
                    threading.Thread(target=_pump, daemon=True, name="swarm-pump").start()
        except Exception as error:
            log.warning("swarm: steer event handling failed: %s", error)
        return nxt(data) if nxt else None

    def _edges(sw):
        counts = {}
        for x in sw["posts"]:
            if x.get("kind") != "post":
                continue
            for t in x["mentions"]:
                key = (x["author"], t)
                counts[key] = counts.get(key, 0) + 1
        return [{"from": a, "to": b, "count": n} for (a, b), n in counts.items()]

    def snapshot(data, nxt=None):
        try:
            current = data.get("session_id")
            with lock:
                sw, me = _locate(current) if current else (None, None)
                view = None
                if sw is None and current in swarms:
                    sw, me = swarms[current], COORD  # disabled: still show its history
                if sw is not None:
                    view = {"id": sw["id"], "me": me, "enabled": bool(sw.get("enabled")),
                            "awaiting_user": bool(sw.get("awaiting_user")), "paused": sw.get("paused"),
                            "coordinator": _public_member(sw["coordinator"], brief=True),
                            "members": [_public_member(m) for m in sw["members"].values()],
                            "groups": _groups(sw), "posts": sw["posts"][-SNAPSHOT_POSTS:],
                            "tasks": list(sw["tasks"].values()), "pins": list(sw["pins"].values()),
                            "escalated": list(sw["escalated_pairs"]),
                            "total_posts": sw.get("seq", 0), "edges": _edges(sw),
                            "wakes": sw.get("wakes", 0)}
                data["swarm"] = {"enabled": sorted(k for k, v in swarms.items() if v.get("enabled")),
                                 "members": {m["session"]: {"swarm": s["id"], "name": m["name"]}
                                             for s in swarms.values() for m in s["members"].values()
                                             if not m.get("removed")},
                                 "current": current, "view": view, "limits": dict(settings),
                                 "running": _running_total(),
                                 "running_workers": _running_workers_total(),
                                 "persistence_error": store.persistence_error}
        except Exception as error:
            log.warning("swarm: snapshot failed: %s", error)
        return nxt(data) if nxt else data

    store.save()
    ctx.scope.add(runs.register_rpc("swarm", rpc))
    ctx.scope.add(runs.register_worker_plugin("swarm-worker"))
    ctx.scope.add(runs.register_worker_plugin("ga-steer"))
    ctx.on("web.snapshot", snapshot)
    ctx.on("run.started", on_started)
    ctx.on("run.finished", on_finished)
    ctx.on("run.event", on_event)
    _reconcile()

    def is_enabled(sid):
        with lock:
            return bool((swarms.get(sid) or {}).get("enabled"))

    ctx.provide("swarm.mode", SimpleNamespace(
        enabled=is_enabled, toggle=lambda sid, on: toggle({"session_id": sid, "enabled": bool(on)})["enabled"]))

    def attention():
        """One row per enabled swarm: does it wait on the user, or run on its own?"""
        rows = []
        with lock:
            for sid, sw in swarms.items():
                if not sw.get("enabled"):
                    continue
                paused = sw.get("paused")
                kind = "ask" if sw.get("awaiting_user") else "paused" if paused else "active"
                rows.append({"source": "swarm", "session_id": sid, "needs_user": kind != "active", "kind": kind,
                             "reason": paused if isinstance(paused, str) else "",
                             "open": sum(not m.get("removed") for m in sw["members"].values())})
        return rows

    ctx.provide("swarm.attention", attention)
    script, style = HERE / "client.js", HERE / "client.css"
    ctx.scope.add(host.register("swarm", script=script if script.is_file() else None,
                                style=style if style.is_file() else None, order=37,
                                routes={("POST", "toggle"): _route(toggle),
                                        ("POST", "post"): _route(user_post),
                                        ("POST", "pin"): _route(lambda body: pin(body, user=True)),
                                        ("POST", "remove"): _route(web_remove),
                                        ("POST", "templates"): _route(templates),
                                        ("POST", "apply_template"): _route(apply_template),
                                        ("POST", "respawn"): _route(respawn),
                                        ("POST", "model"): _route(web_model),
                                        ("POST", "models"): _route(web_models),
                                        ("POST", "cancel"): _route(web_cancel),
                                        ("POST", "resume"): _route(resume),
                                        ("POST", "board"): _route(board)}))
    monitor = threading.Thread(target=_monitor, daemon=True, name="swarm-monitor")
    monitor.start()

    def close():
        stop.set()
        with lock:
            changed.notify_all()
            store.save()
    ctx.scope.add(close)


def _all_parts(sw):
    return [sw["coordinator"]] + list(sw["members"].values())
