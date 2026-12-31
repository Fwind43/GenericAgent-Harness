"""swarm: lightweight boss-led team with direct employee-to-employee collaboration.

A swarm belongs to one *boss* session (the session where swarm mode is turned on).
The boss recruits *employees* (persistent profiles backed by Markdown SOP/notes files
in the team workspace), assigns work, sets self-driving schedules, and reports or asks
questions to the user without blocking ongoing work.

Employees collaborate directly via ``swarm_send(to, message, thread)`` without relaying
through the boss. Each employee owns **one** persistent child session reused across all
work threads (with live rules, role SOP, personal notes, and thread tags delivered per
wake-up), and can be explicitly reset to a fresh session when needed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from ga_harness.sessions import EFFORTS
from ga_harness.worker import EMPTY_REPLY, LLM_FAILED

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
SOURCE = "swarm"
REFLECT_SOURCE = "conductor-reflect"
BOSS = "boss"
RESERVED = {BOSS, "coordinator", "all", "user", "system", "here", "everyone"}
FORBIDDEN_NAME = re.compile(r'[\s/\\:*?"<>|@]')
QUESTION_REF = re.compile(r"(?i)(?:^|[^a-z0-9_])#?(q\d+)\b")
MAX_NAME = 32
MAX_TEXT = 20000
# How much of each team file reaches a wake prompt; SOP writes are capped to match.
RULES_LIMIT = 6000
SOP_LIMIT = 8000
SOP_TARGET = 1500  # the SOP is resent on every wake; past this, details belong in <team>/docs
SOP_HEADER_ROOM = 200  # the '# name (role)' heading written above the SOP
NOTES_LIMIT = 4000
MAX_THREAD_NOTE = 500
MAX_CHECKLIST = 30
MAX_MESSAGES = 1000
MAX_DELIVERED_IDS = 500
INBOX_BATCH = 10
SEND_BATCH_SECONDS = 0.002
FYI_HOLD_SECONDS = 600  # longest an FYI-only boss inbox waits for a real wake
SNAPSHOT_INTERVAL = 0.3
SNAPSHOT_MESSAGES = 120
THREAD_STATUSES = ("todo", "in_progress", "waiting", "blocked", "done")
RECOVERY_DELAYS = (5, 15, 60)
WORKER_CRASH_ERRORS = frozenset({
    "Worker could not start", "Worker monitor could not start", "Worker exited before completion",
    "Worker connection closed before completion", "Run monitor stopped before completion",
    "Run output could not be saved",
})
DEFAULTS = {
    "max_concurrent": 4,
    "global_max": 8,
    "turn_timeout": 3600,
    "stall_warn": 600,
    "max_peer_hops": 10,
}


def _store_path(sessions):
    base = getattr(sessions, "path", None)
    return Path(base).with_name("swarm.json") if base else HERE / "swarm.json"


def _num(config, key):
    try:
        value = int((config or {}).get(key, DEFAULTS[key]))
    except (TypeError, ValueError):
        value = DEFAULTS[key]
    return max(1, value)


def _safe_slug(name):
    """Filesystem-safe slug that stays unique even for non-ASCII employee names."""
    ascii_part = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-_").lower()
    if ascii_part and ascii_part == name.lower():
        return ascii_part[:40]
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return f"{ascii_part[:20]}-{digest}" if ascii_part else f"member-{digest}"


def _clean_thread(raw):
    text = str(raw or "").strip()
    if not text:
        return "main"
    if len(text) > 64:
        raise ValueError("thread id is too long (max 64 characters)")
    if re.search(r"[\r\n\t]", text):
        raise ValueError("thread id cannot contain line breaks")
    return text


def _read_text(path, limit=12000):
    try:
        data = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if len(data) <= limit:
        return data
    return data[:limit] + (f"\n...(truncated: the last {len(data) - limit} characters are NOT in effect; "
                           f"shorten this file to {limit} characters)")


def _write_text(path, text):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _copy_if_missing(src, dst):
    src_path, dst_path = Path(src), Path(dst)
    if not src_path.is_file() or dst_path.exists():
        return False
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_path, dst_path)
    return True


def _team_created(team):
    times = []
    threads = team.get("threads")
    if isinstance(threads, dict):
        for t in threads.values():
            if isinstance(t, dict) and isinstance(t.get("created"), (int, float)):
                times.append(float(t["created"]))
    members = team.get("members")
    if isinstance(members, dict):
        for m in members.values():
            if isinstance(m, dict) and isinstance(m.get("created"), (int, float)):
                times.append(float(m["created"]))
    return min(times) if times else float("inf")


class Store:
    """Atomic JSON store; preserves legacy v1 data untouched and inactive."""

    def __init__(self, path):
        self.path = Path(path)
        self.persistence_error = None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except Exception as error:
            log.warning("swarm: cannot read %s: %s", self.path, error)
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        if raw.get("version") == 2 and isinstance(raw.get("teams"), dict):
            self.data = raw
            self.data.setdefault("reflections", {})
        else:
            # Retire v1 board swarms without deleting their history.
            legacy = raw.get("swarms") if isinstance(raw.get("swarms"), dict) else {}
            self.data = {"version": 2, "teams": {}, "reflections": {}}
            if legacy:
                self.data["legacy_v1_swarms"] = legacy
        self._archive_legacy()

    def _archive_legacy(self):
        """Move inactive v1 history to its own file so saves stop rewriting it."""
        legacy = self.data.get("legacy_v1_swarms")
        if not legacy:
            self.data.pop("legacy_v1_swarms", None)
            return
        tmp = None
        try:
            text = json.dumps(legacy, ensure_ascii=False, separators=(",", ":"))
            # The content hash makes a repeated start reuse its own archive only.
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
            target = self.path.with_name(f"swarm-legacy-v1-{digest}.json")
            if not target.is_file() or target.read_text(encoding="utf-8") != text:
                fd, tmp = tempfile.mkstemp(prefix=".swarm-legacy-", suffix=".json", dir=str(self.path.parent))
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, target)
                tmp = None
                if target.read_text(encoding="utf-8") != text:
                    raise OSError(f"archive check failed: {target}")
            del self.data["legacy_v1_swarms"]
        except Exception as error:
            # Keep the history in the main file and try again on the next start.
            log.warning("swarm: cannot archive v1 history: %s", error)
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)

    def save(self):
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".swarm-", suffix=".json", dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(self.data, ensure_ascii=False, separators=(",", ":")))
            os.replace(tmp, self.path)
            tmp = None
            self.persistence_error = None
        except Exception as error:
            self.persistence_error = str(error)
            log.warning("swarm: cannot save %s: %s", self.path, error)
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)


def _host_now_iso():
    """Authoritative host timestamp with local timezone offset (matches UI clock)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_slot(session_id, *, thread="main"):
    return {
        "session": session_id,
        "thread": thread or "main",
        "status": "idle",
        "run_id": None,
        "runs": 0,
        "started": None,
        "finished": None,
        "last_activity": None,
        "error": "",
        "pending_inbox": [],
        "delivered_ids": [],
        "assignment": None,
    }


def _member_slot(member):
    if not isinstance(member, dict):
        return None
    slot = member.get("slot")
    return slot if isinstance(slot, dict) and slot.get("session") else None


def _slot_migration_rank(item):
    _tid, slot = item
    st = slot.get("status")
    is_live = 1 if (st in ("running", "starting") and slot.get("run_id")) else 0
    recency = max(slot.get("last_activity") or 0, slot.get("started") or 0, slot.get("finished") or 0)
    return (is_live, recency, slot.get("runs") or 0)


def _new_team(sid, workspace, team_dir=""):
    now = time.time()
    return {
        "id": sid,
        "enabled": True,
        "paused": False,
        "workspace": workspace or "",
        "team_dir": team_dir or "",
        "boss": _new_slot(sid),
        "members": {},
        "threads": {
            "main": {"id": "main", "title": "默认事项", "created": now, "updated": now,
                     "peer_hops": 0, "escalated": False},
        },
        "messages": [],
        "msg_seq": 0,
        "questions": [],
        "q_seq": 0,
        "schedules": [],
        "sched_seq": 0,
    }


