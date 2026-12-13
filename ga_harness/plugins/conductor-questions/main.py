"""Non-blocking questions for conductor sessions. No worker or independent run loop."""
import hashlib
import json
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace


NAME = "conductor-questions"
HERE = Path(__file__).parent


def apply(ctx, config):
    # conductor.mode is optional in the profile. Bind in either load order and
    # tear down the entire connection when *either* plugin goes away.
    connection = ExitStack()
    current = None

    def connect(mode):
        nonlocal current
        if mode is current:
            return
        connection.close()
        current = None
        if mode is not None:
            with ExitStack() as stack:
                _mount(ctx, mode.questions, stack)
                connection.enter_context(stack.pop_all())
            current = mode

    ctx.scope.add(connection.close)
    ctx.on("conductor.mode.changed", connect)
    connect(ctx.get("conductor.mode"))


def _mount(ctx, bridge, stack):
    host, sessions = ctx.get("web.host"), ctx.get("sessions")
    questions, enabled = bridge.records, bridge.enabled
    _sid, _text, _clip = bridge.sid, bridge.text, bridge.clip
    _owned, _require_parent = bridge.owned, bridge.require_parent
    _broadcast, _schedule_wake = bridge.broadcast, bridge.schedule_wake
    _save_question = bridge.save
    SYSTEM_NOTICE = bridge.system_notice

    def check_mounted():
        if not bridge.mounted(api):
            raise RuntimeError("conductor questions are disabled")

    def _owned_question(body):
        q = questions.get(_sid(body, "question_id"))
        if not q or q["parent"] != _sid(body):
            raise ValueError("question not found")
        return q

    def _question_view(q):
        return {**q, "session_id": q["parent"], "options": list(q["options"]),
                "history": [dict(entry, options=list(entry["options"])) for entry in q["history"]]}

    def _question_round(body, default=None):
        value = body.get("round", default)
        if type(value) is not int or value < 1:
            raise ValueError("round must be a positive integer")
        return value

    def _current_question(body):
        # Legacy answer/resolve requests are bound to round one, never to the latest.
        q = _owned_question(body)
        if _question_round(body, default=1) != q["round"]:
            raise RuntimeError("question round has changed")
        return q

    def _question_counts(rows):
        counts = {"pending": 0, "answered": 0, "resolved": 0}
        for q in rows:
            counts[q["status"]] += 1
        return counts

    def question_op(body):
        action = body.get("action")
        if "answer" in body or "status" in body:
            raise ValueError("question answers and status changes are not RPC parameters")
        if action == "ask":
            return question_ask(body)
        if action == "follow_up":
            return question_follow_up(body)
        if action == "resolve":
            return question_resolve(body)
        if action != "list":
            raise ValueError("invalid question action")
        parent = _sid(body)
        with bridge.lock:
            check_mounted()
            if "question_id" in body:
                rows = [_owned_question(body)]
            else:
                rows = [q for q in questions.values() if q["parent"] == parent and q["status"] != "resolved"]
                rows.sort(key=lambda q: (q["status"] != "pending", -q["updated"], q["id"]))
            return {"questions": [_question_view(q) for q in rows]}

    def _question_fields(body):
        question = _text(body, "question")
        options = body.get("options", [])
        if not isinstance(options, list) or len(options) > 20:
            raise ValueError("options must be a list of at most 20 strings")
        options = [_text({"option": value}, "option", limit=500) for value in options]
        return {"question": question, "options": options, "context": _text(body, "context", False)}

    def question_ask(body):
        parent = _sid(body)
        fields = _question_fields(body)
        fields.update(title=_text(body, "title", False, 200) or _clip(fields["question"], 80),
                      recommendation=_text(body, "recommendation", False),
                      task_id=_text(body, "task_id", False, 128))
        with bridge.lock:
            check_mounted()
            _require_parent(body)
            if fields["task_id"]:
                _owned(parent, fields["task_id"])
            for q in questions.values():
                if (q["parent"] == parent and q["status"] == "pending"
                        and all(q.get(k) == v for k, v in fields.items())):
                    return {"question": _question_view(q), "created": False}
            now = time.time()
            q = dict(fields, id="q" + uuid.uuid4().hex, parent=parent, status="pending",
                     round=1, history=[], created=now, updated=now, answer="", resolution="")
            _save_question(q)
        _broadcast()
        return {"question": _question_view(q), "created": True}

    def question_follow_up(body):
        previous = _question_round(body)
        fields = _question_fields(body)
        with bridge.lock:
            check_mounted()
            _require_parent(body)
            q = _owned_question(body)
            # A lost response may be retried only while this exact follow-up is pending.
            if (q["round"] == previous + 1 and q["status"] == "pending"
                    and all(q[k] == v for k, v in fields.items())):
                return {"question": _question_view(q), "created": False}
            if q["round"] != previous or q["status"] != "answered":
                raise RuntimeError("follow_up requires the current answered round")
            entry = {k: q[k] for k in ("round", "question", "context", "options", "answer", "created", "answered_at")}
            now = time.time()
            q = dict(fields, id=q["id"], parent=q["parent"], task_id=q["task_id"], status="pending",
                     title=_clip(fields["question"], 80), recommendation="", round=previous + 1,
                     history=[*q["history"], entry], created=now, updated=now, answer="", resolution="")
            _save_question(q)
        _broadcast()
        return {"question": _question_view(q), "created": True}

    def _question_summary(visible):
        # Invalidate the board on archive and mode changes even if pending is unchanged.
        by_session = {}
        revision = hashlib.blake2s(digest_size=12)
        for q in questions.values():
            parent = q["parent"]
            if visible is not None and parent not in visible:
                continue
            if q["status"] == "pending":
                by_session[parent] = by_session.get(parent, 0) + 1
            revision.update(f"{q['id']}:{q['round']}:{q['status']}:{q['updated']}:{bool(enabled.get(parent))};".encode())
        return {"pending": sum(by_session.values()), "by_session": by_session,
                "revision": revision.hexdigest()}

    def web_questions(body):
        parent = _sid(body) if "session_id" in body else None
        status = body.get("status", "pending")
        if status not in ("pending", "answered", "resolved"):
            raise ValueError("invalid question status")
        offset, limit = body.get("offset", 0), body.get("limit", 12)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("expected a non-negative offset and a limit from 1 to 100")
        # Never acquire the sessions lock while holding the conductor lock.
        chats = {s["id"]: s for s in sessions.listing()}
        with bridge.lock:
            check_mounted()
            scope = [q for q in questions.values() if q["parent"] in chats
                     and (parent is None or q["parent"] == parent)]
            counts = _question_counts(scope)
            rows = sorted((q for q in scope if q["status"] == status),
                          key=lambda q: (-q["updated"], q["id"]))
            items = [dict(_question_view(q), disabled=not bool(enabled.get(q["parent"])))
                     for q in rows[offset:offset + limit]]
        projects = {}
        if any(chats[q["parent"]].get("project_id") for q in items):
            try:
                workspaces = ctx.get("workspaces")
            except KeyError:
                workspaces = None
            if workspaces is not None:
                projects = {p["id"]: p["name"] for p in workspaces.projects()}
        for q in items:
            chat = chats[q["parent"]]
            pid = chat.get("project_id") or ""
            q.update(session_title=chat.get("title") or "", project_id=pid,
                     project_name=projects.get(pid, ""), workspace=chat.get("workspace") or "")
        return {"items": items, "total": len(rows), "counts": counts}

    def question_resolve(body):
        resolution = _text(body, "resolution", False)
        with bridge.lock:
            check_mounted()
            _require_parent(body)
            q = _current_question(body)
            if q["status"] == "resolved":
                return {"question": _question_view(q)}
            if q["status"] == "pending" and not resolution:
                raise ValueError("resolution is required to withdraw a pending question")
            now = time.time()
            q = dict(q, status="resolved", updated=now, resolved_at=now, resolution=resolution)
            _save_question(q)
        _broadcast()
        return {"question": _question_view(q)}

    def question_answer(body):
        # Human input only: this handler must NOT be in OPS.
        answer = _text(body, "answer", limit=4000)
        if not sessions.exists(_sid(body)):
            raise ValueError("session not found")
        with bridge.lock:
            check_mounted()
            _require_parent(body)
            q = _current_question(body)
            if q["status"] != "pending":
                if q["answer"] == answer:
                    return {"question": _question_view(q)}
                raise RuntimeError("question is already answered or resolved")
            now = time.time()
            q = dict(q, status="answered", updated=now, answered_at=now, answer=answer)
            item = {"id": uuid.uuid4().hex, "parent": q["parent"], "kind": "question_answer",
                    "created": now, "attempts": 0, "question_id": q["id"],
                    "text": (f"[Conductor] User answered question {q['id']}, round {q['round']}.\n{SYSTEM_NOTICE}\n"
                             "Check question action=list with this question_id for history and the current round.\n"
                             "Only the answer below is quoted from the user.\n"
                             f"Question: {json.dumps(q['question'], ensure_ascii=False)}\n"
                             f"User answer: {json.dumps(answer, ensure_ascii=False)}"),
                    "metadata": {"conductor": {"kind": "question_answer", "question_id": q["id"],
                                               "task_id": q["task_id"], "round": q["round"]}}}
            _save_question(q, item)
        _schedule_wake(q["parent"], 0)
        _broadcast()
        return {"question": _question_view(q)}

    def counts(parent):
        return _question_counts(q for q in questions.values() if q["parent"] == parent)

    def delivered(item, run_id):
        # Called under the outbox lock. A delayed answer must never mark the
        # next round as notified or resume a plan blocked on another decision.
        q = questions.get(item["question_id"])
        delivered_round = item["metadata"]["conductor"].get("round", 1)
        if q and q["parent"] == item["parent"] and q["round"] == delivered_round:
            questions[q["id"]] = dict(q, notified_run_id=run_id, notified_at=time.time())
            return True
        return False

    def snapshot(data, nxt=None):
        visible = {s["id"] for s in data["sessions"]} if "sessions" in data else None
        with bridge.lock:
            if bridge.mounted(api):
                data[NAME] = {"question_summary": _question_summary(visible)}
        return nxt(data) if nxt else data

    api = SimpleNamespace(
        rpc=question_op, counts=counts, delivered=delivered,
        prompt="if you need a user decision, open a non-blocking question and continue independent work. ")
    script, style = HERE / "client.js", HERE / "client.css"
    # web.plugins only updates the manifest. Publish the summary after registration
    # and clear it after all three registrations unwind (ExitStack runs in reverse).
    stack.callback(_broadcast)
    stack.callback(host.register(NAME, script=script if script.is_file() else None,
                                 style=style if style.is_file() else None, order=37,
                                 routes={("POST", "questions"): bridge.route(web_questions, guard=False),
                                         ("POST", "question_answer"): bridge.route(question_answer)}))
    stack.callback(ctx.on("web.snapshot", snapshot))
    stack.callback(bridge.register(api))
    _broadcast()
