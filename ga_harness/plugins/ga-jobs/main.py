"""ga-jobs: background job primitives and automatic promotion of long code_run (#36).

Registers ``job_start``, ``job_status``, and ``job_stop`` on ``ga.tools``.
Calls are forwarded to the host's ``jobs`` RPC (``ga_harness.jobs.JobManager``) so
child processes, exit codes, and logs survive across turns and worker restarts.
Also wraps ``GenericAgentHandler.do_code_run`` (without editing GA source) so
requests with ``timeout > 600`` are automatically promoted to a tracked background
job instead of being rejected unexecuted.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import tempfile

RPC_TIMEOUT = 60.0
CODE_RUN_MAX_TIMEOUT = 600

JOB_START_TOOL = {
    "type": "function",
    "function": {
        "name": "job_start",
        "description": (
            "Start a long-running command or script in the background (managed by the host process, "
            "surviving across turns and worker restarts). Stdout/stderr are redirected unbuffered to a "
            "readable log file. Returns {job_id, pid, status, cwd, started_iso, log_path}."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Shell command or script source to execute."},
                "type": {
                    "type": "string",
                    "enum": ["shell", "python", "powershell", "bash"],
                    "description": "Execution mode: 'shell' (default command line), 'python', 'powershell', or 'bash'.",
                },
                "cwd": {"type": "string", "description": "Optional working directory (relative to workspace or absolute)."},
                "name": {"type": "string", "description": "Optional short label for this job."},
            },
            "required": ["cmd"],
        },
    },
}

JOB_STATUS_TOOL = {
    "type": "function",
    "function": {
        "name": "job_status",
        "description": (
            "Inspect a background job's live status ({running, status, pid, exit_code, elapsed, "
            "log_size, last_output_age, tail}) or omit job_id to list recent background jobs."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Job ID returned by job_start. Omit to list all jobs."},
                "tail_lines": {"type": "integer", "description": "Number of trailing log lines to return (default 40, max 200)."},
                "limit": {"type": "integer", "description": "Max jobs to return when listing (default 30)."},
                "this_session": {"type": "boolean", "description": "When listing, only show jobs started by this session."},
            },
        },
    },
}

JOB_STOP_TOOL = {
    "type": "function",
    "function": {
        "name": "job_stop",
        "description": "Stop a running background job (graceful terminate first, force-kill process tree after force_after seconds).",
        "parameters": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Job ID to stop."},
                "force_after": {"type": "number", "description": "Seconds to wait before force killing (default 5)."},
            },
            "required": ["job_id"],
        },
    },
}


def _resolve_cwd(handler, raw_cwd):
    base = getattr(handler, "cwd", None) or os.getcwd()
    if not raw_cwd:
        return os.path.normpath(os.path.abspath(base))
    return os.path.normpath(os.path.abspath(os.path.join(base, str(raw_cwd))))


def _parse_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_bool(value, default=False):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "on")
    return default if value is None else bool(value)


def apply(ctx, config):
    tools = ctx.get("ga.tools") if ctx.has("ga.tools") else None
    if tools is None:
        return None
    host = ctx.get("run.host") if ctx.has("run.host") else None
    local_mgr = [None]

    def _call(body):
        if host is not None:
            payload = dict(body)
            payload.setdefault("session_id", getattr(host, "session_id", ""))
            return host.call("jobs", payload, RPC_TIMEOUT)
        if local_mgr[0] is None:
            from ga_harness.jobs import JobManager
            local_mgr[0] = JobManager(os.path.join(tempfile.gettempdir(), "gah-local-jobs"))
            ctx.scope.add(local_mgr[0].close)
        return local_mgr[0].rpc(body)

    def _outcome(fn):
        StepOutcome = importlib.import_module("agent_loop").StepOutcome
        try:
            res = fn()
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        return StepOutcome(json.dumps(res, ensure_ascii=False, separators=(",", ":")), next_prompt="\n")

    def job_start(handler, args, response):
        args = args if isinstance(args, dict) else {}
        return _outcome(lambda: _call({
            "op": "start",
            "cmd": args.get("cmd") or args.get("script") or "",
            "type": args.get("type") or "shell",
            "cwd": _resolve_cwd(handler, args.get("cwd")),
            "name": args.get("name") or "",
        }))

    def job_status(handler, args, response):
        args = args if isinstance(args, dict) else {}
        return _outcome(lambda: _call({
            "op": "status",
            "job_id": args.get("job_id") or "",
            "tail_lines": args.get("tail_lines", 40),
            "limit": args.get("limit", 30),
            "this_session": bool(args.get("this_session")),
        }))

    def job_stop(handler, args, response):
        args = args if isinstance(args, dict) else {}
        return _outcome(lambda: _call({
            "op": "stop",
            "job_id": args.get("job_id") or "",
            "force_after": args.get("force_after", 5.0),
        }))

    job_start.__name__ = "job_start"
    job_status.__name__ = "job_status"
    job_stop.__name__ = "job_stop"

    ctx.scope.add(tools.register(JOB_START_TOOL, job_start))
    ctx.scope.add(tools.register(JOB_STATUS_TOOL, job_status))
    ctx.scope.add(tools.register(JOB_STOP_TOOL, job_stop))

    # Wrap GenericAgentHandler.do_code_run so timeout > 600 promotes to a tracked
    # background job instead of failing unexecuted (without modifying GA source).
    cls = getattr(tools, "cls", None)
    orig_code_run = getattr(cls, "do_code_run", None) if cls is not None else None
    if callable(orig_code_run) and not getattr(orig_code_run, "_gah_jobs_wrapped", False):
        def wrapped_code_run(self, args, response):
            if hasattr(tools, "disabled_names") and "code_run" in tools.disabled_names():
                return orig_code_run(self, args, response)
            timeout = _parse_int((args or {}).get("timeout", 60), 60)
            inline_eval = _parse_bool((args or {}).get("inline_eval", False), False)
            if timeout <= CODE_RUN_MAX_TIMEOUT or inline_eval:
                return orig_code_run(self, args, response)
            code_type = (args or {}).get("type") or "python"
            code = (args or {}).get("code") or (args or {}).get("script")
            if not code and hasattr(self, "_extract_code_block"):
                try:
                    code = self._extract_code_block(response, code_type)
                except Exception:
                    code = None
            if not code or not str(code).strip():
                return orig_code_run(self, args, response)
            if not (args or {}).get("type") and re.match(
                r"^\s*(ls|cd|pwd|dir|echo|cat|git|pip|npm|curl|ssh)(\s|$)", str(code)
            ):
                code_type = "shell"
            if code_type not in ("shell", "python", "powershell", "bash"):
                code_type = "shell"
            cwd = _resolve_cwd(self, (args or {}).get("cwd"))
            StepOutcome = importlib.import_module("agent_loop").StepOutcome
            try:
                res = _call({
                    "op": "start",
                    "cmd": str(code),
                    "type": code_type,
                    "cwd": cwd,
                    "name": f"code_run ({timeout}s)",
                })
                res = {
                    **res,
                    "promoted_from": "code_run",
                    "requested_timeout": timeout,
                    "note": (
                        f"code_run timeout ({timeout}s) exceeded {CODE_RUN_MAX_TIMEOUT}s; "
                        "automatically promoted to a host-managed background job. "
                        "Use job_status(job_id) to inspect progress/exit_code/tail or job_stop(job_id) to stop it."
                    ),
                }
            except Exception as exc:
                res = {"ok": False, "promoted_from": "code_run", "error": str(exc)}
            return StepOutcome(json.dumps(res, ensure_ascii=False, separators=(",", ":")), next_prompt="\n")

        wrapped_code_run._gah_jobs_wrapped = True
        setattr(cls, "do_code_run", wrapped_code_run)

        def restore_code_run():
            if getattr(cls, "do_code_run", None) is wrapped_code_run:
                setattr(cls, "do_code_run", orig_code_run)

        ctx.scope.add(restore_code_run)
