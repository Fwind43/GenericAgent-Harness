"""swarm-worker: the worker half of swarm mode.

The host plugin ``swarm`` owns swarms, members, the shared board and wake-ups and
answers the ``swarm`` RPC. At the start of a run this plugin asks the host for the
session's role:

* ``coordinator`` -- non-blocking board tools, member management and ``swarm_await_user``.
* ``member``      -- board tools including ``board_wait``; the role brief goes into the prompt.
* otherwise       -- nothing.

Both roles also get ``swarm_end_turn``: a local tool that ends the current run. The
GA engine tells the model to keep calling tools while the user's request is
unfinished, which made coordinators sleep in ``code_run`` while the team worked.
Ending the turn through a tool satisfies that rule; the host wakes the session again
on a mention or when the board goes quiet.

Unlike conductor mode nothing is hidden: every participant keeps its normal tools
and talks to the others directly through the board (mesh, not star).
"""
from __future__ import annotations

import importlib
import json
import logging
import re

RPC_TIMEOUT = 60.0
ROLE_TRIES = 3
log = logging.getLogger("gah.swarm-worker")
WAIT_MAX = 900
# Host wake-ups and resume prompts start with this tag; anything else opening a run
# came from the user, who expects a visible answer before the turn ends.
WAKE_TAG = "[Swarm]"
SYNC_OPS = {"post", "task_create", "task_claim", "task_update", "task_review", "pin"}
MEMBER_REPORT = ("You were woken by the swarm but haven't shared a result, progress or blocker "
                 "on the board this turn. Please use board_post or update the task board before ending, or call "
                 "swarm_end_turn again if there is nothing to report.")
_HIDDEN = re.compile(r"<(summary|thinking|think)>.*?</\1>", re.S | re.I)
REPLY_FIRST = (
    "[Swarm] Not ended yet: the user wrote to you and has seen no reply. Text in "
    "<thinking>, <think> or <summary> tags is hidden. Write the reply to the user as "
    "visible text, then call swarm_end_turn.")
REPLY_NUDGES = 2  # push-backs before the turn may end anyway (never loops)
# ga-steer delivers a user message typed mid-run inside the next prompt with this
# opening (ga-steer/main.py PREFIX); such a step is a user turn as well.
STEER_TAG = "[User message sent while you were working"
END_ALONE = (
    "[Swarm] Not ended yet: swarm_end_turn was batched with other tool calls. Ending the "
    "turn there would drop their results. Read the results above, answer the user in text "
    "if they wrote to you, then call swarm_end_turn on its own.")


def _tool(name, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {},
                       "required": list(required)}}}


TEXT = {"text": {"type": "string", "description":
                 "Message. Mention participants with @name, a group with @group, everyone with @all; "
                 "mentioned participants are woken to read it."}}
SINCE = {"since": {"type": "integer", "description": "Only posts with id greater than this (default: your read cursor)."}}

TASK_ID = {"id": {"type": "string", "description": "Task ID, e.g. T1."}}
TASK_FIELDS = {
    "assignee": {"type": "string", "description": "Member or group allowed to claim (blank = anyone)."},
    "reviewer": {"type": "string", "description": "Independent member, defaults to coordinator."},
    "acceptance": {"type": "string", "description": "Testable acceptance criteria."},
}

