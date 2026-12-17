"""Host-managed background jobs for long-running tasks (#36).

Jobs live in the long-lived host process so ``Popen`` handles, exit codes, and
log streams survive across agent turns and short-lived worker subprocesses.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

log = logging.getLogger("ga_harness.jobs")

MAX_JOBS = 200
DEFAULT_TAIL_LINES = 40
MAX_TAIL_LINES = 200
MAX_TAIL_BYTES = 16 * 1024
DEFAULT_FORCE_AFTER = 5.0
SHELL_TYPES = ("shell", "python", "powershell", "bash")


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _pid_alive(pid: int | None) -> bool:
    """Best-effort cross-platform PID liveness check without using os.kill on Windows."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _tail_file(path: Path, lines: int = DEFAULT_TAIL_LINES, max_bytes: int = MAX_TAIL_BYTES) -> tuple[str, int, float | None]:
    """Return ``(tail_text, file_size, mtime)`` without reading huge logs into memory."""
    try:
        st = path.stat()
    except OSError:
        return "", 0, None
    size = st.st_size
    if size == 0 or lines <= 0:
        return "", size, st.st_mtime
    read_size = min(size, max(max_bytes, lines * 256))
    try:
        with path.open("rb") as fh:
            if size > read_size:
                fh.seek(size - read_size)
            raw = fh.read(read_size)
    except OSError:
        return "", size, st.st_mtime
    text = raw.decode("utf-8", errors="replace")
    all_lines = text.splitlines()
    if size > read_size and len(all_lines) > 1:
        all_lines = all_lines[1:]  # drop partial leading line
    tail = "\n".join(all_lines[-lines:])
    if len(tail) > max_bytes:
        tail = tail[-max_bytes:]
    return tail, size, st.st_mtime