def apply(ctx, config):
    host, runs, sessions = ctx.get("web.host"), ctx.get("runs"), ctx.get("sessions")
    workspaces = ctx.get("workspaces") if ctx.has("workspaces") else None
    frontend = host.frontend
    lock = threading.RLock()
    stop = threading.Event()
    wake = threading.Event()
    snapshot_dirty = threading.Event()
    pending_save = None
    store = Store(_store_path(sessions))
    teams = store.data["teams"]  # boss_session_id -> team
    reflections_data = store.data.setdefault("reflections", {})
    settings = {k: _num(config, k) for k in DEFAULTS}
    fallback_root = store.path.with_name("swarm-teams")
    ReflectionsCls = ctx.get("conductor.reflect") if ctx.has("conductor.reflect") else None
    reflections = None

    # Normalize persisted state on startup (migrate legacy per-thread slots to
    # one session per employee, and clean up crashed starting states).
    migrated_renames = []
    for team in teams.values():
        team.setdefault("enabled", True)
        team.setdefault("paused", False)
        team.setdefault("workspace", "")
        team.setdefault("boss", _new_slot(team["id"]))
        team.setdefault("members", {})
        team.setdefault("threads", {})
        team.setdefault("messages", [])
        team.setdefault("msg_seq", max((m.get("id", 0) for m in team["messages"]), default=0))
        team.setdefault("questions", [])
        team.setdefault("q_seq", len(team["questions"]))
        team.setdefault("schedules", [])
        team.setdefault("sched_seq", len(team["schedules"]))
        retired_sessions = {}
        for m in team["members"].values():
            m.setdefault("slot", None)
            if "threads" in m:
                old_threads = m.pop("threads")
                valid = [
                    (tid, s) for tid, s in (old_threads.items() if isinstance(old_threads, dict) else ())
                    if isinstance(s, dict) and s.get("session")
                ]
                for tid, _s in valid:
                    tinfo = team["threads"].get(tid)
                    if isinstance(tinfo, dict):
                        t_members = tinfo.setdefault("members", [])
                        if m.get("name") and m["name"] not in t_members:
                            t_members.append(m["name"])
                if _member_slot(m) is None and valid:
                    best_tid, best_slot = max(valid, key=_slot_migration_rank)
                    best_slot.setdefault("pending_inbox", [])
                    best_slot.setdefault("delivered_ids", [])
                    best_slot["thread"] = best_tid
                    delivered_set = set(best_slot["delivered_ids"])
                    inbox_set = set(best_slot["pending_inbox"])
                    others = [item for item in valid if item[0] != best_tid]
                    others.sort(key=lambda item: (item[1].get("started") or 0, item[1].get("finished") or 0))
                    for _otid, oslot in others:
                        for mid in oslot.get("delivered_ids") or ():
                            if mid not in delivered_set:
                                best_slot["delivered_ids"].append(mid)
                                delivered_set.add(mid)
                        o_job = oslot.get("assignment") if isinstance(oslot.get("assignment"), dict) else None
                        for mid in list((o_job.get("msg_ids") if o_job else None) or ()) + list(oslot.get("pending_inbox") or ()):
                            if mid not in delivered_set and mid not in inbox_set:
                                best_slot["pending_inbox"].append(mid)
                                inbox_set.add(mid)
                        if o_job and o_job.get("reflect_ids"):
                            best_slot.setdefault("pending_reflects", []).extend(o_job["reflect_ids"])
                        if oslot.get("pending_overflow"):
                            best_slot.setdefault("pending_overflow", {}).update(oslot["pending_overflow"])
                        if oslot.get("pending_reflects"):
                            best_slot.setdefault("pending_reflects", []).extend(oslot["pending_reflects"])
                        if not m.get("removed") and oslot["session"] != best_slot["session"]:
                            retired_sessions[oslot["session"]] = best_slot["session"]
                    if len(best_slot["delivered_ids"]) > MAX_DELIVERED_IDS:
                        del best_slot["delivered_ids"][:-MAX_DELIVERED_IDS]
                    m["slot"] = best_slot
                    m["last_thread"] = best_tid
                    if not m.get("removed") and m.get("name"):
                        migrated_renames.append((best_slot["session"], f"[Swarm] {m['name']}"))
            slot = _member_slot(m)
            if slot is not None:
                slot.setdefault("thread", m.get("last_thread") or "main")
        if retired_sessions:
            for msg in team["messages"]:
                if msg.get("from_session") in retired_sessions:
                    msg["from_session"] = retired_sessions[msg["from_session"]]
                if msg.get("to_session") in retired_sessions:
                    msg["to_session"] = retired_sessions[msg["to_session"]]
        for slot in _all_slots(team):
            slot.setdefault("thread", "main")
            slot.setdefault("pending_inbox", [])
            slot.setdefault("delivered_ids", [])
            if not team.get("enabled"):
                slot.pop("assignment", None)
            if slot.get("status") == "starting" or (slot.get("status") == "running" and not slot.get("run_id")):
                slot.update(status="idle", run_id=None)
    for sid, target_title in migrated_renames:
        try:
            rec = sessions.get(sid, light=True) or {}
            cur_title = str(rec.get("title") or "")
            if cur_title.startswith("[Swarm]") and cur_title != target_title:
                sessions.change("rename", sid, title=target_title)
        except Exception:
            log.debug("swarm: rename migrated session %s failed", sid, exc_info=True)

    # ---- validation & lookup helpers -------------------------------------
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

    def _sop_text(body):
        """The validated SOP; an oversized one is rejected with directions for splitting it."""
        try:
            return _text(body, "sop", required=True, limit=SOP_LIMIT)
        except ValueError as e:
            if "too long" not in str(e):
                raise
            raise ValueError(f"{e}. Keep duties, red lines and handoffs in the SOP, move procedures, templates "
                             "and examples to files under the team's docs/ directory, and list each file in the "
                             "SOP with when to read it") from None

    def _sop_hint(team, sop):
        if len(sop) <= SOP_TARGET:
            return {}
        return {"hint": f"SOP saved, but it is {len(sop)} characters and is resent on every wake (aim for "
                        f"{SOP_TARGET}). Move procedures, templates and examples to files under "
                        f"{_team_dir(team) / 'docs'}, keep duties, red lines and handoffs in the SOP, and list "
                        "each file there with when to read it."}

    def _validate_name(raw):
        name = _text({"n": raw}, "n", required=True, limit=MAX_NAME)
        if name.lower() in RESERVED or name in ("..", ".") or FORBIDDEN_NAME.search(name):
            raise ValueError(
                f"invalid employee name {name!r}: cannot be reserved, contain spaces/slashes/@, or exceed {MAX_NAME} chars"
            )
        return name

    def _project_root(sid):
        """Return GA's per-project folder (temp/projects/<name>) when the session belongs to a project."""
        if workspaces is None:
            return None
        projects_root = getattr(workspaces, "projects_root", None)
        if projects_root is None:
            return None
        try:
            ctx_info = workspaces.context(sid)
        except Exception:
            return None
        project = (ctx_info or {}).get("project") if isinstance(ctx_info, dict) else None
        name = (project or {}).get("name") if isinstance(project, dict) else None
        if not name:
            return None
        return Path(projects_root) / name

    def _default_team_dir(team):
        """Compute an isolated knowledge directory for ``team`` (never shared across teams)."""
        tid = _safe_slug(team["id"])
        proj = _project_root(team["id"])
        if proj is not None:
            return proj / ".swarm" / tid
        ws = (team.get("workspace") or "").strip()
        if ws and Path(ws).is_dir():
            return Path(ws) / ".swarm" / tid
        return fallback_root / tid

    def _team_dir(team):
        saved = (team.get("team_dir") or "").strip()
        if saved:
            p = Path(saved)
            if p.exists():
                return p
            # If a GA project was renamed, its memory folder moved along with .swarm/<tid>.
            candidate = _default_team_dir(team)
            if candidate != p and candidate.exists():
                team["team_dir"] = str(candidate)
                return candidate
            return p
        root = _default_team_dir(team)
        team["team_dir"] = str(root)
        return root

    def _legacy_shared_dir(team):
        ws = (team.get("workspace") or "").strip()
        if ws and Path(ws).is_dir():
            return Path(ws) / ".swarm"
        return fallback_root / _safe_slug(team["id"])

    def _migrate_legacy_team_dirs():
        """Isolate pre-existing teams that previously shared a single <workspace>/.swarm dir."""
        legacy_groups = {}
        for team in teams.values():
            if (team.get("team_dir") or "").strip():
                continue
            legacy = _legacy_shared_dir(team)
            try:
                key = os.path.normcase(str(legacy.resolve()))
            except OSError:
                key = os.path.normcase(str(legacy))
            legacy_groups.setdefault(key, []).append((team, legacy))

        for group in legacy_groups.values():
            # Oldest team first: when multiple legacy teams collided on one shared
            # <workspace>/.swarm directory, only the oldest inherits the shared RULES.md.
            group.sort(key=lambda item: (_team_created(item[0]), item[0]["id"]))
            all_active_slugs = {}
            for team, _ in group:
                for m in (team.get("members") or {}).values():
                    if isinstance(m, dict) and m.get("name") and not m.get("removed"):
                        all_active_slugs.setdefault(_safe_slug(m["name"]), set()).add(team["id"])

            for idx, (team, legacy) in enumerate(group):
                target = _default_team_dir(team)
                team["team_dir"] = str(target)
                if not legacy.is_dir():
                    continue
                try:
                    if os.path.normcase(str(legacy.resolve())) == os.path.normcase(str(target.resolve())):
                        continue
                except OSError:
                    pass
                if idx == 0:
                    try:
                        _copy_if_missing(legacy / "RULES.md", target / "RULES.md")
                    except OSError:
                        log.warning("swarm: failed copying legacy RULES.md for team %s", team["id"], exc_info=True)
                for m in (team.get("members") or {}).values():
                    if not isinstance(m, dict) or not m.get("name"):
                        continue
                    slug = _safe_slug(m["name"])
                    # If a removed member's slug is now owned by another colliding team's
                    # active member, do not copy that other team's files into this team.
                    if m.get("removed") and (all_active_slugs.get(slug, set()) - {team["id"]}):
                        continue
                    new_sop = target / "roles" / f"{slug}.md"
                    new_notes = target / "notes" / f"{slug}.md"
                    try:
                        _copy_if_missing(legacy / "roles" / f"{slug}.md", new_sop)
                        _copy_if_missing(legacy / "notes" / f"{slug}.md", new_notes)
                    except OSError:
                        log.warning("swarm: failed copying legacy member files for %s/%s", team["id"], m["name"], exc_info=True)
                    if m.get("sop_file") or new_sop.exists():
                        m["sop_file"] = str(new_sop)
                    if m.get("notes_file") or new_notes.exists():
                        m["notes_file"] = str(new_notes)

    def _ensure_team_files(team):
        root = _team_dir(team)
        rules = root / "RULES.md"
        if not rules.exists():
            _write_text(
                rules,
                "# Team Rules & Decisions\n\n"
                "Record standing rules, user preferences, workflows, and lessons learned here.\n",
            )
        return root

    def _resolve_member(team, raw_name):
        """Find an active member by exact name or case-insensitive match."""
        key = str(raw_name or "").strip()
        if not key:
            return None
        if key in team["members"] and not team["members"][key].get("removed"):
            return team["members"][key]
        low = key.lower()
        for m in team["members"].values():
            if not m.get("removed") and m["name"].lower() == low:
                return m
        return None

    def _locate(sid):
        """Return (team, actor_name, thread_id, slot) for any boss or active employee session."""
        team = teams.get(sid)
        if team is not None and team.get("enabled"):
            return team, BOSS, None, team["boss"]
        for team in teams.values():
            for m in team["members"].values():
                if m.get("removed"):
                    continue
                slot = _member_slot(m)
                if slot is not None and slot.get("session") == sid:
                    return team, m["name"], slot.get("thread") or m.get("last_thread") or "main", slot
        return None, None, None, None

    def _locate_any(sid):
        """Like _locate, but also matches disabled teams or removed members for UI inspection."""
        team = teams.get(sid)
        if team is not None:
            return team, BOSS, None, team["boss"]
        for team in teams.values():
            for m in team["members"].values():
                slot = _member_slot(m)
                if slot is not None and slot.get("session") == sid:
                    return team, m["name"], slot.get("thread") or m.get("last_thread") or "main", slot
        return None, None, None, None

    def _busy(sid):
        try:
            return bool(runs.active_for(sid))
        except Exception:
            return False

    def _user_waiting(sid):
        """True when the user has a queued or steering message waiting for this session."""
        for key in ("run_queue.has_pending", "run_queue.peek"):
            try:
                fn = ctx.get(key)
            except Exception:
                fn = None
            if callable(fn):
                try:
                    val = fn(sid)
                    if val is not None and val is not False:
                        return True
                except Exception:
                    pass
        return False

    def _publish():
        with lock:
            store.save()
        snapshot_dirty.set()

    def _publish_inbox():
        # Give concurrent senders a short window to join the same atomic write.
        # Every sender waits for its own batch, without holding the swarm lock.
        nonlocal pending_save
        with lock:
            leader = pending_save is None
            if leader:
                pending_save = SimpleNamespace(done=threading.Event(), failed=True)
            batch = pending_save
        if leader:
            time.sleep(SEND_BATCH_SECONDS)
            with lock:
                try:
                    _publish()
                    # A later save can reset the store error before waiters resume.
                    batch.failed = store.persistence_error is not None
                finally:
                    pending_save = None
                    batch.done.set()
                    wake.set()
        else:
            batch.done.wait()
        if batch.failed:
            raise RuntimeError("Swarm update queued in memory but could not be saved. Do not resend.")

    def _broadcast_snapshots():
        # Snapshotting the entire host can be slow. Never block sends or dispatch.
        while not stop.is_set():
            snapshot_dirty.wait()
            if stop.wait(SNAPSHOT_INTERVAL):
                return
            snapshot_dirty.clear()
            try:
                frontend.broadcast("snapshot", frontend.snapshot())
            except Exception:
                log.debug("swarm: snapshot failed", exc_info=True)

    def _worker_count(team, statuses):
        return sum(
            slot.get("status") in statuses
            for m in team["members"].values()
            if not m.get("removed")
            for slot in (_member_slot(m),)
            if slot is not None
        )

    def _running_workers_total():
        return sum(_worker_count(t, ("running",)) for t in teams.values())

    def _running_total():
        return sum(slot.get("status") == "running" for t in teams.values() for slot in _all_slots(t))

    # ---- models & ACP binding --------------------------------------------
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
        try:
            return ctx.get("acp.agents")
        except Exception:
            return None

    def _acp_split(name):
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
            wanted = {agent, value.strip()[4:].strip().lower()}
            owners = [k for k, r in known.items() if wanted & {str(m).lower() for m in r.get("models") or ()}]
            owners.sort(key=lambda k: not known[k].get("available"))
            hint = "; did you mean " + " or ".join(
                f"acp:{k}:{next(m for m in known[k]['models'] if str(m).lower() in wanted)}"
                for k in owners
            ) + "?" if owners else ""
            raise ValueError(
                f"unknown ACP agent {agent!r}; agents: {', '.join(known) or 'none'}{hint} "
                "(format: acp:<agent>[:<model>])"
            )
        if not known[agent].get("available"):
            raise ValueError(f"ACP agent {agent!r} is not installed on this machine ({known[agent].get('command')})")
        return {"model": f"acp:{agent}" + (f":{model}" if model else ""), "model_key": None}

    def _resolve_model(value):
        if value in (None, ""):
            return {"model": None, "model_key": None}
        if not isinstance(value, str):
            raise ValueError("model must be a configured model key/name or acp:<agent>[:<model>]")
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
        for pred in (
            lambda row: row["name"] == value,
            lambda row: row["name"].lower() == value.lower(),
            lambda row: str(row.get("model") or "").lower() == value.lower(),
        ):
            hit = [row for row in rows if pred(row)]
            if len(hit) == 1:
                return pick(hit[0])
            if len(hit) > 1:
                raise ValueError(
                    f"model {value!r} is ambiguous; use its key: "
                    + ", ".join(str(r.get("key")) for r in hit)
                )
        raise ValueError(f"unknown model {value!r}; call swarm_models for the configured list")

    def _resolve_effort(value):
        if value in (None, ""):
            return None
        if not isinstance(value, str) or not re.fullmatch(r"[a-z]{2,12}", value.strip().lower()):
            raise ValueError("effort must be a reasoning level such as low, medium or high")
        return value.strip().lower()

    def _bind_session_model(sid, model, model_key, effort):
        """Apply member's model/effort (native or ACP) to a thread session."""
        service = _acp()
        target = _acp_split(model)
        if target:
            if not service:
                raise ValueError("ACP agents are unavailable: enable the acp-agents plugin")
            agent, sub_model = target
            service["bind"](sid, agent=agent, model=sub_model, effort=effort or "")
            sessions.remember_for(sid, model=None, model_key=None, effort=None)
        else:
            if service:
                try:
                    if (service["binding"](sid) or {}).get("enabled"):
                        service["bind"](sid, agent="")
                except Exception:
                    pass
            sessions.remember_for(sid, model=model, model_key=model_key, effort=effort)

    def _effective_member_model(team, member):
        """Resolve member's effective (model, model_key, effort), inheriting from boss when unset."""
        model, model_key, effort = member.get("model"), member.get("model_key"), member.get("effort")
        if not model or not effort:
            try:
                bstate = sessions.state_of(team["id"]) or {}
                if not model:
                    model = bstate.get("model")
                    model_key = bstate.get("model_key")
                if not effort:
                    effort = bstate.get("effort")
            except Exception:
                pass
        return model, model_key, effort

    def _sync_member_model_to_idle_sessions(team, member):
        slot = _member_slot(member)
        if slot is None:
            return
        model, model_key, effort = _effective_member_model(team, member)
        if slot.get("status") not in ("running", "starting") and not _busy(slot["session"]):
            try:
                _bind_session_model(slot["session"], model, model_key, effort)
            except Exception:
                log.debug("swarm: deferred model sync for %s", slot["session"], exc_info=True)

    # ---- messages, threads & sessions ------------------------------------
    def _add_message(team, sender, recipient, text, *, thread="main", kind="message",
                     from_session=None, to_session=None):
        team["msg_seq"] = team.get("msg_seq", 0) + 1
        entry = {
            "id": team["msg_seq"],
            "thread": thread,
            "from": sender,
            "to": recipient,
            "text": text,
            "kind": kind,
            "created": time.time(),
            "from_session": from_session or "",
            "to_session": to_session or "",
        }
        team["messages"].append(entry)
        history = team["messages"]
        if len(history) > MAX_MESSAGES:
            # The activity feed can roll over before a busy recipient wakes.
            # Keep only undelivered payloads outside it, alongside their queue.
            for old in history[:-MAX_MESSAGES]:
                if not old.get("to_session"):
                    continue
                if old["to"] == BOSS:
                    slot = team["boss"]
                else:
                    member = team["members"].get(old["to"]) or {}
                    slot = _member_slot(member)
                if slot and old["id"] in slot["pending_inbox"]:
                    slot.setdefault("pending_overflow", {})[str(old["id"])] = old
            del history[:-MAX_MESSAGES]
        return entry

    def _ensure_thread(team, thread_id, title=None, *, default_status="in_progress"):
        tid = _clean_thread(thread_id)
        t = team["threads"].get(tid)
        now = time.time()
        if t is None:
            t = team["threads"][tid] = {
                "id": tid,
                "title": (title or tid)[:80],
                "status": default_status if default_status in THREAD_STATUSES else "in_progress",
                "note": "",
                "created": now,
                "updated": now,
                "completed_at": now if default_status == "done" else None,
                "peer_hops": 0,
                "escalated": False,
            }
        else:
            t["updated"] = now
            if title and (not t.get("title") or t.get("title") == tid):
                t["title"] = title[:80]
        return t

    def _mark_thread_blocked(team, thread_id, reason=""):
        tid = _clean_thread(thread_id) if thread_id else "main"
        t = team["threads"].get(tid)
        if t is None or t.get("status") == "done":
            return
        t["status"] = "blocked"
        t["waiting_on"] = t["resume_when"] = ""
        t["updated"] = time.time()
        clean = str(reason or "").strip()
        if clean and (not t.get("note") or t.get("auto_note")):
            t["note"] = clean[:MAX_THREAD_NOTE]
            t["auto_note"] = True

    def _record_thread_member(team, thread_id, name):
        if not name or name in (BOSS, "user", "system"):
            return
        tinfo = _ensure_thread(team, thread_id)
        members = tinfo.setdefault("members", [])
        if name not in members:
            members.append(name)

    def _create_employee_session(team, member):
        boss_rec = {}
        try:
            boss_rec = sessions.get(team["id"], light=True) or {}
        except Exception:
            pass
        title = f"[Swarm] {member['name']}"
        ws = team.get("workspace") or boss_rec.get("workspace") or ""
        created = sessions.create(
            title=title,
            workspace=ws or None,
            parent_id=team["id"],
            select=False,
        )
        sid = created["id"]
        # Apply member's configured model/effort, or inherit boss's model/effort when unset.
        model, model_key, effort = _effective_member_model(team, member)
        if model or effort:
            try:
                _bind_session_model(sid, model, model_key, effort)
            except Exception as error:
                log.warning("swarm: failed to bind model for %s: %s", member["name"], error)
        return sid

    def _ensure_employee_slot(team, member, thread_id=None):
        """Get or create the single persistent session slot for ``member``."""
        tid = _clean_thread(thread_id) if thread_id else (member.get("last_thread") or "main")
        _record_thread_member(team, tid, member["name"])
        slot = _member_slot(member)
        if slot is not None:
            try:
                sessions.get(slot["session"], light=True)
                if slot.get("status") not in ("running", "starting") or not slot.get("thread"):
                    slot["thread"] = tid
                    member["last_thread"] = tid
                return slot
            except Exception:
                # Session was deleted externally; recreate cleanly.
                pass
        sid = _create_employee_session(team, member)
        slot = _new_slot(sid, thread=tid)
        member["slot"] = slot
        member["last_thread"] = tid
        return slot

    # ---- wake formatting, dispatch & recovery ----------------------------
    def _enqueue_inbox(slot, msg_id):
        """Append ``msg_id`` to a slot's pending inbox once, skipping duplicates and already-delivered ids."""
        if msg_id is None:
            return False
        inbox = slot.setdefault("pending_inbox", [])
        if msg_id in inbox or msg_id in (slot.get("delivered_ids") or ()):
            return False
        inbox.append(msg_id)
        return True

    def _mark_delivered(slot, msg_ids):
        if not msg_ids:
            return
        seen = slot.setdefault("delivered_ids", [])
        seen_set = set(seen)
        for mid in msg_ids:
            if mid is not None and mid not in seen_set:
                seen.append(mid)
                seen_set.add(mid)
        if len(seen) > MAX_DELIVERED_IDS:
            del seen[:-MAX_DELIVERED_IDS]

    def _wake_text(actor, thread_id, picked):
        deduped = []
        seen_ids = set()
        for m in picked or ():
            mid = m.get("id") if isinstance(m, dict) else None
            if mid is not None:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
            deduped.append(m)
        picked = deduped
        now_iso = _host_now_iso()
        if not picked:
            return (
                f"[Swarm] You have a new team update. Check swarm_roster and handle it.\n"
                f"[Authoritative Time] now = {now_iso}"
            )
        lines = []
        for m in picked:
            tag = f"[thread:{m['thread']}]" if m.get("thread") else ""
            if m["kind"] == "schedule":
                lines.append(f"#{m['id']} [Schedule] {m['text']}")
            elif m["kind"] == "reflect":
                lines.append(f"#{m['id']} [Event Reflect] {tag}\n{m['text']}")
            elif m["kind"] == "answer":
                lines.append(f"#{m['id']} [User Answer] {m['text']}")
            elif m["kind"] == "system":
                lines.append(f"#{m['id']} [System] {tag} {m['text']}")
            else:
                note = " (FYI)" if m.get("fyi") else ""
                lines.append(f"#{m['id']} From {m['from']} {tag}{note}:\n{m['text']}")
        picked_threads = list(dict.fromkeys(
            (m.get("thread") or "main") for m in picked if isinstance(m, dict)
        ))
        multi_thread = actor != BOSS and len(picked_threads) > 1
        head = (
            f"[Swarm] {len(picked)} new message(s) for {actor}"
            + (
                f" (threads: {', '.join(picked_threads)})" if multi_thread
                else (f" (thread: {thread_id})" if thread_id else "")
            )
            + f"\n[Authoritative Time] now = {now_iso}"
        )
        if actor == BOSS:
            tail = (
                "\nHandle this update now. Use swarm_send to assign/reply to teammates, "
                "swarm_report to share important updates with the user, or swarm_ask_user if a user decision is needed. "
                "Call swarm_end_turn when you are waiting on the team."
            )
        elif multi_thread:
            tail = (
                "\nHandle the updates above across their respective threads. When replying with swarm_send, "
                f"pass the matching `thread` id for each message (e.g. thread='{thread_id}'), then call swarm_end_turn."
            )
        else:
            tail = (
                f"\nDo your part for thread '{thread_id}'. When ready, call swarm_send (keeping thread='{thread_id}') "
                "to hand off directly to the next teammate (or to 'boss' if the whole task is complete or you are blocked), "
                "then call swarm_end_turn."
            )
        return head + "\n\n" + "\n\n".join(lines) + "\n" + tail

    def _last_reply(sid):
        try:
            rec = sessions.get(sid) or {}
            for msg in reversed(rec.get("messages") or []):
                if msg.get("role") == "assistant":
                    text = (msg.get("text") or "").strip()
                    if not text:
                        for turn in reversed(msg.get("turns") or []):
                            reply = (turn.get("reply") or "").strip()
                            if reply:
                                text = reply
                                break
                    if text:
                        return text[:20000]
        except Exception:
            pass
        return ""

    def _fail_unsubmitted_reflects(rids, reason):
        if not rids or reflections is None:
            return
        for rid in rids:
            item = reflections.records.get(rid)
            if item is not None and (item.get("status") == "submitting" or item.get("notify_error") == "submitting"):
                reflections.failed(item, reason, 0, 0)

    def _discard_assignment(slot, *, fail_reason="assignment discarded"):
        job = slot.pop("assignment", None)
        if job and job.get("reflect_ids"):
            _fail_unsubmitted_reflects(job["reflect_ids"], fail_reason)
        if slot.get("status") == "recovering":
            slot["status"] = "idle"

    def _clear_inbox(slot):
        slot["pending_inbox"] = []
        slot.pop("pending_overflow", None)
        _fail_unsubmitted_reflects(slot.pop("pending_reflects", None), "inbox cleared")
        _discard_assignment(slot)

    def _retry(team, actor, thread_id, slot, *, new_request):
        job = slot.get("assignment")
        if not job:
            return
        count = job.get("retries", 0)
        if count >= len(RECOVERY_DELAYS):
            _discard_assignment(slot)
            slot["status"] = "error"
            if actor != BOSS:
                err_msg = slot.get("error") or "unknown error"
                _mark_thread_blocked(team, thread_id, f"{actor}: {err_msg}")
                note = _add_message(
                    team, "system", BOSS,
                    f"Employee '{actor}' (thread '{thread_id}') failed after {count} retry attempts: {err_msg}. "
                    "Inspect with swarm_inspect, retry via swarm_send, or reassign.",
                    thread=thread_id or "main", kind="system", to_session=team["id"],
                )
                _enqueue_inbox(team["boss"], note["id"])
            return
        if new_request:
            job["request_id"] = uuid.uuid4().hex
        job["retries"] = count + 1
        job["retry_at"] = time.time() + RECOVERY_DELAYS[count]
        slot["status"] = "recovering"

    def _settle(team, actor, thread_id, slot, record):
        status = record.get("status") or "done"
        error = record.get("error") or ""
        finished_run_id = record.get("id") or slot.get("run_id")
        run_reflects = list(slot.pop("run_reflects", None) or [])
        job = slot.get("assignment")
        eff_tid = (job.get("thread") if isinstance(job, dict) else None) or thread_id or slot.get("thread") or "main"
        slot.update(
            status="idle",
            run_id=None,
            finished=time.time(),
            last_activity=time.time(),
            error=error[:300],
        )
        retryable = status == "interrupted" or (
            status == "error"
            and (error in WORKER_CRASH_ERRORS or error == EMPTY_REPLY or error.startswith(LLM_FAILED))
        )
        if retryable and slot.get("assignment") and team.get("enabled") and not team.get("paused"):
            _retry(team, actor, eff_tid, slot, new_request=True)
        else:
            if status == "done" and slot.get("assignment"):
                _mark_delivered(slot, slot["assignment"].get("msg_ids"))
            _discard_assignment(slot, fail_reason=error or status)
            if run_reflects and reflections is not None and finished_run_id:
                reply = _last_reply(slot["session"])
                reflections.finished(team["id"], finished_run_id, {**record, "source": REFLECT_SOURCE}, reply)
            if status == "error" and actor != BOSS and error:
                _mark_thread_blocked(team, eff_tid, f"{actor}: {error[:200]}")
                note = _add_message(
                    team, "system", BOSS,
                    f"Employee '{actor}' (thread '{eff_tid}') stopped with error: {error[:240]}.",
                    thread=eff_tid or "main", kind="system", to_session=team["id"],
                )
                _enqueue_inbox(team["boss"], note["id"])

    def _boss_can_wait(team):
        """True while the boss inbox holds only fresh FYIs, whether or not the team is idle.

        Any other message or the hold limit releases the whole inbox, so FYIs ride along
        with the next real wake and a result mislabelled as FYI cannot strand the team.
        """
        slot = team["boss"]
        inbox = set(slot.get("pending_inbox") or ())
        if not inbox or slot.get("assignment"):
            return False
        overflow = slot.get("pending_overflow") or {}
        queued = [m for m in team["messages"] if m["id"] in inbox]
        queued += [m for key, m in overflow.items() if int(key) in inbox]
        if not queued or not all(m.get("fyi") for m in queued):
            return False
        return time.time() - min(m["created"] for m in queued) < FYI_HOLD_SECONDS

    def _reserve(team, actor, thread_id, slot):
        job = slot.get("assignment")
        if job is None:
            inbox = slot["pending_inbox"]
            if not inbox:
                return None
            delivered = set(slot.get("delivered_ids") or ())
            overflow = slot.get("pending_overflow", {})
            recent = {m["id"]: m for m in team["messages"]}
            msg_ids = []
            picked = []
            picked_set = set()
            while inbox and len(picked) < INBOX_BATCH:
                mid = inbox.pop(0)
                if mid in delivered or mid in picked_set:
                    overflow.pop(str(mid), None)
                    continue
                msg = overflow.pop(str(mid), None) or recent.get(mid)
                if msg is None:
                    continue
                picked_set.add(mid)
                msg_ids.append(mid)
                picked.append(msg)
            if not picked:
                return None
            # A reflection's completion callback belongs to the run that sees it.
            count = sum(m["kind"] == "reflect" for m in picked)
            pending = slot.get("pending_reflects", [])
            reflect_ids = pending[:count]
            del pending[:count]
            eff_tid = thread_id
            if actor != BOSS:
                eff_tid = picked[-1].get("thread") or thread_id or slot.get("thread") or "main"
                slot["thread"] = eff_tid
                member = team["members"].get(actor)
                if member is not None:
                    member["last_thread"] = eff_tid
            job = slot["assignment"] = {
                "msg_ids": msg_ids,
                "thread": eff_tid,
                "text": _wake_text(actor, eff_tid, picked),
                "request_id": uuid.uuid4().hex,
                "retries": 0,
                "reflect_ids": reflect_ids,
            }
        slot["status"] = "starting"
        store.save()
        if store.persistence_error:
            slot["status"] = "idle"
            return None
        return job

    def _dispatch(team, actor, thread_id, slot, job):
        eff_tid = job.get("thread") or thread_id or slot.get("thread") or "main"
        text = job["text"]
        if job.get("retries"):
            text = (
                "[Swarm] Resume your interrupted work in this session. Check your previous steps and "
                "workspace files first so you do not duplicate already-completed actions.\n\n" + text
            )
        # Ensure latest member model/effort settings are synced before starting employee run.
        if actor != BOSS:
            member = team["members"].get(actor)
            if member:
                model, model_key, effort = _effective_member_model(team, member)
                if model or effort:
                    try:
                        _bind_session_model(slot["session"], model, model_key, effort)
                    except Exception:
                        pass
        try:
            record = runs.start(
                text,
                session_id=slot["session"],
                source=SOURCE,
                timeout=settings["turn_timeout"],
                request_id=job["request_id"],
            )
        except Exception as error:
            busy = _busy(slot["session"])
            with lock:
                slot["status"] = "idle"
                if not busy and slot.get("assignment") is job:
                    slot["error"] = str(error)[:300]
                    log.warning("swarm: wake of %s failed: %s", actor, error)
                    _retry(team, actor, eff_tid, slot, new_request=False)
            return

        with lock:
            cancelled = slot.get("assignment") is not job
            now = time.time()
            reflect_ids = list(job.get("reflect_ids") or [])
            if reflect_ids and reflections is not None:
                job["reflect_ids"] = []
                for rid in reflect_ids:
                    item = reflections.records.get(rid)
                    if item is not None:
                        reflections.submitted(item, record["id"])
                slot["run_reflects"] = reflect_ids
            if actor != BOSS:
                slot["thread"] = eff_tid
                member = team["members"].get(actor)
                if member is not None:
                    member["last_thread"] = eff_tid
            slot.update(
                status="running",
                run_id=record["id"],
                started=record.get("created") or now,
                last_activity=now,
                finished=None,
                error="",
            )
            slot["runs"] = (slot.get("runs") or 0) + 1
            if record.get("status") == "cancelling":
                _discard_assignment(slot)
            elif record.get("status", "running") != "running":
                _settle(team, actor, eff_tid, slot, record)
        if cancelled and record.get("status", "running") == "running":
            try:
                runs.cancel(record["id"])
            except Exception:
                log.warning("swarm: cannot cancel late start %s", record["id"], exc_info=True)

    def _pump():
        dirty = False
        with lock:
            candidates = []
            workers = []
            for team in teams.values():
                if not team.get("enabled") or team.get("paused"):
                    continue
                boss = team["boss"]
                if boss.get("pending_inbox") or boss.get("assignment"):
                    candidates.append((team, BOSS, None, boss))
                for m in team["members"].values():
                    if m.get("removed"):
                        continue
                    slot = _member_slot(m)
                    if slot is None or slot.get("status") in ("running", "starting"):
                        continue
                    if slot.get("pending_inbox") or slot.get("assignment"):
                        tid = slot.get("thread") or m.get("last_thread") or "main"
                        workers.append((team, m["name"], tid, slot))
            # Boss sessions don't consume worker capacity. Give the next free
            # slot to a new or long-idle worker before repeating a busy inbox.
            workers.sort(key=lambda item: item[3].get("finished") or 0)
            candidates.extend(workers)
        full_teams = set()
        for team, actor, tid, slot in candidates:
            with lock:
                if stop.is_set() or not team.get("enabled") or team.get("paused"):
                    continue
                if slot.get("status") in ("running", "starting"):
                    continue
                job = slot.get("assignment")
                if not (slot.get("pending_inbox") or job):
                    continue
                if job and job.get("retry_at", 0) > time.time():
                    continue
                if actor == BOSS:
                    # User messages always take priority over background [Swarm] wakes.
                    if _user_waiting(slot["session"]):
                        continue
                    if _boss_can_wait(team):
                        continue
                else:
                    # A completion wakes another pass. Don't recount a saturated
                    # team for every remaining queued thread in this pass.
                    if team["id"] in full_teams:
                        continue
                    occupied = ("running", "starting")
                    if _worker_count(team, occupied) >= settings["max_concurrent"]:
                        full_teams.add(team["id"])
                        continue
                    if sum(_worker_count(t, occupied) for t in teams.values()) >= settings["global_max"]:
                        break
                if _busy(slot["session"]):
                    continue
                job = _reserve(team, actor, tid, slot)
            if job is not None:
                _dispatch(team, actor, tid, slot, job)
                dirty = True
        if dirty:
            _publish()

    def _reconcile():
        dirty = False
        with lock:
            if stop.is_set():
                return
            active = []
            for team in teams.values():
                if team["boss"].get("status") == "running" and team["boss"].get("run_id"):
                    active.append((team["id"], BOSS, None, team["boss"]["run_id"]))
                for m in team["members"].values():
                    slot = _member_slot(m)
                    if slot is not None and slot.get("status") == "running" and slot.get("run_id"):
                        tid = slot.get("thread") or m.get("last_thread") or "main"
                        active.append((team["id"], m["name"], tid, slot["run_id"]))
        for team_id, actor, tid, rid in active:
            try:
                record = runs.get(rid)
            except ValueError as error:
                record = {"status": "error", "error": str(error)}
            except Exception:
                continue
            with lock:
                team = teams.get(team_id)
                if stop.is_set() or not team:
                    continue
                slot = team["boss"] if actor == BOSS else _member_slot(team["members"].get(actor))
                if not slot or slot.get("run_id") != rid or slot.get("status") != "running":
                    continue
                if record.get("status") == "cancelling":
                    if slot.get("assignment"):
                        _discard_assignment(slot)
                        dirty = True
                elif record.get("status") != "running":
                    _settle(team, actor, tid, slot, record)
                    dirty = True
        if dirty:
            _publish()

    def _check_schedules_and_stalls():
        now = time.time()
        dirty = False
        with lock:
            for team in teams.values():
                if not team.get("enabled") or team.get("paused"):
                    continue
                # 1. Due schedules
                for sch in team.get("schedules") or []:
                    if not sch.get("enabled"):
                        continue
                    if now >= (sch.get("next_run") or 0):
                        interval = max(10, int(sch.get("interval_seconds") or 3600))
                        sch["last_run"] = now
                        sch["next_run"] = now + interval
                        sch["runs"] = (sch.get("runs") or 0) + 1
                        sch_tid = sch.get("thread") or "main"
                        target, target_slot = BOSS, team["boss"]
                        member = team["members"].get(sch.get("target") or BOSS)
                        if member is not None and not member.get("removed"):
                            _ensure_thread(team, sch_tid)
                            target_slot = _ensure_employee_slot(team, member, sch_tid)
                            target = member["name"]
                        note = _add_message(
                            team, "system", target,
                            f"[{sch['title']}] {sch['prompt']}",
                            thread=sch_tid, kind="schedule", to_session=target_slot["session"],
                        )
                        _enqueue_inbox(target_slot, note["id"])
                        dirty = True
                # 2. Genuine stalls (based on real run activity, not message posts)
                for m in team["members"].values():
                    if m.get("removed"):
                        continue
                    slot = _member_slot(m)
                    if slot is None:
                        continue
                    rid = slot.get("run_id")
                    if slot.get("status") != "running" or not rid or slot.get("stall_warned_run") == rid:
                        continue
                    last_act = slot.get("last_activity") or slot.get("started") or now
                    if now - last_act > settings["stall_warn"]:
                        tid = slot.get("thread") or m.get("last_thread") or "main"
                        slot["stall_warned_run"] = rid
                        note = _add_message(
                            team, "system", BOSS,
                            f"Possible stall: employee '{m['name']}' (thread '{tid}') has had no run activity "
                            f"for {int(now - last_act)}s. Use swarm_inspect or swarm_cancel if needed.",
                            thread=tid, kind="system", to_session=team["id"],
                        )
                        _enqueue_inbox(team["boss"], note["id"])
                        dirty = True
        if dirty:
            _publish()

    def _drain_reflections():
        if reflections is None or reflections.closed:
            return
        dirty = False
        with lock:
            for team in teams.values():
                if not team.get("enabled") or team.get("paused"):
                    continue
                item = reflections.ready(team["id"])
                if item is None:
                    continue
                is_err = item.get("notify_error") == "pending"
                tid = "main" if is_err else (item.get("thread") or "main")
                wanted = BOSS if is_err else (item.get("target") or BOSS)
                target = BOSS
                target_slot = team["boss"]
                if wanted != BOSS:
                    member = team["members"].get(wanted)
                    if member is not None and not member.get("removed"):
                        existing = _member_slot(member)
                        if existing is not None and (
                            existing.get("status") in ("running", "starting")
                            or existing.get("assignment") is not None
                            or existing.get("pending_reflects")
                            or _busy(existing["session"])
                        ):
                            continue
                        _ensure_thread(team, tid)
                        target_slot = _ensure_employee_slot(team, member, tid)
                        target = member["name"]
                if (target_slot.get("status") in ("running", "starting")
                        or target_slot.get("assignment") is not None
                        or target_slot.get("pending_reflects")
                        or _busy(target_slot["session"])):
                    continue
                raw_text = reflections.claim(item)
                if raw_text.startswith("[Conductor event"):
                    raw_text = "[Swarm reflect" + raw_text[len("[Conductor event"):]
                note = _add_message(
                    team, "system", target,
                    raw_text,
                    thread=tid, kind="reflect", to_session=target_slot["session"],
                )
                _enqueue_inbox(target_slot, note["id"])
                target_slot.setdefault("pending_reflects", []).append(item["id"])
                dirty = True
        if dirty:
            _publish()

    def _wake_from_reflect(_parent):
        wake.set()

    def _monitor():
        # Coalesce bursts, but keep maintenance on a fixed cadence under load.
        deadline = time.monotonic() + 2.0
        while not stop.is_set():
            wake.wait(max(0.0, deadline - time.monotonic()))
            wake.clear()
            if stop.is_set():
                return
            try:
                if time.monotonic() >= deadline:
                    deadline = time.monotonic() + 2.0
                    _reconcile()
                    _check_schedules_and_stalls()
                _drain_reflections()
                _pump()
            except Exception:
                log.warning("swarm: monitor failed", exc_info=True)

    # ---- core operations (RPC + Web) -------------------------------------
    def _require_team(sid, *, boss_only=False):
        with lock:
            team, actor, tid, slot = _locate(sid)
        if team is None or not team.get("enabled"):
            raise RuntimeError("this session is not part of an active swarm")
        if boss_only and actor != BOSS:
            raise RuntimeError("only the boss can perform this action")
        return team, actor, tid, slot

    def _public_roster(team):
        rows = []
        for m in team["members"].values():
            if m.get("removed"):
                continue
            slot = _member_slot(m)
            st = (slot.get("status") or "idle") if slot is not None else "idle"
            running = 1 if st == "running" else 0
            pending = len(slot.get("pending_inbox") or []) if slot is not None else 0
            cur_tid = (slot.get("thread") if slot is not None else None) or m.get("last_thread") or "main"
            cur_title = (team["threads"].get(cur_tid) or {}).get("title") or cur_tid
            threads = []
            if slot is not None:
                threads.append({
                    "thread": cur_tid,
                    "title": cur_title,
                    "session": slot["session"],
                    "status": st,
                    "runs": slot.get("runs") or 0,
                    "error": slot.get("error") or "",
                    "started": slot.get("started"),
                    "finished": slot.get("finished"),
                })
            rows.append({
                "name": m["name"],
                "role": m.get("role") or "",
                "summary": m.get("summary") or "",
                "model": m.get("model"),
                "model_key": m.get("model_key"),
                "effort": m.get("effort"),
                "sop_file": m.get("sop_file") or "",
                "notes_file": m.get("notes_file") or "",
                "session": slot["session"] if slot is not None else None,
                "runs": (slot.get("runs") or 0) if slot is not None else 0,
                "error": (slot.get("error") or "") if slot is not None else "",
                "started": slot.get("started") if slot is not None else None,
                "finished": slot.get("finished") if slot is not None else None,
                "status": st if st != "idle" else ("queued" if pending else "idle"),
                "running_threads": running,
                "pending": pending,
                "threads": threads,
                "last_thread": cur_tid if slot is not None else m.get("last_thread"),
            })
        return rows

    def _normalize_checklist(raw):
        if not isinstance(raw, list):
            return []
        out = []
        seen = set()
        for idx, item in enumerate(raw[:MAX_CHECKLIST]):
            if isinstance(item, str):
                text = item.strip()[:160]
                if not text:
                    continue
                cid = f"c{idx + 1}"
                done = False
            elif isinstance(item, dict):
                text = str(item.get("text") or "").strip()[:160]
                if not text:
                    continue
                cid = str(item.get("id") or f"c{idx + 1}").strip()[:32] or f"c{idx + 1}"
                done = bool(item.get("done"))
            else:
                continue
            while cid in seen:
                cid = f"{cid}_{len(seen) + 1}"
            seen.add(cid)
            out.append({"id": cid, "text": text, "done": done})
        return out

    def _public_threads(team):
        counts = {}
        last_msg = {}
        pipelines = {}
        participants = {}
        msg_thread = {}
        for msg in team.get("messages") or []:
            tid = msg.get("thread") or "main"
            if msg.get("id") is not None:
                msg_thread[msg["id"]] = tid
            counts[tid] = counts.get(tid, 0) + 1
            kind = msg.get("kind") or "message"
            if kind != "system" or tid not in last_msg:
                last_msg[tid] = {
                    "id": msg.get("id"),
                    "from": msg.get("from") or "",
                    "to": msg.get("to") or "",
                    "text": (msg.get("text") or "")[:240],
                    "kind": kind,
                    "created": msg.get("created") or 0,
                }
            if kind == "message":
                chain = pipelines.setdefault(tid, [])
                for actor in (msg.get("from"), msg.get("to")):
                    if actor and actor not in (BOSS, "user", "system") and actor not in chain:
                        chain.append(actor)
            if kind in ("message", "reflect"):
                part = participants.setdefault(tid, [])
                for actor in (msg.get("from"), msg.get("to")):
                    if actor and actor not in (BOSS, "user", "system") and actor not in part:
                        part.append(actor)
        for tid, tinfo in team["threads"].items():
            part = participants.setdefault(tid, [])
            for name in tinfo.get("members") or ():
                if name and name not in part:
                    part.append(name)
        active_members = {
            m["name"]: m for m in team["members"].values()
            if not m.get("removed") and _member_slot(m) is not None
        }
        pending_by_member_tid = {}
        for name, m in active_members.items():
            slot = _member_slot(m)
            overflow = slot.get("pending_overflow") or {}
            per_tid = {}
            for mid in slot.get("pending_inbox") or ():
                mtid = (overflow.get(str(mid)) or {}).get("thread") or msg_thread.get(mid) or slot.get("thread") or "main"
                per_tid[mtid] = per_tid.get(mtid, 0) + 1
                part = participants.setdefault(mtid, [])
                if name not in part:
                    part.append(name)
            pending_by_member_tid[name] = per_tid
            active_tid = slot.get("thread")
            if active_tid and slot.get("status") in ("running", "starting", "recovering", "error"):
                part = participants.setdefault(active_tid, [])
                if name not in part:
                    part.append(name)
        by_thread = {}
        for tid, names in participants.items():
            for name in names:
                m = active_members.get(name)
                if m is None:
                    continue
                slot = _member_slot(m)
                on_this_thread = (slot.get("thread") or m.get("last_thread") or "main") == tid
                slot_status = slot.get("status") or "idle"
                pend = (pending_by_member_tid.get(name) or {}).get(tid, 0)
                member_status = slot_status if on_this_thread else ("queued" if pend else "idle")
                by_thread.setdefault(tid, []).append({
                    "name": m["name"],
                    "role": m.get("role") or "",
                    "status": member_status,
                    "session": slot["session"],
                    "runs": slot.get("runs") or 0,
                    "error": (slot.get("error") or "") if on_this_thread else "",
                    "pending": pend,
                })
        rows = []
        for t in sorted(team["threads"].values(), key=lambda x: x.get("updated", 0), reverse=True):
            tid = t["id"]
            members = by_thread.get(tid) or []
            member_map = {item["name"]: item for item in members}
            chain = [name for name in (pipelines.get(tid) or []) if name in member_map]
            for item in members:
                if item["name"] not in chain:
                    chain.append(item["name"])
            running_member = next((item["name"] for item in members if item["status"] in ("running", "starting")), None)
            lm = last_msg.get(tid)
            current_owner = running_member or (lm["to"] if lm and lm.get("to") in member_map else (chain[-1] if chain else None))
            running_count = sum(1 for item in members if item["status"] in ("running", "starting"))
            error_count = sum(1 for item in members if item["status"] == "error")
            raw_status = t.get("status")
            if raw_status in THREAD_STATUSES:
                status = raw_status
            elif t.get("escalated") or error_count > 0:
                status = "blocked"
            else:
                status = "in_progress"
            rows.append({
                "id": tid,
                "title": t.get("title") or tid,
                "status": status,
                "note": t.get("note") or "",
                "checklist": list(t.get("checklist") or []),
                "created": t.get("created") or 0,
                "updated": t.get("updated") or 0,
                "completed_at": t.get("completed_at"),
                "waiting_on": t.get("waiting_on") or "",
                "resume_when": t.get("resume_when") or "",
                "peer_hops": t.get("peer_hops") or 0,
                "escalated": bool(t.get("escalated")),
                "explicit_status": raw_status in THREAD_STATUSES,
                "members": members,
                "pipeline": chain,
                "current_owner": current_owner,
                "running_count": running_count,
                "error_count": error_count,
                "message_count": counts.get(tid, 0),
                "last_message": lm,
            })
        return rows

    def toggle(body):
        sid = _sid(body)
        enabled = bool(body.get("enabled", True))
        with lock:
            # Refuse enabling on an employee child session.
            t_any, actor, _, _ = _locate_any(sid)
            if t_any is not None and actor != BOSS:
                raise ValueError("cannot toggle swarm mode on an employee session")
            team = teams.get(sid)
            if team is None:
                if not enabled:
                    return {"enabled": False}
                rec = {}
                try:
                    rec = sessions.get(sid, light=True) or {}
                except Exception:
                    pass
                team = teams[sid] = _new_team(sid, rec.get("workspace") or "")
                _ensure_team_files(team)
            else:
                team["enabled"] = enabled
                if enabled:
                    team["paused"] = False
                    if not team.get("workspace"):
                        try:
                            rec = sessions.get(sid, light=True) or {}
                            team["workspace"] = rec.get("workspace") or ""
                            if team["workspace"] and team.get("team_dir") and not Path(team["team_dir"]).exists():
                                team["team_dir"] = ""
                        except Exception:
                            pass
                    _ensure_team_files(team)
                elif reflections is not None:
                    reflections.stop_parent(sid, "Swarm mode turned off")
        _publish()
        if enabled:
            wake.set()
        return {"enabled": enabled}

    def pause(body):
        sid = _sid(body)
        paused = bool(body.get("paused", True))
        with lock:
            team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            team["paused"] = paused
        _publish()
        if not paused:
            wake.set()
        return {"paused": paused}

    def role_info(body):
        sid = _sid(body)
        with lock:
            team, actor, tid, _ = _locate(sid)
            if team is None or not team.get("enabled"):
                return {"role": None}
            root = _ensure_team_files(team)
            rules_path = root / "RULES.md"
            rules_text = _read_text(rules_path, limit=RULES_LIMIT)
            roster = [
                {"name": m["name"], "role": m.get("role", ""), "summary": m.get("summary", ""),
                 "model": m.get("model"),
                 "status": "running" if (_member_slot(m) or {}).get("status") == "running" else "idle"}
                for m in team["members"].values() if not m.get("removed")
            ]
            base = {
                "role": "boss" if actor == BOSS else "member",
                "name": actor,
                "team_dir": str(root),
                "rules_path": str(rules_path),
                "rules": rules_text,
                "members": roster,
                "server_time": _host_now_iso(),
                "server_epoch": time.time(),
                "threads": [
                    {
                        "id": t["id"],
                        "title": t.get("title") or t["id"],
                        "status": t.get("status") if t.get("status") in THREAD_STATUSES else ("blocked" if t.get("escalated") else "in_progress"),
                        **{k: t[k] for k in ("waiting_on", "resume_when") if t.get(k)},
                        **({"note": t["note"][:160]} if t.get("note") else {}),
                    }
                    for t in sorted(team["threads"].values(), key=lambda x: x.get("updated", 0), reverse=True)[:16]
                ],
            }
            if actor == BOSS:
                base["schedules"] = [
                    {"id": s["id"], "title": s["title"], "interval_seconds": s["interval_seconds"],
                     "target": s.get("target") or BOSS, "thread": s.get("thread") or "main",
                     "enabled": s.get("enabled", True)}
                    for s in team.get("schedules") or []
                ]
                base["reflections"] = [
                    {"id": r["id"], "title": r.get("title", ""), "target": r.get("target") or BOSS,
                     "thread": r.get("thread") or "main", "interval": r.get("interval", 5),
                     "status": r.get("status", ""), "triggers": r.get("triggers", 0)}
                    for r in (reflections.listing(team["id"]) if reflections is not None else [])
                ]
                base["pending_questions"] = [
                    {"id": q["id"], "question": q["question"]}
                    for q in team.get("questions") or [] if q.get("status") == "pending"
                ]
            else:
                member = team["members"][actor]
                sop_path = root / "roles" / f"{_safe_slug(actor)}.md"
                notes_path = root / "notes" / f"{_safe_slug(actor)}.md"
                base.update(
                    thread=tid or "main",
                    member_role=member.get("role") or "",
                    summary=member.get("summary") or "",
                    sop_path=str(sop_path),
                    sop=_read_text(sop_path, limit=SOP_LIMIT + SOP_HEADER_ROOM),
                    notes_path=str(notes_path),
                    notes=_read_text(notes_path, limit=NOTES_LIMIT),
                )
            return base

    def hire(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        name = _validate_name(body.get("name"))
        role = _text(body, "role", required=True, limit=120)
        sop = _sop_text(body)
        summary = _text(body, "summary", required=False, limit=300) or role
        model_info = _resolve_model(body.get("model")) if body.get("model") else {"model": None, "model_key": None}
        effort = _resolve_effort(body.get("effort")) if body.get("effort") else None
        with lock:
            existing = team["members"].get(name)
            if existing and not existing.get("removed"):
                raise ValueError(f"employee {name!r} already exists; use swarm_update_member to update them")
            root = _ensure_team_files(team)
            slug = _safe_slug(name)
            sop_path = root / "roles" / f"{slug}.md"
            notes_path = root / "notes" / f"{slug}.md"
            _write_text(sop_path, f"# {name} ({role})\n\n{sop}\n")
            if not notes_path.exists():
                _write_text(notes_path, f"# {name} — Personal Notes\n\nRecord reusable lessons and tips here.\n")
            team["members"][name] = {
                "name": name,
                "role": role,
                "summary": summary,
                "model": model_info["model"],
                "model_key": model_info["model_key"],
                "effort": effort,
                "removed": False,
                "created": time.time(),
                "sop_file": str(sop_path),
                "notes_file": str(notes_path),
                "slot": None,
                "last_thread": None,
            }
            _add_message(
                team, BOSS, "system",
                f"Hired {name} ({role})"
                + (f" · model: {model_info['model']}" if model_info["model"] else "")
                + (f" · effort: {effort}" if effort else ""),
                thread="main", kind="system", from_session=team["id"],
            )
        _publish()
        return {"ok": True, "name": name, "role": role, "model": model_info["model"], "effort": effort,
                "sop_file": str(sop_path), "notes_file": str(notes_path), **_sop_hint(team, sop)}

    def _reset_member_session_locked(team, member):
        old_slot = _member_slot(member)
        old_sid = None
        if old_slot is not None:
            if old_slot.get("status") in ("running", "starting") or _busy(old_slot["session"]):
                raise RuntimeError(f"cannot reset session while employee {member['name']!r} is running")
            old_sid = old_slot["session"]
            _discard_assignment(old_slot, fail_reason="session reset")
        tid = (old_slot.get("thread") if old_slot is not None else None) or member.get("last_thread") or "main"
        new_sid = _create_employee_session(team, member)
        new_slot = _new_slot(new_sid, thread=tid)
        if old_slot is not None:
            if old_slot.get("pending_inbox"):
                new_slot["pending_inbox"] = list(old_slot["pending_inbox"])
            if old_slot.get("pending_overflow"):
                new_slot["pending_overflow"] = dict(old_slot["pending_overflow"])
            if old_slot.get("pending_reflects"):
                new_slot["pending_reflects"] = list(old_slot["pending_reflects"])
            if old_slot.get("delivered_ids"):
                new_slot["delivered_ids"] = list(old_slot["delivered_ids"])
        member["slot"] = new_slot
        if old_sid and old_sid != new_sid:
            for msg in team["messages"]:
                if msg.get("from_session") == old_sid:
                    msg["from_session"] = new_sid
                if msg.get("to_session") == old_sid:
                    msg["to_session"] = new_sid
        _add_message(
            team, BOSS, "system",
            f"Reset session for {member['name']} (fresh context)",
            thread="main", kind="system", from_session=team["id"],
        )
        return old_sid, new_sid

    def update_member(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        doomed = []
        with lock:
            member = _resolve_member(team, body.get("name"))
            if member is None:
                raise ValueError(f"unknown employee {body.get('name')!r}")
            changed = []
            hint = {}
            if body.get("role") is not None:
                member["role"] = _text(body, "role", required=True, limit=120)
                changed.append("role")
            if body.get("summary") is not None:
                member["summary"] = _text(body, "summary", required=True, limit=300)
                changed.append("summary")
            if body.get("sop") is not None:
                sop = _sop_text(body)
                hint = _sop_hint(team, sop)
                root = _ensure_team_files(team)
                sop_path = root / "roles" / f"{_safe_slug(member['name'])}.md"
                _write_text(sop_path, f"# {member['name']} ({member['role']})\n\n{sop}\n")
                member["sop_file"] = str(sop_path)
                changed.append("sop")
            model_changed = False
            if "model" in body:
                minfo = _resolve_model(body.get("model"))
                member["model"] = minfo["model"]
                member["model_key"] = minfo["model_key"]
                model_changed = True
                changed.append("model")
            if "effort" in body:
                member["effort"] = _resolve_effort(body.get("effort"))
                model_changed = True
                changed.append("effort")
            reset_req = bool(body.get("reset_session"))
            if not changed and not reset_req:
                raise ValueError("nothing to update: pass role, summary, sop, model, effort or reset_session")
            if reset_req:
                old_sid, _ = _reset_member_session_locked(team, member)
                if old_sid:
                    doomed.append(old_sid)
                changed.append("session_reset")
            elif model_changed:
                _sync_member_model_to_idle_sessions(team, member)
            slot = _member_slot(member)
            new_sid = slot["session"] if slot is not None else None
        if doomed:
            _purge_sessions(doomed)
        _publish()
        if doomed:
            wake.set()
        return {"ok": True, "name": member["name"], "updated": changed,
                "model": member.get("model"), "effort": member.get("effort"),
                "session": new_sid, **hint}

    def reset_session(body):
        sid = _sid(body)
        with lock:
            team, actor, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            if body.get("_rpc") and (not team.get("enabled") or actor != BOSS):
                raise RuntimeError("only the boss can reset an employee session")
            member = _resolve_member(team, body.get("name") or body.get("member"))
            if member is None:
                raise ValueError(f"unknown employee {(body.get('name') or body.get('member'))!r}")
            old_sid, new_sid = _reset_member_session_locked(team, member)
            mname = member["name"]
        if old_sid:
            _purge_sessions([old_sid])
        _publish()
        wake.set()
        return {"ok": True, "name": mname, "session": new_sid}

    def _purge_sessions(sids):
        """Delete the child chats of a dismissed employee once their runs have stopped."""
        if not sids:
            return

        def work():
            pending = list(sids)
            for _ in range(60):
                left = []
                for sid in pending:
                    try:
                        sessions.change("delete", sid)
                    except RuntimeError:
                        left.append(sid)  # run still winding down; retry
                    except Exception:
                        log.debug("swarm: purge %s failed", sid, exc_info=True)
                pending = left
                if not pending:
                    break
                time.sleep(0.5)

        threading.Thread(target=work, name="swarm-purge", daemon=True).start()

    def fire(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        to_cancel = []
        with lock:
            member = _resolve_member(team, body.get("name"))
            if member is None:
                raise ValueError(f"unknown employee {body.get('name')!r}")
            member["removed"] = True
            slot = _member_slot(member)
            doomed = [slot["session"]] if slot is not None else []
            if slot is not None:
                _clear_inbox(slot)
                if slot.get("status") == "running" and slot.get("run_id"):
                    to_cancel.append(slot["run_id"])
                slot["status"] = "idle"
            if reflections is not None:
                for item in reflections.records.values():
                    if item.get("parent") == team["id"] and item.get("target") == member["name"]:
                        item["target"] = BOSS
            for sch in team.get("schedules") or []:
                if sch.get("target") == member["name"]:
                    sch["target"] = BOSS
            _add_message(team, BOSS, "system", f"Removed employee {member['name']}",
                         thread="main", kind="system", from_session=team["id"])
        for rid in to_cancel:
            try:
                runs.cancel(rid)
            except Exception:
                pass
        _purge_sessions(doomed)
        _publish()
        return {"ok": True, "removed": member["name"]}

    def send_message(body):
        sid = _sid(body)
        team, sender, sender_tid, _ = _require_team(sid)
        target_raw = _text(body, "to", required=True, limit=MAX_NAME)
        text = _text(body, "message", required=True, limit=MAX_TEXT)
        raw_thread = body.get("thread")
        thread_title = _text(body, "thread_title", required=False, limit=80) if body.get("thread_title") else None

        with lock:
            if raw_thread is not None and str(raw_thread).strip():
                tid = _clean_thread(raw_thread)
            elif sender_tid:
                tid = sender_tid
            else:
                tid = "main"
            tinfo = _ensure_thread(team, tid, title=thread_title)
            if sender != BOSS:
                _record_thread_member(team, tid, sender)
            if tinfo.get("status") in (None, "todo", "done") or (sender == BOSS and tinfo.get("status") in ("blocked", "waiting")):
                tinfo["status"] = "in_progress"
                tinfo["waiting_on"] = tinfo["resume_when"] = ""
                tinfo["completed_at"] = None
                if tinfo.get("auto_note"):
                    tinfo["note"] = ""
                    tinfo["auto_note"] = False

            if target_raw.lower() in (BOSS, "coordinator"):
                if sender == BOSS:
                    raise ValueError("boss cannot send a message to boss; pick an employee name")
                target_name = BOSS
                target_slot = team["boss"]
                tinfo["peer_hops"] = 0
                tinfo["escalated"] = False
            else:
                member = _resolve_member(team, target_raw)
                if member is None:
                    avail = ", ".join(m["name"] for m in team["members"].values() if not m.get("removed"))
                    raise ValueError(f"unknown employee {target_raw!r}; active team: {avail or '(none — hire someone first)'}")
                if member["name"] == sender:
                    raise ValueError("cannot send a message to yourself")
                target_name = member["name"]
                target_slot = _ensure_employee_slot(team, member, tid)
                if sender == BOSS:
                    tinfo["peer_hops"] = 0
                    tinfo["escalated"] = False
                else:
                    tinfo["peer_hops"] = (tinfo.get("peer_hops") or 0) + 1

            entry = _add_message(
                team, sender, target_name, text,
                thread=tid, kind="message",
                from_session=sid, to_session=target_slot["session"],
            )
            fyi = target_name == BOSS and str(body.get("fyi") or "").strip().lower() in ("true", "1", "yes")
            if fyi:
                entry["fyi"] = True
            _enqueue_inbox(target_slot, entry["id"])

            # Anti-ping-pong guardrail: alert boss if employees loop too many hops without boss.
            if (sender != BOSS and target_name != BOSS
                    and tinfo["peer_hops"] >= settings["max_peer_hops"]
                    and not tinfo.get("escalated")):
                tinfo["escalated"] = True
                _mark_thread_blocked(
                    team, tid,
                    f"Reached {tinfo['peer_hops']} employee handoffs ({sender} -> {target_name})",
                )
                warn = _add_message(
                    team, "system", BOSS,
                    f"Thread '{tid}' has reached {tinfo['peer_hops']} consecutive employee-to-employee messages "
                    f"(latest: {sender} -> {target_name}). Check swarm_roster / swarm_inspect in case they are looping.",
                    thread=tid, kind="system", to_session=team["id"],
                )
                _enqueue_inbox(team["boss"], warn["id"])

        _publish_inbox()
        return {
            "ok": True,
            "id": entry["id"],
            "thread": tid,
            "to": target_name,
            "to_session": target_slot["session"],
            **({"fyi": True} if fyi else {}),
        }

    def report_to_user(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        text = _text(body, "text", required=True, limit=MAX_TEXT)
        with lock:
            entry = _add_message(team, BOSS, "user", text, thread="main", kind="report", from_session=team["id"])
        _publish()
        return {"ok": True, "id": entry["id"], "delivered": True}

    def ask_user(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        question = _text(body, "question", required=True, limit=4000)
        raw_opts = body.get("options")
        options = []
        if isinstance(raw_opts, list):
            for opt in raw_opts[:8]:
                s = str(opt or "").strip()
                if s:
                    options.append(s[:200])
        with lock:
            team["q_seq"] = team.get("q_seq", 0) + 1
            qid = f"q{team['q_seq']}"
            item = {
                "id": qid,
                "question": question,
                "options": options,
                "status": "pending",
                "answer": None,
                "created": time.time(),
                "answered_at": None,
            }
            team["questions"].append(item)
            _add_message(team, BOSS, "user", question, thread="main", kind="question", from_session=team["id"])
        _publish()
        return {
            "ok": True,
            "question_id": qid,
            "note": "Question posted to the user without pausing teammates. You will be woken when the user replies.",
        }

    def _question_ids(body):
        ids = []
        raw_many = body.get("question_ids")
        if isinstance(raw_many, list):
            for item in raw_many:
                s = str(item or "").strip()
                if s and s not in ids:
                    ids.append(s[:40])
        raw_one = str(body.get("question_id") or "").strip()
        if raw_one and raw_one not in ids:
            ids.append(raw_one[:40])
        return ids

    def _mark_questions(team, targets, *, status, answer, kind="answer", actor="user", wake_boss=False):
        now = time.time()
        ids = []
        summaries = []
        for q in targets:
            q["status"] = status
            q["answer"] = answer
            q["answered_at"] = now
            ids.append(q["id"])
            summaries.append((q["id"], q.get("question") or ""))
        if not ids:
            return []
        if kind == "answer":
            if len(summaries) == 1:
                qid, qtext = summaries[0]
                body_text = f"Answer to {qid} ({qtext[:160]}):\n{answer}"
            else:
                header = ", ".join(ids)
                lines = [f"- {qid}: {qtext[:120]}" for qid, qtext in summaries]
                body_text = f"Answer to {header}:\n" + "\n".join(lines) + f"\n\n{answer}"
            note = _add_message(
                team, actor, BOSS, body_text,
                thread="main", kind="answer", to_session=team["id"],
            )
            if wake_boss:
                _enqueue_inbox(team["boss"], note["id"])
        else:
            label = "Resolved" if status == "resolved" else "Dismissed"
            suffix = f" ({answer[:160]})" if answer else ""
            _add_message(
                team, actor, "system",
                f"{label} question(s): {', '.join(ids)}{suffix}",
                thread="main", kind="system",
                from_session=team["id"] if actor == BOSS else None,
            )
        return ids

    def _auto_resolve_from_user_text(team, text, *, source=""):
        clean = str(text or "").strip()
        if not clean or clean.startswith("[Swarm]"):
            return []
        pending = [q for q in team.get("questions") or [] if q.get("status") == "pending"]
        if not pending:
            return []
        refs = {m.lower() for m in QUESTION_REF.findall(clean)}
        matched = [q for q in pending if str(q.get("id") or "").lower() in refs]
        if not matched and str(source or "").startswith("channel:") and len(pending) == 1:
            matched = pending
        if not matched:
            return []
        return _mark_questions(team, matched, status="answered", answer=clean[:4000], kind="answer", actor="user", wake_boss=False)

    def answer_question(body):
        sid = _sid(body)
        ids = _question_ids(body)
        resolve_all = bool(body.get("all"))
        silent = bool(body.get("silent"))
        if not ids and not resolve_all:
            raise ValueError("question_id is required")
        answer = _text(body, "answer", required=not silent, limit=4000) or "(answered in chat)"
        with lock:
            team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            questions = team.get("questions") or []
            if resolve_all:
                targets = [q for q in questions if q.get("status") == "pending"]
                if not targets and not silent:
                    raise ValueError("no pending questions to answer")
            else:
                by_id = {q["id"]: q for q in questions}
                targets = []
                for qid in ids:
                    q = by_id.get(qid)
                    if q is None:
                        if silent:
                            continue
                        raise ValueError(f"unknown question {qid!r}")
                    if q.get("status") != "pending":
                        if silent:
                            continue
                        raise ValueError(f"question {qid!r} is already {q.get('status')}")
                    targets.append(q)
            answered_ids = _mark_questions(
                team, targets, status="answered", answer=answer,
                kind="answer", actor="user", wake_boss=not silent,
            )
        if silent:
            if answered_ids:
                _publish()
        else:
            _publish_inbox()
        res = {"ok": True, "question_id": answered_ids[0] if answered_ids else (ids[0] if ids else "")}
        if len(answered_ids) > 1 or "question_ids" in body or resolve_all or silent:
            res["question_ids"] = answered_ids
        return res

    def dismiss_question(body):
        sid = _sid(body)
        ids = _question_ids(body)
        dismiss_all = bool(body.get("all"))
        if not ids and not dismiss_all:
            raise ValueError("question_id or all=true is required")
        reason = _text(body, "reason", required=False, limit=400) or "Dismissed by user"
        with lock:
            team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            questions = team.get("questions") or []
            if dismiss_all:
                targets = [q for q in questions if q.get("status") == "pending"]
            else:
                want = set(ids)
                targets = [q for q in questions if q.get("id") in want and q.get("status") == "pending"]
            dismissed = _mark_questions(
                team, targets, status="dismissed", answer=reason,
                kind="system", actor="user", wake_boss=False,
            )
        if dismissed:
            _publish()
        return {"ok": True, "dismissed": dismissed}

    def resolve_question(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        ids = _question_ids(body)
        resolve_all = bool(body.get("all"))
        if not ids and not resolve_all:
            raise ValueError("question_id, question_ids, or all=true is required")
        resolution = _text(body, "resolution", required=False, limit=400) or "Resolved by boss"
        with lock:
            questions = team.get("questions") or []
            if resolve_all:
                targets = [q for q in questions if q.get("status") == "pending"]
            else:
                want = set(ids)
                targets = [q for q in questions if q.get("id") in want and q.get("status") == "pending"]
            resolved = _mark_questions(
                team, targets, status="resolved", answer=resolution,
                kind="system", actor=BOSS, wake_boss=False,
            )
        if resolved:
            _publish()
        return {"ok": True, "resolved": resolved}

    def schedule_op(body):
        sid = _sid(body)
        action = _text(body, "action", required=True, limit=20).lower()
        # Allow web UI (from boss or member session) and boss RPC.
        with lock:
            team, actor, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            if body.get("_rpc") and actor != BOSS:
                raise RuntimeError("only the boss can manage schedules")
            schedules = team.setdefault("schedules", [])
            if action == "list":
                return {"schedules": list(schedules)}
            if action == "add":
                title = _text(body, "title", required=True, limit=120)
                prompt = _text(body, "prompt", required=True, limit=4000)
                secs = body.get("interval_seconds")
                if secs is None and body.get("interval_minutes") is not None:
                    secs = float(body["interval_minutes"]) * 60
                try:
                    secs = int(secs)
                except (TypeError, ValueError):
                    raise ValueError("interval_minutes or interval_seconds is required") from None
                if secs < 10:
                    raise ValueError("interval must be at least 10 seconds")
                raw_to = str(body.get("to") or "").strip()
                target = BOSS
                if raw_to and raw_to.lower() not in (BOSS, "coordinator"):
                    member = _resolve_member(team, raw_to)
                    if member is None:
                        raise ValueError(f"unknown employee {raw_to!r}")
                    target = member["name"]
                raw_thread = body.get("thread")
                sch_tid = _clean_thread(raw_thread) if str(raw_thread or "").strip() else "main"
                _ensure_thread(team, sch_tid)
                team["sched_seq"] = team.get("sched_seq", 0) + 1
                item = {
                    "id": f"s{team['sched_seq']}",
                    "title": title,
                    "prompt": prompt,
                    "target": target,
                    "thread": sch_tid,
                    "interval_seconds": secs,
                    "enabled": True,
                    "created": time.time(),
                    "next_run": time.time() + secs,
                    "last_run": None,
                    "runs": 0,
                }
                schedules.append(item)
                _add_message(team, BOSS, "system", f"Added schedule {item['id']}: {title} (every {secs}s → {target})",
                             thread="main", kind="system", from_session=team["id"])
            elif action == "remove":
                sch_id = _text(body, "id", required=True, limit=40)
                before = len(schedules)
                team["schedules"] = [s for s in schedules if s["id"] != sch_id]
                if len(team["schedules"]) == before:
                    raise ValueError(f"unknown schedule {sch_id!r}")
            elif action == "toggle":
                sch_id = _text(body, "id", required=True, limit=40)
                target = next((s for s in schedules if s["id"] == sch_id), None)
                if target is None:
                    raise ValueError(f"unknown schedule {sch_id!r}")
                target["enabled"] = bool(body.get("enabled", not target.get("enabled")))
                if target["enabled"] and (target.get("next_run") or 0) < time.time():
                    target["next_run"] = time.time() + max(10, int(target.get("interval_seconds") or 3600))
            else:
                raise ValueError("action must be one of: list, add, remove, toggle")
        _publish()
        return {"ok": True, "schedules": list(team["schedules"])}

    def reflect_op(body):
        if reflections is None:
            raise RuntimeError("event reflection is unavailable: enable the conductor-reflect plugin")
        sid = _sid(body)
        action = (body.get("action") or "list").strip().lower()
        with lock:
            team, actor, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            if body.get("_rpc") and (not team.get("enabled") or actor != BOSS):
                raise RuntimeError("only the boss can manage event monitors")
            team_id = team["id"]
            if action == "list":
                return {"reflections": reflections.listing(team_id)}
            if action == "start":
                raw_to = body.get("to")
                if raw_to is None or not str(raw_to).strip() or str(raw_to).strip().lower() in (BOSS, "coordinator"):
                    target = BOSS
                else:
                    member = _resolve_member(team, str(raw_to))
                    if member is None:
                        raise ValueError(f"unknown employee {raw_to!r}")
                    target = member["name"]
                raw_thread = body.get("thread")
                tid = _clean_thread(raw_thread) if (raw_thread is not None and str(raw_thread).strip()) else "main"
            elif action != "stop":
                raise ValueError("action must be start, list or stop")

        if action == "start":
            op_body = {
                k: v for k, v in body.items()
                if k not in ("_rpc", "op", "to", "thread")
            }
            op_body["session_id"] = team_id
            result = reflections.operation(op_body)
            with lock:
                team = teams.get(team_id)
                rec = reflections.records.get(result["id"])
                if rec is not None:
                    rec["target"] = target
                    rec["thread"] = tid
                if team is not None:
                    _ensure_thread(team, tid)
                    _add_message(
                        team, BOSS, "system",
                        f"Started monitor {result['id']}: {result['title']} (→ {target})",
                        thread=tid, kind="system", from_session=team_id,
                    )
            result = {**result, "target": target, "thread": tid}
        else:
            op_body = {
                "session_id": team_id,
                "action": "stop",
                "reflect_id": body.get("reflect_id") or body.get("id"),
            }
            result = reflections.operation(op_body)
            with lock:
                team = teams.get(team_id)
                if team is not None:
                    label = f"{result.get('id') or op_body['reflect_id']}: {result.get('title') or ''}".strip(": ")
                    _add_message(
                        team, BOSS, "system",
                        f"Stopped monitor {label}",
                        thread="main", kind="system", from_session=team_id,
                    )
        _publish()
        return result

    def roster_op(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid)
        try:
            limit = max(1, min(100, int(body.get("limit") or 30)))
        except (TypeError, ValueError):
            limit = 30
        with lock:
            root = _team_dir(team)
            return {
                "team_dir": str(root),
                "rules_file": str(root / "RULES.md"),
                "server_time": _host_now_iso(),
                "paused": bool(team.get("paused")),
                "members": _public_roster(team),
                "threads": list(team["threads"].values()),
                "recent_messages": team["messages"][-limit:],
                "pending_questions": [q for q in team["questions"] if q.get("status") == "pending"],
                "schedules": list(team["schedules"]),
                "reflections": reflections.listing(team["id"]) if reflections is not None else [],
            }

    def inspect_member(body):
        sid = _sid(body)
        team, _, _, _ = _require_team(sid, boss_only=True)
        member_name = _text(body, "member", required=True, limit=MAX_NAME)
        try:
            limit = max(1, min(20, int(body.get("limit") or 6)))
        except (TypeError, ValueError):
            limit = 6
        with lock:
            member = _resolve_member(team, member_name)
            if member is None:
                raise ValueError(f"unknown employee {member_name!r}")
            slot = _member_slot(member)
            tid = (slot.get("thread") if slot is not None else None) or member.get("last_thread") or "main"
            if slot is None:
                return {"member": member["name"], "thread": tid, "status": "no_session_yet", "messages": []}
            target_sid = slot["session"]
            slot_status = slot.get("status", "idle")
            slot_error = slot.get("error", "")
        rec = sessions.get(target_sid) or {}
        msgs = []
        for m in (rec.get("messages") or [])[-limit:]:
            text = (m.get("text") or "").strip()
            if not text and m.get("turns"):
                last_t = m["turns"][-1]
                text = (last_t.get("reply") or "").strip()
            msgs.append({"role": m.get("role"), "status": m.get("status"), "text": text[:1500]})
        return {"member": member["name"], "thread": tid, "session": target_sid,
                "status": slot_status, "error": slot_error, "messages": msgs}

    def cancel_member(body):
        sid = _sid(body)
        with lock:
            team, actor, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            if body.get("_rpc") and actor != BOSS:
                raise RuntimeError("only the boss can cancel an employee run")
            member_name = _text(body, "member", required=True, limit=MAX_NAME)
            member = _resolve_member(team, member_name)
            if member is None:
                raise ValueError(f"unknown employee {member_name!r}")
            tid = body.get("thread")
            rids = []
            slot = _member_slot(member)
            if slot is not None and (not tid or slot.get("thread") == tid):
                _clear_inbox(slot)
                if slot.get("status") == "running" and slot.get("run_id"):
                    rids.append(slot["run_id"])
                elif slot.get("status") in ("recovering", "starting"):
                    slot["status"] = "idle"
        for rid in rids:
            try:
                runs.cancel(rid)
            except Exception as error:
                log.warning("swarm: cancel run %s failed: %s", rid, error)
        _publish()
        return {"ok": True, "cancelled": len(rids)}

    def models_catalog(_body=None):
        rows = _catalog() or []
        acp_service = _acp()
        acp_rows = []
        if acp_service:
            try:
                acp_rows = acp_service["list"]() or []
            except Exception:
                acp_rows = []
        return {
            "models": [{"key": r.get("key"), "name": r["name"], "model": r.get("model"),
                        "provider": r.get("provider"), "provider_id": r.get("provider_id")} for r in rows],
            "efforts": list(EFFORTS),
            "acp_agents": [
                {"name": a["id"], "model": f"acp:{a['id']}", "available": bool(a.get("available")),
                 "models": list(a.get("models") or [])}
                for a in acp_rows
            ],
        }

    def web_set_model(body):
        sid = _sid(body)
        with lock:
            team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            member = _resolve_member(team, body.get("name"))
            if member is None:
                raise ValueError(f"unknown employee {body.get('name')!r}")
            if "model" in body:
                minfo = _resolve_model(body.get("model"))
                member["model"] = minfo["model"]
                member["model_key"] = minfo["model_key"]
            if "effort" in body:
                member["effort"] = _resolve_effort(body.get("effort"))
            _sync_member_model_to_idle_sessions(team, member)
        _publish()
        return {"ok": True, "name": member["name"], "model": member.get("model"), "effort": member.get("effort")}

    def web_remove(body):
        sid = _sid(body)
        with lock:
            team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
        return fire({"session_id": team["id"], "name": body.get("name")})

    def thread_op(body):
        sid = _sid(body)
        from_rpc = bool(body.get("_rpc"))
        if from_rpc:
            team, _, _, _ = _require_team(sid, boss_only=True)
        else:
            with lock:
                team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
        action = str(body.get("action") or "update").strip().lower()
        if action == "list":
            with lock:
                return {"threads": _public_threads(team)}
        if action not in ("update", "dispatch"):
            raise ValueError("action must be 'update', 'dispatch', or 'list'")
        raw_tid = _text(body, "thread", required=True, limit=80)
        tid = _clean_thread(raw_tid)
        title = _text(body, "title", required=False, limit=80) if body.get("title") else None
        raw_status = body.get("status")
        status = None
        if raw_status is not None and str(raw_status).strip():
            status = str(raw_status).strip().lower()
            if status not in THREAD_STATUSES:
                raise ValueError(f"status must be one of: {', '.join(THREAD_STATUSES)}")
        has_note = "note" in body and body.get("note") is not None
        note_text = str(body.get("note") or "").strip()[:MAX_THREAD_NOTE] if has_note else None
        has_checklist = "checklist" in body and body.get("checklist") is not None
        toggle_item = str(body.get("toggle_item") or "").strip()
        add_item = str(body.get("add_item") or "").strip()[:160]
        remove_item = str(body.get("remove_item") or "").strip()
        should_dispatch = action == "dispatch" or bool(body.get("dispatch"))
        target_raw = str(body.get("to") or "").strip()
        custom_prompt = str(body.get("prompt") or "").strip()[:MAX_TEXT]
        woke = False

        with lock:
            existed = tid in team["threads"]
            prev_status = (team["threads"].get(tid) or {}).get("status")
            default_st = "in_progress" if should_dispatch else (status or "in_progress")
            tinfo = _ensure_thread(team, tid, title=title, default_status=default_st)
            if title:
                tinfo["title"] = title
            if has_checklist:
                tinfo["checklist"] = _normalize_checklist(body.get("checklist"))
            if toggle_item:
                for it in tinfo.setdefault("checklist", []):
                    if it.get("id") == toggle_item:
                        it["done"] = not bool(it.get("done"))
                        break
            if add_item:
                cl = tinfo.setdefault("checklist", [])
                if len(cl) < MAX_CHECKLIST:
                    cl.append({"id": uuid.uuid4().hex[:8], "text": add_item, "done": False})
            if remove_item:
                tinfo["checklist"] = [it for it in (tinfo.get("checklist") or []) if it.get("id") != remove_item]
            if should_dispatch:
                status = "in_progress"
            if status is not None:
                tinfo["status"] = status
                if status == "done":
                    tinfo["completed_at"] = time.time()
                    tinfo["escalated"] = False
                    tinfo["peer_hops"] = 0
                else:
                    tinfo["completed_at"] = None
                if status == "in_progress" and tinfo.get("auto_note") and not has_note:
                    tinfo["note"] = ""
                    tinfo["auto_note"] = False
            if tinfo.get("status") == "waiting":
                for key in ("waiting_on", "resume_when"):
                    if body.get(key) is not None:
                        tinfo[key] = str(body[key]).strip()[:200]
            else:
                tinfo["waiting_on"] = tinfo["resume_when"] = ""
            if has_note:
                tinfo["note"] = note_text
                tinfo["auto_note"] = False
            tinfo["updated"] = time.time()
            if status is not None and not should_dispatch and (not existed or status != prev_status):
                actor_name = BOSS if from_rpc else "user"
                status_cn = {
                    "todo": "待处理",
                    "in_progress": "进行中",
                    "waiting": "等外部",
                    "blocked": "待确认/异常",
                    "done": "已完成",
                }.get(status, status)
                summary = f"任务「{tinfo.get('title') or tid}」状态更新为：{status_cn}"
                if tinfo.get("waiting_on"):
                    summary += f" · 在等：{tinfo['waiting_on']}"
                if tinfo.get("resume_when"):
                    summary += f" · 唤起条件：{tinfo['resume_when']}"
                if note_text:
                    summary += f" · {note_text[:120]}"
                _add_message(team, actor_name, "system", summary, thread=tid, kind="system")

            if should_dispatch:
                if not target_raw or target_raw.lower() in (BOSS, "coordinator"):
                    target_name = BOSS
                    target_slot = team["boss"]
                else:
                    member = _resolve_member(team, target_raw)
                    if member is None:
                        raise ValueError(f"unknown employee {target_raw!r}")
                    target_name = member["name"]
                    target_slot = _ensure_employee_slot(team, member, tid)
                if custom_prompt:
                    msg_text = custom_prompt
                else:
                    parts = [f"看板任务启动：【{tinfo.get('title') or tid}】（thread: `{tid}`）"]
                    if tinfo.get("note"):
                        parts.append(f"说明：{tinfo['note']}")
                    pending_items = [it["text"] for it in (tinfo.get("checklist") or []) if not it.get("done")]
                    if pending_items:
                        parts.append("待完成验收项：\n" + "\n".join(f"- [ ] {x}" for x in pending_items))
                    if target_name == BOSS:
                        parts.append("请基于该任务安排合适员工推进执行，并在阶段完成或受阻时更新看板状态（swarm_thread）。")
                    else:
                        parts.append("请直接开始处理本任务，完成后按团队协作流程交接或向老板汇报。")
                    msg_text = "\n".join(parts)
                sender_name = BOSS if from_rpc else "user"
                entry = _add_message(
                    team, sender_name, target_name, msg_text,
                    thread=tid, kind="message",
                    from_session=team["id"], to_session=target_slot["session"],
                )
                _enqueue_inbox(target_slot, entry["id"])
                tinfo["peer_hops"] = 0
                tinfo["escalated"] = False
                woke = True

            item = next((row for row in _public_threads(team) if row["id"] == tid), None)
        _publish()
        if woke:
            wake.set()
        return {"ok": True, "thread": item, "dispatched": woke}

    def thread_messages_op(body):
        sid = _sid(body)
        with lock:
            team, _, _, _ = _locate_any(sid)
            if team is None:
                raise ValueError("no swarm found for this session")
            tid = _clean_thread(_text(body, "thread", required=True, limit=80))
            try:
                limit = int(body.get("limit") or 120)
            except (TypeError, ValueError):
                limit = 120
            limit = max(1, min(limit, 500))
            matched = [m for m in team.get("messages") or [] if (m.get("thread") or "main") == tid]
            return {
                "thread": tid,
                "total": len(matched),
                "messages": matched[-limit:],
            }

    def end_turn_op(body):
        sid = _sid(body)
        note = _text(body, "note", required=False, limit=1000)
        with lock:
            team, actor, tid, _ = _locate(sid)
            if team is None or not team.get("enabled"):
                return {
                    "ok": True,
                    "ended": True,
                    "role": None,
                    "actor": None,
                    "thread": "main",
                    "waiting_on": [],
                    "note": note,
                    "server_time": _host_now_iso(),
                }
            waiting = []
            if actor == BOSS:
                for m in team["members"].values():
                    if m.get("removed"):
                        continue
                    mslot = _member_slot(m)
                    if mslot is None:
                        continue
                    st = mslot.get("status") or "idle"
                    pend = len(mslot.get("pending_inbox") or [])
                    if st in ("running", "starting", "recovering") or pend > 0:
                        waiting.append({
                            "member": m["name"],
                            "thread": mslot.get("thread") or m.get("last_thread") or "main",
                            "status": st if st != "idle" else "queued",
                            "pending": pend,
                        })
            else:
                cur_tid = tid or "main"
                for m in team["members"].values():
                    if m.get("removed") or m["name"] == actor:
                        continue
                    mslot = _member_slot(m)
                    if mslot is None:
                        continue
                    st = mslot.get("status") or "idle"
                    pend = len(mslot.get("pending_inbox") or [])
                    if st in ("running", "starting", "recovering") or pend > 0:
                        waiting.append({
                            "member": m["name"],
                            "thread": mslot.get("thread") or cur_tid,
                            "status": st if st != "idle" else "queued",
                            "pending": pend,
                        })
                boss_slot = team.get("boss") or {}
                boss_pend = len(boss_slot.get("pending_inbox") or [])
                if boss_slot.get("status") in ("running", "starting") or boss_pend > 0:
                    waiting.append({
                        "member": BOSS,
                        "thread": cur_tid,
                        "status": boss_slot.get("status") or "queued",
                        "pending": boss_pend,
                    })
            return {
                "ok": True,
                "ended": True,
                "role": "boss" if actor == BOSS else "member",
                "actor": actor,
                "thread": tid or "main",
                "waiting_on": waiting,
                "note": note,
                "server_time": _host_now_iso(),
            }

    # ---- RPC & HTTP routing ----------------------------------------------
    RPC_OPS = {
        "role": role_info,
        "hire": hire,
        "update_member": update_member,
        "fire": fire,
        "send": send_message,
        "roster": roster_op,
        "report": report_to_user,
        "ask_user": ask_user,
        "resolve_question": resolve_question,
        "schedule": lambda b: schedule_op({**b, "_rpc": True}),
        "reflect": lambda b: reflect_op({**b, "_rpc": True}),
        "thread": lambda b: thread_op({**b, "_rpc": True}),
        "inspect": inspect_member,
        "cancel": lambda b: cancel_member({**b, "_rpc": True}),
        "reset_session": lambda b: reset_session({**b, "_rpc": True}),
        "models": models_catalog,
        "end_turn": end_turn_op,
        "time": lambda _b: {"now": _host_now_iso(), "epoch": time.time()},
    }

    def rpc(body, call=None):
        payload = dict(body) if isinstance(body, dict) else {}
        if call is not None and not payload.get("session_id") and getattr(call, "session_id", None):
            payload["session_id"] = call.session_id
        op = payload.get("op")
        fn = RPC_OPS.get(op)
        if fn is None:
            raise ValueError(f"unknown swarm op: {op!r}")
        return fn(payload)

    def _route(fn):
        def handle(request):
            if isinstance(request, dict) and "body" in request:
                body = request.get("body") or {}
            elif isinstance(request, dict):
                body = request
            else:
                body = {}
            try:
                result = fn(body)
            except ValueError as error:
                return 400, {"error": str(error)}
            except RuntimeError as error:
                return 409, {"error": str(error)}
            return 200, result if isinstance(result, dict) else {"ok": True}
        return handle

    # ---- run lifecycle hooks ---------------------------------------------
    def on_started(data, nxt=None):
        try:
            payload = data if isinstance(data, dict) else {}
            rec = payload.get("run") if isinstance(payload.get("run"), dict) else payload
            sid = payload.get("session_id") or rec.get("session_id")
            rid = payload.get("run_id") or rec.get("id")
            if sid and rid:
                with lock:
                    team, actor, _, slot = _locate(sid)
                    if team is not None and slot is not None:
                        now = time.time()
                        slot.update(status="running", run_id=rid, started=rec.get("created") or now,
                                    last_activity=now, finished=None)
                        source = str(rec.get("source") or "")
                        if actor == BOSS and source not in (SOURCE, REFLECT_SOURCE):
                            user_text = ""
                            msgs = payload.get("messages")
                            if isinstance(msgs, list):
                                for msg in reversed(msgs):
                                    if isinstance(msg, dict) and msg.get("role") == "user":
                                        user_text = str(msg.get("text") or "")
                                        break
                            if not user_text:
                                user_text = str(rec.get("task") or payload.get("task") or "")
                            _auto_resolve_from_user_text(team, user_text, source=source)
                        store.save()
                        snapshot_dirty.set()
        except Exception:
            log.debug("swarm: on_started failed", exc_info=True)
        return nxt(data) if nxt else None

    def on_finished(data, nxt=None):
        try:
            payload = data if isinstance(data, dict) else {}
            rec = payload.get("run") if isinstance(payload.get("run"), dict) else payload
            sid = payload.get("session_id") or rec.get("session_id")
            rid = payload.get("run_id") or rec.get("id")
            settled = False
            if sid:
                with lock:
                    team, actor, tid, slot = _locate(sid)
                    if team is not None and slot is not None:
                        current = slot.get("run_id")
                        # Without a run id, an outstanding assignment has not started yet, so this
                        # is a late finish of an earlier run and must not consume the new work.
                        if current == rid or (not current and not slot.get("assignment")):
                            _settle(team, actor, tid, slot, rec)
                            settled = True
                        elif not current:
                            wake.set()
            if settled:
                _publish()
                wake.set()
        except Exception:
            log.warning("swarm: on_finished failed", exc_info=True)
        return nxt(data) if nxt else None

    def on_event(data, nxt=None):
        try:
            if isinstance(data, dict):
                sid = data.get("session_id")
                if sid:
                    with lock:
                        team, actor, _, slot = _locate(sid)
                        if team is not None and slot is not None:
                            if slot.get("status") == "running":
                                slot["last_activity"] = time.time()
                            if actor == BOSS and data.get("name") == "plugin.steer.applied":
                                notes = (data.get("data") or {}).get("notes")
                                if isinstance(notes, list):
                                    texts = [
                                        str(n.get("text") or "").strip()
                                        for n in notes
                                        if isinstance(n, dict) and str(n.get("text") or "").strip()
                                    ]
                                    if texts and _auto_resolve_from_user_text(team, "\n".join(texts), source="steer"):
                                        store.save()
                                        snapshot_dirty.set()
        except Exception:
            pass
        return nxt(data) if nxt else None

    # ---- web snapshot ----------------------------------------------------
    def snapshot(data, nxt=None):
        try:
            current = data.get("session_id")
            with lock:
                team, me, my_thread, _ = _locate_any(current) if current else (None, None, None, None)
                view = None
                if team is not None:
                    boss = team["boss"]
                    view = {
                        "id": team["id"],
                        "me": me,
                        "my_thread": my_thread,
                        "enabled": bool(team.get("enabled")),
                        "paused": bool(team.get("paused")),
                        "workspace": team.get("workspace") or "",
                        "boss": {
                            "session": boss["session"],
                            "status": boss.get("status") or "idle",
                            "runs": boss.get("runs") or 0,
                            "error": boss.get("error") or "",
                            "pending": len(boss.get("pending_inbox") or []),
                        },
                        "members": _public_roster(team),
                        "threads": _public_threads(team),
                        "messages": team["messages"][-SNAPSHOT_MESSAGES:],
                        "total_messages": team.get("msg_seq", 0),
                        "questions": list(team.get("questions") or []),
                        "schedules": list(team.get("schedules") or []),
                        "reflections": reflections.listing(team["id"]) if reflections is not None else [],
                    }
                member_sessions = {}
                for t in teams.values():
                    for m in t["members"].values():
                        if m.get("removed"):
                            continue
                        slot = _member_slot(m)
                        if slot is not None:
                            member_sessions[slot["session"]] = {
                                "swarm": t["id"],
                                "name": m["name"],
                                "thread": slot.get("thread") or m.get("last_thread") or "main",
                            }
                data["swarm"] = {
                    "enabled": sorted(k for k, t in teams.items() if t.get("enabled")),
                    "members": member_sessions,
                    "current": current,
                    "view": view,
                    "running": _running_total(),
                    "running_workers": _running_workers_total(),
                    "persistence_error": store.persistence_error,
                }
        except Exception as error:
            log.warning("swarm: snapshot failed: %s", error)
        return nxt(data) if nxt else data

    # ---- registration ----------------------------------------------------
    def _cascade(sid):
        with lock:
            team = teams.get(sid)
            if team is None:
                return []
            return [
                slot["session"]
                for m in team["members"].values()
                for slot in (_member_slot(m),)
                if slot is not None
            ]

    if hasattr(sessions, "cascades") and isinstance(sessions.cascades, list):
        sessions.cascades.append(_cascade)
        ctx.scope.add(lambda: sessions.cascades.remove(_cascade) if _cascade in sessions.cascades else None)

    if ReflectionsCls is not None:
        reflections = ReflectionsCls(
            reflections_data,
            store.path.parent / "swarm-reflect",
            lock,
            _publish,
            _wake_from_reflect,
        )

    def _sweep_orphans():
        """Delete [Swarm] child chats whose employee is no longer on any roster."""
        listing = getattr(sessions, "listing", None)
        if not callable(listing):
            return
        with lock:
            owners = set(teams)
            keep = {
                slot["session"]
                for team in teams.values()
                for m in team["members"].values() if not m.get("removed")
                for slot in (_member_slot(m),)
                if slot is not None
            }
        try:
            rows = listing()
        except Exception:
            log.debug("swarm: orphan sweep listing failed", exc_info=True)
            return
        _purge_sessions([
            row["id"] for row in rows
            if row.get("parent_id") in owners
            and str(row.get("title") or "").startswith("[Swarm]")
            and row["id"] not in keep
        ])

    _migrate_legacy_team_dirs()
    store.save()
    _sweep_orphans()
    ctx.scope.add(runs.register_rpc("swarm", rpc))
    ctx.scope.add(runs.register_worker_plugin("swarm-worker"))
    ctx.scope.add(runs.register_worker_plugin("ga-steer"))
    ctx.on("web.snapshot", snapshot)
    ctx.on("run.started", on_started)
    ctx.on("run.finished", on_finished)
    ctx.on("run.event", on_event)
    _reconcile()
    if reflections is not None:
        def _reflect_allowed(parent_sid):
            with lock:
                return bool((teams.get(parent_sid) or {}).get("enabled"))
        reflections.resume(allow=_reflect_allowed)

    def is_enabled(sid):
        with lock:
            return bool((teams.get(sid) or {}).get("enabled"))

    ctx.provide("swarm.mode", SimpleNamespace(
        enabled=is_enabled,
        toggle=lambda sid, on: toggle({"session_id": sid, "enabled": bool(on)})["enabled"],
    ))

    def attention():
        rows = []
        with lock:
            for sid, team in teams.items():
                if not team.get("enabled"):
                    continue
                pending_q = sum(1 for q in team.get("questions") or [] if q.get("status") == "pending")
                paused = bool(team.get("paused"))
                kind = "ask" if pending_q else "paused" if paused else "active"
                rows.append({
                    "source": "swarm",
                    "session_id": sid,
                    "needs_user": kind != "active",
                    "kind": kind,
                    "reason": f"{pending_q} question(s) waiting" if pending_q else ("paused" if paused else ""),
                    "open": sum(not m.get("removed") for m in team["members"].values()),
                })
        return rows

    ctx.provide("swarm.attention", attention)

    script, style = HERE / "client.js", HERE / "client.css"
    ctx.scope.add(host.register(
        "swarm",
        script=script if script.is_file() else None,
        style=style if style.is_file() else None,
        order=37,
        routes={
            ("POST", "toggle"): _route(toggle),
            ("POST", "pause"): _route(pause),
            ("POST", "answer"): _route(answer_question),
            ("POST", "dismiss"): _route(dismiss_question),
            ("POST", "schedule"): _route(schedule_op),
            ("POST", "reflect"): _route(reflect_op),
            ("POST", "model"): _route(web_set_model),
            ("POST", "models"): _route(models_catalog),
            ("POST", "cancel"): _route(cancel_member),
            ("POST", "reset"): _route(reset_session),
            ("POST", "remove"): _route(web_remove),
            ("POST", "thread"): _route(thread_op),
            ("POST", "thread_messages"): _route(thread_messages_op),
        },
    ))

    monitor = threading.Thread(target=_monitor, daemon=True, name="swarm-monitor")
    broadcaster = threading.Thread(target=_broadcast_snapshots, daemon=True, name="swarm-snapshot")
    monitor.start()
    broadcaster.start()

    def close():
        stop.set()
        wake.set()
        snapshot_dirty.set()
        if reflections is not None:
            reflections.close()
        with lock:
            store.save()

    ctx.scope.add(close)


def _all_slots(team):
    slots = [team["boss"]]
    for m in (team.get("members") or {}).values():
        slot = _member_slot(m)
        if slot is not None:
            slots.append(slot)
    return slots