BOARD_TOOLS = {
    "task_create": (_tool("task_create",
        "Create shared work. When dependencies finish, the assignee or one group member is notified.",
        {**TASK_FIELDS, "title": {"type": "string"}, "description": {"type": "string"},
         "depends_on": {"type": "array", "items": {"type": "string"}, "description": "Prerequisite task IDs."}},
        ["title"]), "task_create"),
    "task_list": (_tool("task_list", "List tasks with optional filters, including evidence and review feedback.",
        {k: {"type": "string"} for k in ("status", "owner", "assignee")}), "task_list"),
    "task_claim": (_tool("task_claim", "Atomically claim a ready task. Start only if successful.",
        TASK_ID, ["id"]), "task_claim"),
    "task_update": (_tool("task_update",
        "Owner or coordinator: record progress, explain a blocker in note, or submit in_review with "
        "deliverable or evidence. Only the coordinator can directly close work without a reviewer.",
        {**TASK_ID, **TASK_FIELDS, "deliverable": {"type": "string"}, "evidence": {"type": "string"},
         "note": {"type": "string"}, "status": {"type": "string",
         "enum": ["claimed", "blocked", "in_review", "cancelled", "done"]}}, ["id"]), "task_update"),
    "task_review": (_tool("task_review",
        "Reviewer or coordinator: independently check acceptance and evidence. Explain requested changes in note.",
        {**TASK_ID, "decision": {"type": "string", "enum": ["approve", "request_changes"]},
         "note": {"type": "string"}}, ["id", "decision"]), "task_review"),
    "board_pin": (_tool("board_pin", "Set a shared decision by slug key or delete your own pin.",
        {"action": {"type": "string", "enum": ["set", "delete"]}, "key": {"type": "string"},
         "title": {"type": "string"}, "content": {"type": "string", "description": "Required for set."}},
        ["action", "key"]), "pin"),
    "board_pins": (_tool("board_pins", "Read all current pinned decisions in full."), "pins"),
    "board_post": (_tool("board_post",
        "Post a message to the swarm's shared board. Every participant can read it; @mentions "
        "wake the mentioned participants. Use it to hand off work, ask a teammate, report results.",
        {**TEXT, "reply_to": {"type": "integer", "description": "Optional id of the post you answer."}},
        ["text"]), "post"),
    "board_read": (_tool("board_read",
        "Read board posts newer than your cursor (or since=id) and advance your cursor.",
        {**SINCE, "limit": {"type": "integer", "description": "Max posts (default 30)."}}), "read"),
    "swarm_members": (_tool("swarm_members",
        "List the swarm's participants with their role, groups, model and current status."), "members"),
}

MEMBER_TOOLS = {
    "board_wait": (_tool("board_wait",
        "Block until a new board post mentions you (or any new post if any=true) or the timeout ends. "
        "Prefer ending your turn when you have nothing to do: you are woken automatically when mentioned.",
        {"timeout": {"type": "integer", "description": f"Seconds, 10..{WAIT_MAX} (default 300)."},
         "any": {"type": "boolean", "description": "Return on any new post, not only mentions."}}), "wait"),
}

END_TURN = "swarm_end_turn"
END_TURN_TOOL = _tool(END_TURN,
    "End your turn now and wait to be woken. Use this instead of sleeping, polling or "
    "waiting in code_run while teammates work: the host wakes you when you are "
    "@mentioned or when the board goes quiet. Waiting for the team counts as finishing "
    "your current step. If the user wrote to you this turn, answer them in text first: "
    "this tool ends the turn and shows the user nothing. Call it on its own, never in "
    "the same step as other tools: their results would be lost.",
    {"note": {"type": "string", "description": "Optional short note on what you are waiting for."}})