class JobManager:
    """Persistent background job registry owned by the host process."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.registry_path = self.root / "registry.json"
        self.lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._jobs: dict[str, dict] = {}
        self._load()

    def _load(self):
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except Exception:
            log.warning("jobs: cannot read %s; starting empty", self.registry_path, exc_info=True)
            raw = {}
        items = raw.get("jobs") if isinstance(raw, dict) else {}
        if isinstance(items, dict):
            self._jobs = {k: dict(v) for k, v in items.items() if isinstance(v, dict)}
        for job in self._jobs.values():
            if job.get("status") == "running" and not _pid_alive(job.get("pid")):
                job["status"] = "exited"
                if job.get("finished_at") is None:
                    job["finished_at"] = time.time()

    def _save(self):
        tmp = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if len(self._jobs) > MAX_JOBS:
                ordered = sorted(
                    self._jobs.items(),
                    key=lambda kv: (kv[1].get("status") == "running", kv[1].get("started_at") or 0),
                )
                for jid, _ in ordered[:-MAX_JOBS]:
                    if jid not in self._procs:
                        self._jobs.pop(jid, None)
            fd, tmp = tempfile.mkstemp(prefix=".jobs-", suffix=".json", dir=str(self.root))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "jobs": self._jobs}, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.registry_path)
            tmp = None
        except Exception:
            log.warning("jobs: cannot save %s", self.registry_path, exc_info=True)
        finally:
            if tmp is not None:
                Path(tmp).unlink(missing_ok=True)

    def _watch(self, job_id: str, proc: subprocess.Popen):
        try:
            code = proc.wait()
        except Exception:
            code = None
        now = time.time()
        with self.lock:
            self._procs.pop(job_id, None)
            job = self._jobs.get(job_id)
            if job is not None:
                job["exit_code"] = code
                if job.get("finished_at") is None:
                    job["finished_at"] = now
                if job.get("status") == "running":
                    job["status"] = "done" if code == 0 else "failed"
                self._save()

    def _refresh(self, job_id: str):
        job = self._jobs.get(job_id)
        if job is None:
            return None
        proc = self._procs.get(job_id)
        if proc is not None:
            code = proc.poll()
            if code is not None:
                self._procs.pop(job_id, None)
                job["exit_code"] = code
                if job.get("finished_at") is None:
                    job["finished_at"] = time.time()
                if job.get("status") == "running":
                    job["status"] = "done" if code == 0 else "failed"
                self._save()
        elif job.get("status") == "running" and not _pid_alive(job.get("pid")):
            job["status"] = "exited"
            if job.get("finished_at") is None:
                job["finished_at"] = time.time()
            self._save()
        return job

    def start(self, cmd: str, *, cwd: str | None = None, shell_type: str = "shell",
              name: str = "", env: dict | None = None, session_id: str = "") -> dict:
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError("cmd is required")
        kind = str(shell_type or "shell").strip().lower()
        if kind not in SHELL_TYPES:
            raise ValueError(f"type must be one of: {', '.join(SHELL_TYPES)}")
        work_dir = Path(cwd).expanduser().resolve() if cwd else Path.cwd()
        if not work_dir.is_dir():
            raise ValueError(f"cwd does not exist or is not a directory: {work_dir}")

        self.root.mkdir(parents=True, exist_ok=True)
        job_id = f"job-{uuid.uuid4().hex[:10]}"
        log_path = self.root / f"{job_id}.log"
        script_path = None
        use_shell = False

        if kind == "python":
            script_path = self.root / f"{job_id}.py"
            script_path.write_text(cmd, encoding="utf-8")
            argv: str | list[str] = [sys.executable, "-u", str(script_path)]
        elif kind == "powershell":
            script_path = self.root / f"{job_id}.ps1"
            script_path.write_text(cmd, encoding="utf-8-sig")
            exe = "powershell" if os.name == "nt" else "pwsh"
            argv = [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)]
        elif kind == "bash":
            script_path = self.root / f"{job_id}.sh"
            script_path.write_text(cmd, encoding="utf-8", newline="\n")
            argv = ["bash", str(script_path)]
        else:
            argv = cmd
            use_shell = True

        child_env = os.environ.copy()
        child_env.setdefault("PYTHONUNBUFFERED", "1")
        child_env.setdefault("PYTHONIOENCODING", "utf-8")
        if isinstance(env, dict):
            for k, v in env.items():
                if isinstance(k, str) and v is not None:
                    child_env[k] = str(v)

        kwargs: dict = {
            "cwd": str(work_dir),
            "env": child_env,
            "stdin": subprocess.DEVNULL,
            "shell": use_shell,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            kwargs["start_new_session"] = True

        with log_path.open("ab") as log_fh:
            proc = subprocess.Popen(argv, stdout=log_fh, stderr=subprocess.STDOUT, **kwargs)

        now = time.time()
        record = {
            "job_id": job_id,
            "name": str(name or "").strip()[:120],
            "cmd": cmd[:2000],
            "type": kind,
            "cwd": str(work_dir),
            "pid": proc.pid,
            "status": "running",
            "exit_code": None,
            "started_at": now,
            "finished_at": None,
            "log_path": str(log_path),
            "script_path": str(script_path) if script_path else "",
            "session_id": str(session_id or ""),
        }
        with self.lock:
            self._procs[job_id] = proc
            self._jobs[job_id] = record
            self._save()
        threading.Thread(target=self._watch, args=(job_id, proc), name=f"gah-{job_id}", daemon=True).start()
        return {
            "ok": True,
            "job_id": job_id,
            "name": record["name"],
            "pid": proc.pid,
            "status": "running",
            "type": kind,
            "cwd": record["cwd"],
            "started_at": round(now, 3),
            "started_iso": _iso(now),
            "log_path": record["log_path"],
        }

    def status(self, job_id: str, *, tail_lines: int = DEFAULT_TAIL_LINES) -> dict:
        try:
            n = max(0, min(MAX_TAIL_LINES, int(tail_lines)))
        except (TypeError, ValueError):
            n = DEFAULT_TAIL_LINES
        with self.lock:
            job = self._refresh(job_id)
            if job is None:
                raise ValueError(f"unknown job_id: {job_id!r}")
            snap = dict(job)
        now = time.time()
        end = snap.get("finished_at") or now
        elapsed = max(0.0, round(end - (snap.get("started_at") or now), 2))
        log_path = Path(snap["log_path"])
        tail, log_size, log_mtime = _tail_file(log_path, lines=n)
        out_age = max(0.0, round(now - log_mtime, 2)) if log_mtime is not None else None
        return {
            "ok": True,
            "job_id": snap["job_id"],
            "name": snap.get("name") or "",
            "running": snap.get("status") == "running",
            "status": snap.get("status") or "exited",
            "pid": snap.get("pid"),
            "exit_code": snap.get("exit_code"),
            "elapsed": elapsed,
            "started_iso": _iso(snap.get("started_at")),
            "finished_iso": _iso(snap.get("finished_at")),
            "cwd": snap.get("cwd") or "",
            "type": snap.get("type") or "shell",
            "log_path": snap["log_path"],
            "log_size": log_size,
            "last_output_age": out_age,
            "tail": tail,
        }

    def list_jobs(self, *, limit: int = 30, session_id: str | None = None) -> dict:
        try:
            lim = max(1, min(100, int(limit)))
        except (TypeError, ValueError):
            lim = 30
        with self.lock:
            ids = list(self._jobs)
            for jid in ids:
                self._refresh(jid)
            snaps = [dict(j) for j in self._jobs.values()]
        if session_id:
            snaps = [s for s in snaps if s.get("session_id") == session_id]
        snaps.sort(key=lambda s: s.get("started_at") or 0, reverse=True)
        now = time.time()
        rows = []
        for s in snaps[:lim]:
            end = s.get("finished_at") or now
            try:
                log_size = Path(s["log_path"]).stat().st_size
            except OSError:
                log_size = 0
            rows.append({
                "job_id": s["job_id"],
                "name": s.get("name") or "",
                "running": s.get("status") == "running",
                "status": s.get("status") or "exited",
                "pid": s.get("pid"),
                "exit_code": s.get("exit_code"),
                "elapsed": max(0.0, round(end - (s.get("started_at") or now), 2)),
                "started_iso": _iso(s.get("started_at")),
                "finished_iso": _iso(s.get("finished_at")),
                "cwd": s.get("cwd") or "",
                "log_path": s.get("log_path") or "",
                "log_size": log_size,
            })
        return {"ok": True, "jobs": rows}

    def stop(self, job_id: str, *, force_after: float = DEFAULT_FORCE_AFTER) -> dict:
        try:
            grace = max(0.2, min(30.0, float(force_after)))
        except (TypeError, ValueError):
            grace = DEFAULT_FORCE_AFTER
        with self.lock:
            job = self._refresh(job_id)
            if job is None:
                raise ValueError(f"unknown job_id: {job_id!r}")
            proc = self._procs.get(job_id)
            pid = job.get("pid")
            was_running = job.get("status") == "running"

        if was_running:
            if proc is not None:
                self._terminate_proc(proc, grace)
            elif isinstance(pid, int) and pid > 0 and _pid_alive(pid):
                self._terminate_pid(pid, grace)

        now = time.time()
        with self.lock:
            job = self._refresh(job_id)
            if job is not None:
                if was_running:
                    job["status"] = "stopped"
                    if job.get("finished_at") is None:
                        job["finished_at"] = now
                    self._save()
                snap = dict(job)
        end = snap.get("finished_at") or now
        return {
            "ok": True,
            "job_id": job_id,
            "was_running": was_running,
            "stopped": True,
            "running": snap.get("status") == "running",
            "status": snap.get("status"),
            "exit_code": snap.get("exit_code"),
            "elapsed": max(0.0, round(end - (snap.get("started_at") or now), 2)),
        }

    def _terminate_proc(self, proc: subprocess.Popen, grace: float):
        try:
            if os.name == "nt":
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=grace)
                    return
                except subprocess.TimeoutExpired:
                    pass
                # Kill whole process tree on Windows so shell children don't linger.
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=10, check=False,
                )
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except OSError:
                    proc.terminate()
                try:
                    proc.wait(timeout=grace)
                    return
                except subprocess.TimeoutExpired:
                    pass
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except OSError:
                    proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        except Exception:
            log.debug("jobs: terminate failed for pid %s", proc.pid, exc_info=True)

    def _terminate_pid(self, pid: int, grace: float):
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=10, check=False,
                )
                deadline = time.monotonic() + grace
                while time.monotonic() < deadline and _pid_alive(pid):
                    time.sleep(0.1)
                if _pid_alive(pid):
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=10, check=False,
                    )
            else:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    return
                deadline = time.monotonic() + grace
                while time.monotonic() < deadline and _pid_alive(pid):
                    time.sleep(0.1)
                if _pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
        except Exception:
            log.debug("jobs: terminate pid %s failed", pid, exc_info=True)

    def rpc(self, body, call=None) -> dict:
        payload = dict(body) if isinstance(body, dict) else {}
        op = str(payload.get("op") or "").strip().lower()
        sid = payload.get("session_id") or (getattr(call, "session_id", None) if call is not None else "")
        if op == "start":
            return self.start(
                payload.get("cmd") or payload.get("script") or "",
                cwd=payload.get("cwd"),
                shell_type=payload.get("type") or "shell",
                name=payload.get("name") or "",
                env=payload.get("env"),
                session_id=sid or "",
            )
        if op == "status":
            jid = payload.get("job_id")
            if not jid:
                return self.list_jobs(
                    limit=payload.get("limit", 30),
                    session_id=sid if payload.get("this_session") else None,
                )
            return self.status(str(jid), tail_lines=payload.get("tail_lines", DEFAULT_TAIL_LINES))
        if op == "list":
            return self.list_jobs(
                limit=payload.get("limit", 30),
                session_id=sid if payload.get("this_session") else None,
            )
        if op == "stop":
            jid = payload.get("job_id")
            if not jid:
                raise ValueError("job_id is required")
            return self.stop(str(jid), force_after=payload.get("force_after", DEFAULT_FORCE_AFTER))
        raise ValueError(f"unknown jobs op: {op!r}")

    def close(self, *, stop_running: bool = False):
        if stop_running:
            with self.lock:
                running_ids = list(self._procs)
            for jid in running_ids:
                try:
                    self.stop(jid, force_after=1.0)
                except Exception:
                    pass
        with self.lock:
            self._save()