COORD_TOOLS = {
    "swarm_templates": (_tool("swarm_templates", "List team playbooks, roles and workflows."), "templates"),
    "swarm_apply_template": (_tool("swarm_apply_template",
        "Recruit a team from a playbook and pin its workflow. Existing handles are skipped by default.",
        {"template": {"type": "string", "description": "Playbook ID from swarm_templates."},
         "models": {"type": "object", "additionalProperties": {"type": "string"},
                    "description": "Map handles or role titles to configured models or acp:<agent>[:<model>]."},
         "worktree": {"type": "boolean", "description": "Override isolation for all new members."},
         "skip_existing": {"type": "boolean"}}, ["template"]), "apply_template"),
    "swarm_respawn_member": (_tool("swarm_respawn_member",
        "Give an idle member a fresh session. Retain its worktree, tasks and model. Include a short handoff.",
        {"name": {"type": "string"}, "handoff": {"type": "string", "maxLength": 4000},
         "brief": {"type": "string", "description": "Optional replacement standing instructions."}},
        ["name"]), "respawn"),
    "swarm_add_member": (_tool("swarm_add_member",
        "Add a member: a new session with its own role brief, optional model/effort, groups and an "
        "optional isolated git worktree. Only the coordinator can add members.",
        {"name": {"type": "string", "description": "Short unique handle used in @mentions (letters, digits, - _)."},
         "role": {"type": "string", "description": "Role title, e.g. 'backend engineer'."},
         "brief": {"type": "string", "description": "Standing instructions for this member."},
         "groups": {"type": "array", "items": {"type": "string"}, "description": "Groups for @group mentions."},
         "model": {"type": "string", "description": "Configured model key/name or acp:<agent>[:<model>] (default: inherit)."},
         "effort": {"type": "string", "description": "Reasoning effort (default: inherit)."},
         "worktree": {"type": "boolean", "description": "Work in an isolated git worktree of the workspace."}},
        ["name", "role"]), "add"),
    "swarm_remove_member": (_tool("swarm_remove_member",
        "Remove a member (its running turn is cancelled; its session and posts are kept).",
        {"name": {"type": "string"}, "remove_worktree": {"type": "boolean", "description":
         "Also remove a clean worktree, keeping the branch (default false)."}}, ["name"]), "remove"),
    "swarm_worktrees": (_tool("swarm_worktrees",
        "Check member branches, worktrees, dirty state and commits ahead of each base."), "worktrees"),
    "swarm_set_member_model": (_tool("swarm_set_member_model",
        "Change a member's model and/or reasoning effort. Pass only what changes; an empty string "
        "resets it to the default. A running member switches from its next turn.",
        {"name": {"type": "string"},
         "model": {"type": "string", "description": "Configured model key/name or acp:<agent>[:<model>] ('' = inherit)."},
         "effort": {"type": "string", "description": "Reasoning effort ('' = inherit)."}},
        ["name"]), "set_model"),
    "swarm_models": (_tool("swarm_models", "List configured models and external ACP agents for per-role selection."), "models"),
    "swarm_await_user": (_tool("swarm_await_user",
        "Deliver a phase or ask for a decision. Record a handoff and wait for the user "
        "without closing the swarm or discarding queued work.",
        {"summary": {"type": "string", "description": "What was delivered or what input is needed."}},
        ["summary"]), "await_user"),
}

COORD_PROMPT = """
### Swarm mode -- you are the coordinator
Use swarm_templates and swarm_apply_template to recruit a team quickly. Check swarm_models
for external agents and mix in acp:<agent> or acp:<agent>:<model> as needed.
Use swarm_respawn_member with a handoff when an idle member's context gets too long.
Use task_create for dependencies, group assignments and independent reviewers. Pin decisions
with board_pin. Check task_list and arbitrate escalations. Check swarm_worktrees before merging.
Only you add or remove members. Plan focused roles, models and separate worktrees for
concurrent edits. Give each member ownership, boundaries and testable acceptance criteria.
- Post the plan and @mention who starts. Members talk directly on the board. Don't relay
  their messages or take over their assignments. Unblock them when needed.
- Verify before accepting work. Prefer an independent reviewer or check concrete evidence
  against the criteria. A claim of completion alone is insufficient.
- Call swarm_await_user when a phase is done or before proceeding with unclear requirements
  or acceptance criteria, irreversible/paid/external actions, or technical disagreements
  evidence cannot resolve. Present the decision clearly and preserve the user's answer.
- Reply to user messages in visible text this turn (<thinking>/<summary> are hidden).
  After handoff or reply call swarm_end_turn. Never poll, sleep or wait in code_run.
  An @coordinator mention or a quiet board wakes you. Only the user ends swarm mode.
"""

MEMBER_PROMPT = """
### Swarm mode -- you are member @{name} ({role})
Use board_read to catch up and board_post to share progress without mentions. An @mention
wakes a teammate. Use it only for a specific next action, never for thanks or acknowledgments.
If blocked or scopes overlap, alert @coordinator with the decision needed.
Post a verifiable result (paths, command outcomes, branch) and call swarm_end_turn.
Do not wait in loops, sleeps or code_run.
Check task_list and board_pins for current details. Claim ready work with task_claim before
starting. Submit task_update(in_review) with evidence or report blocked with a note. As reviewer,
check the evidence independently and call task_review. Avoid redundant mentions for task events.
{groups}Your brief:
{brief}
{team}"""


def _board_context(info):
    lines = []
    if info.get("pins"):
        lines.append("Pinned Decisions (summaries, see board_pins):")
        for pin in info["pins"]:
            lines.append(f"- {pin['key']} / {pin['title']}: {pin['content']}")
    if info.get("task_counts"):
        lines.append("Task board: " + ", ".join(f"{k}={v}" for k, v in info["task_counts"].items()))
        for task in info.get("my_tasks", []):
            lines.append(f"- {task['id']} [{task['status']}] {task['title']} "
                         f"(owner: {task['owner'] or '-'}, review: {task['reviewer'] or 'coordinator'})")
    return "\n".join(lines) + "\n" if lines else ""


def _team(info):
    """Teammate roster for the member prompt, so mentions go to the right person."""
    me = info.get("name")
    rows = []
    for m in info.get("members") or []:
        name = m.get("name") if isinstance(m, dict) else None
        if not name or name == me:
            continue
        line = "- @" + name
        if m.get("role"):
            line += " -- " + str(m["role"])
        if m.get("groups"):
            line += " (" + ", ".join("@" + g for g in m["groups"]) + ")"
        rows.append(line)
    if not rows:
        return ""
    return ("Teammates (snapshot from the start of this run; call swarm_members for the "
            "current list):\n" + "\n".join(rows) + "\n")


def apply(ctx, config):
    host = ctx.get("run.host") if ctx.has("run.host") else None
    tools = ctx.get("ga.tools") if ctx.has("ga.tools") else None
    if host is None or tools is None:
        return
    state = {"role": None, "checked": False, "tries": 0, "info": {},
             "user_turn": False, "replied": False, "nudged": 0, "batched": False,
             "posted": False, "member_nudged": 0}

    def _visible(response):
        text = getattr(response, "content", None)
        return bool(isinstance(text, str) and _HIDDEN.sub("", text).strip())

    def rpc(op, args):
        body = {k: v for k, v in (args if isinstance(args, dict) else {}).items() if v is not None}
        body.update(op=op, session_id=host.session_id)
        timeout = RPC_TIMEOUT
        if op == "wait":
            try:
                wait = int(body.get("timeout") or 300)
            except (TypeError, ValueError):
                wait = 300
            body["timeout"] = max(10, min(WAIT_MAX, wait))
            timeout = body["timeout"] + 30.0
        try:
            result = host.call("swarm", body, timeout)
            if op in SYNC_OPS:
                state["posted"] = True
            msg = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        except Exception as exc:
            msg = f"[Error] swarm {op}: {exc}"
        return msg

    def handler_for(op, name):
        def run(handler, args, response):
            StepOutcome = importlib.import_module("agent_loop").StepOutcome
            msg = rpc(op, args)
            return StepOutcome(msg, next_prompt=msg + "\n")
        run.__name__ = name
        return run

    def end_turn(handler, args, response):
        StepOutcome = importlib.import_module("agent_loop").StepOutcome
        note = str((args or {}).get("note") or "").strip() if isinstance(args, dict) else ""
        calls = getattr(response, "tool_calls", None) or []
        if len(calls) > 1 and not state["batched"]:
            # GA's loop stops at the first call without next_prompt and never sends the
            # batch's results, so the next run sees them as "(error)" placeholders and
            # any call after this one never runs. Push back once.
            state["batched"] = True
            return StepOutcome(END_ALONE, next_prompt=END_ALONE + "\n")
        if (state["user_turn"] and state["nudged"] < REPLY_NUDGES
                and not (state["replied"] or _visible(response))):
            # Asked "how is it going?" and answered only with this tool (or only inside
            # hidden <thinking>/<summary> tags): the user saw nothing. Push back up to
            # REPLY_NUDGES times, then end the turn regardless.
            state["nudged"] += 1
            return StepOutcome(REPLY_FIRST, next_prompt=REPLY_FIRST + "\n")
        if (state["role"] == "member" and not state["user_turn"]
                and not state["posted"] and state["member_nudged"] < 1):
            state["member_nudged"] += 1
            return StepOutcome(MEMBER_REPORT, next_prompt=MEMBER_REPORT + "\n")
        msg = "Turn ended; waiting to be woken by a mention or a quiet board."
        if note:
            msg += " Note: " + note
        # No next_prompt: the agent loop treats this as CURRENT_TASK_DONE and stops.
        return StepOutcome(msg, next_prompt=None)

    end_turn.__name__ = END_TURN

    def setup():
        # A failed role lookup must not silently turn a swarm session into a plain
        # one for the whole run: leave it unchecked and retry on the next hook call,
        # up to ROLE_TRIES attempts.
        state["tries"] += 1
        try:
            info = host.call("swarm", {"op": "role", "session_id": host.session_id}, 30.0) or {}
        except Exception as exc:
            if state["tries"] >= ROLE_TRIES:
                state["checked"] = True
                log.warning("swarm role lookup failed %d times for session %s, giving up: %s",
                            state["tries"], host.session_id, exc)
            else:
                log.warning("swarm role lookup failed for session %s (attempt %d/%d): %s",
                            host.session_id, state["tries"], ROLE_TRIES, exc)
            return
        state["checked"] = True
        state["role"], state["info"] = info.get("role"), info
        if state["role"] not in ("coordinator", "member"):
            return
        table = dict(BOARD_TOOLS)
        table.update(COORD_TOOLS if state["role"] == "coordinator" else MEMBER_TOOLS)
        state["table"] = table
        names = set(tools.names())
        for name, (schema, op) in table.items():
            if name not in names:
                ctx.scope.add(tools.register(schema, handler_for(op, name)))
        if END_TURN not in names:
            ctx.scope.add(tools.register(END_TURN_TOOL, end_turn))

    def before(gactx, nxt):
        if not state["checked"]:
            setup()
        text = gactx.get("user_input") if isinstance(gactx, dict) else None
        state["user_turn"] = isinstance(text, str) and not text.lstrip().startswith(WAKE_TAG)
        state["replied"] = state["batched"] = state["posted"] = False
        state["nudged"] = state["member_nudged"] = 0
        return nxt(gactx)

    def llm_before(gactx, nxt):
        # A user message steered into a running turn (e.g. a progress question while the
        # coordinator was woken by the board) makes the rest of the turn a user turn:
        # the earlier text answered someone else, so a fresh reply is owed.
        msgs = gactx.get("messages") if isinstance(gactx, dict) else None
        last = msgs[-1] if isinstance(msgs, list) and msgs and isinstance(msgs[-1], dict) else {}
        text = last.get("content") if last.get("role") == "user" else None
        if isinstance(text, list):
            text = "\n".join(p.get("text", "") for p in text if isinstance(p, dict))
        if isinstance(text, str) and STEER_TAG in text:
            state["user_turn"] = True
            state["replied"], state["nudged"] = False, 0
        return nxt(gactx)

    def llm_after(gactx, nxt):
        if isinstance(gactx, dict) and _visible(gactx.get("response")):
            state["replied"] = True
        return nxt(gactx)

    def role_prompt(*, full=True, acp=False):
        info = state["info"]
        context = _board_context(info)
        if not full:
            return _team(info) + context
        if state["role"] == "coordinator":
            out = COORD_PROMPT
            if acp:
                out = out.replace("call swarm_end_turn", "finish your reply")
            if info.get("members"):
                out += "\nCurrent members: " + json.dumps(info["members"], ensure_ascii=False) + "\n"
            return out + context
        if state["role"] == "member":
            groups = info.get("groups") or []
            template = MEMBER_PROMPT.replace("call swarm_end_turn", "finish your reply") if acp else MEMBER_PROMPT
            out = template.format(
                name=info.get("name", "?"), role=info.get("member_role", ""),
                groups=("Your groups: " + ", ".join("@" + g for g in groups) + "\n") if groups else "",
                brief=(info.get("brief") or "(none)").strip(), team=_team(info))
            if info.get("handoff"):
                out += "Handoff: " + info["handoff"] + "\n"
            return out + context
        return ""

    class SwarmBridge:
        def role(self):
            if not state["checked"]:
                setup()
            return state["role"] if state.get("table") else None

        def tools(self):
            # Ending a reply ends the ACP turn. END_TURN is native-only.
            return [schema for schema, _ in state["table"].values()] if self.role() else []

        def call(self, name, args):
            if not self.role() or name not in state["table"]:
                return f"[Error] unavailable swarm tool: {name}"
            return rpc(state["table"][name][1], args)

        def prompt(self, full=True):
            return role_prompt(full=full, acp=True) if self.role() else ""

    bridge = SwarmBridge()
    ctx.provide("swarm.bridge", bridge)

    def prompt(text, nxt):
        role = bridge.role()
        text = nxt(text)
        return text + "\n" + role_prompt() if role else text

    ctx.on("ga.agent_before", before)
    ctx.on("ga.llm_before", llm_before)
    ctx.on("ga.llm_after", llm_after)
    ctx.on("ga.system_prompt", prompt)
