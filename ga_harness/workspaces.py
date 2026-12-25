"""Workspace/project state, independent of any frontend or GA imports.

Workspace is an execution base, NOT a security sandbox. Changing scope starts or
selects another conversation; it never relabels an existing conversation's history.
"""
from __future__ import annotations

import copy
from pathlib import Path
import re
import threading
import time
import uuid

_HARNESS_CONTEXT_BLOCK = re.compile(
    r"(?:^|\n)\[Harness execution context\]\n"
    r"Actual tool working directory \(cwd\): [^\n]*\n"
    r"This overrides any default cwd above\.[^\n]*\n"
    r"(?:No project is selected\.[^\n]*\n)?"
)


class Workspaces:
    def __init__(self, sessions, default_workspace, projects_root=None):
        self.sessions = sessions
        # Directory holding per-project memory folders (GA's temp/projects); None = unmanaged.
        self.projects_root = Path(projects_root) if projects_root else None
        self.default_workspace = self.directory(str(Path(default_workspace).expanduser().resolve()))
        self.active = None
        sessions.root_scope = self.root_scope
        with sessions.lock:
            sessions.current(light=True)    # only sets up the tables; the messages are not needed
            with sessions._db() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace TEXT NOT NULL,
                    rules TEXT NOT NULL, memory TEXT NOT NULL, updated REAL NOT NULL)""")
                columns = {r[1] for r in db.execute("PRAGMA table_info(projects)")}
                if "pinned" not in columns:
                    db.execute("ALTER TABLE projects ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
                # Folders under projects_root whose project was deleted here; not re-listed.
                db.execute("CREATE TABLE IF NOT EXISTS project_ignored (name TEXT PRIMARY KEY COLLATE NOCASE)")
                # `workspace` is stored behind the large `state`, so reading it from every row took 5 s of a
                # start when the file was not cached. The subquery finds the rows in an index instead.
                db.execute("UPDATE sessions SET workspace=? WHERE id IN "
                           "(SELECT id FROM sessions WHERE workspace='')",
                           (self.default_workspace,))

    @staticmethod
    def directory(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("workspace must be an existing absolute directory")
        path = Path(value.strip()).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("workspace must be an existing absolute directory on the server")
        return str(path.resolve())

    @staticmethod
    def text(value, label, limit, required=False):
        if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
            raise ValueError(f"{label} must contain {'1' if required else '0'}-{limit} characters")
        return value.strip() if required else value

    @staticmethod
    def project_name(value):
        """Project names double as GA project_mode directories under temp/projects."""
        name = Workspaces.text(value, "name", 120, True)
        if re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name in (".", "..") or name.endswith("."):
            raise ValueError('name must be a valid folder name (no \\ / : * ? " < > |)')
        return name

    @staticmethod
    def ga_project(agent, context):
        """Activate GA's official plugins/project_mode for this request (None = off)."""
        project = (context or {}).get("project")
        if agent is not None:
            agent._ga_project_mode_name = project["name"] if project else None

    def project_workspace(self, project):
        """A project's own workspace is optional; blank means the global default."""
        return self.directory(project["workspace"]) if project and project["workspace"] else self.default_workspace

    def root_scope(self, base, project_id=None):
        """A new root chat never takes another chat's directory: a chat created in a
        project (explicit project_id) starts in the project's directory, an unbound
        one in the default. Sessions.create passes project_id="" unless told otherwise."""
        pid = base["project_id"] if project_id is None else project_id
        project = next((p for p in self.projects() if p["id"] == pid), None) if pid else None
        return (self.project_workspace(project), pid) if project else (self.default_workspace, "")

    def project_for_name(self, name):
        """Find (or create, with the default workspace) the project called `name`.

        Used by importers; unlike change() it never switches the current chat.
        Returns None when the name is invalid or its project was deleted here.
        """
        try:
            name = self.project_name(name)
        except ValueError:
            return None
        with self.sessions.lock, self.sessions._db() as db:
            row = db.execute("SELECT * FROM projects WHERE lower(name)=lower(?) ORDER BY updated DESC, id",
                             (name,)).fetchone()
            if row is None:
                if db.execute("SELECT 1 FROM project_ignored WHERE name=?", (name,)).fetchone():
                    return None
                pid = uuid.uuid4().hex
                db.execute("INSERT INTO projects (id, name, workspace, rules, memory, updated) VALUES (?, ?, ?, ?, ?, ?)", (pid, name, "", "", "", time.time()))
                row = db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
            return {k: row[k] for k in ("id", "name", "workspace", "updated", "pinned")}

    def _unique_name(self, db, name, pid):
        # Names map to memory folders; Windows folders are case-insensitive.
        if db.execute("SELECT 1 FROM projects WHERE lower(name)=lower(?) AND id<>?", (name, pid)).fetchone():
            raise ValueError("a project with this name already exists")

    def _move_memory(self, old, new):
        """Rename the project's memory folder with the project, never merging into another one."""
        if self.projects_root is None or old == new:
            return
        src, dst = self.projects_root / old, self.projects_root / new
        if not src.is_dir():
            return
        if dst.exists() and not (old.lower() == new.lower()):
            raise ValueError("memory folder for this name already exists: " + str(dst))
        src.rename(dst)

    def _discover(self, db):
        """List folders under projects_root (GA's temp/projects) as projects.

        A folder made outside ga-harness (GA's own project_mode, a copy from another
        machine) becomes a project with the default workspace. Folders whose project was
        deleted here stay hidden until a project with that name is created again.
        """
        if self.projects_root is None:
            return
        try:
            folders = [d for d in self.projects_root.iterdir() if d.is_dir()]
        except OSError:
            return
        known = {r[0].lower() for r in db.execute("SELECT name FROM projects")}
        known |= {r[0].lower() for r in db.execute("SELECT name FROM project_ignored")}
        for folder in folders:
            name = folder.name
            if name.startswith(".") or name.lower() in known:
                continue
            try:
                self.project_name(name)
                updated = folder.stat().st_mtime
            except (ValueError, OSError):
                continue
            db.execute("INSERT INTO projects (id, name, workspace, rules, memory, updated) VALUES (?, ?, ?, ?, ?, ?)",
                       (uuid.uuid4().hex, name, "", "", "", updated))
            known.add(name.lower())

    def projects(self):
        with self.sessions.lock, self.sessions._db() as db:
            return [{k: r[k] for k in ("id", "name", "workspace", "updated", "pinned")}
                    for r in db.execute("SELECT * FROM projects ORDER BY pinned DESC, updated DESC, id")]

    def current(self):
        return self.context(self.sessions.current(light=True)["id"])

    def context(self, session_id):
        """Resolve a pinned session, independently of the UI's selection."""
        with self.sessions.lock:
            current = self.sessions.get(session_id, light=True)
            project = next((p for p in self.projects() if p["id"] == current["project_id"]), None)
            if current["project_id"] and project is None:
                raise ValueError("project no longer exists")
            return {"workspace": self.directory(current["workspace"] or self.default_workspace),
                    "project_id": current["project_id"], "project": project}

    def snapshot(self):
        with self.sessions.lock:
            # Own connection, before any other: projects() may run inside open transactions.
            with self.sessions._db() as db:
                self._discover(db)
            return {**self.current(), "projects": self.projects(), "default_workspace": self.default_workspace}

    def _enter(self, db, workspace, project_id):
        """Bind the current conversation if it has no history, else open a new one."""
        store = self.sessions
        row = db.execute("SELECT id, messages, workspace, project_id FROM sessions WHERE id=? AND deleted=0",
                         (store._current_id(db),)).fetchone()
        if row is not None and store._blank(db, row["id"], row["messages"]):
            db.execute("UPDATE sessions SET workspace=?, project_id=?, updated=? WHERE id=?",
                       (workspace, project_id, time.time(), row["id"]))
            return row["id"]
        sid = store._new(db, workspace, project_id)
        store._select(db, sid)
        return sid

    def change(self, body, *, tail=None):
        """Must be called while idle; web callers also hold the frontend lock."""
        store = self.sessions
        with store.lock:
            if not store.parallel:  # isolated runs never touch the shared agent
                store._idle()
            action = body.get("action")
            if action in ("create", "update"):
                # Rules/notes columns are kept for old databases but no longer used:
                # project memory lives in GA's temp/projects/<name>/project_memory.md.
                # A project is a durable identity (name -> memory directory); its workspace
                # is an optional default for new chats. Blank = the global default workspace.
                # Creating a name whose memory folder already exists attaches to that memory.
                name = self.project_name(body.get("name"))
                pid = body.get("id") if action == "update" else uuid.uuid4().hex
                given = body.get("workspace")
                workspace = self.directory(given) if isinstance(given, str) and given.strip() else ""
                with store._db() as db:
                    self._unique_name(db, name, pid)
                    db.execute("DELETE FROM project_ignored WHERE name=?", (name,))
                    if action == "create":
                        db.execute("INSERT INTO projects (id, name, workspace, rules, memory, updated) VALUES (?, ?, ?, ?, ?, ?)",
                                   (pid, name, workspace, "", "", time.time()))
                        self._enter(db, workspace or self.default_workspace, pid)
                    else:
                        old = db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
                        if old is None:
                            raise ValueError("project not found")
                        if body.get("updated") != old["updated"]:
                            raise RuntimeError("project changed in another tab; reopen before saving")
                        # Existing chats keep their own workspace; only new chats use the new default.
                        # Renaming moves the memory folder (validated before the row changes).
                        self._move_memory(old["name"], name)
                        db.execute("UPDATE projects SET name=?, workspace=?, updated=? WHERE id=?",
                                   (name, workspace, time.time(), pid))
                if action == "create":
                    from .sessions import restore
                    restore(store.agent, {})
            elif action in ("pin", "unpin"):
                # Presentation only: preserve edit timestamps, selection and chat history.
                pid = body.get("id")
                if not isinstance(pid, str) or not pid:
                    raise ValueError("invalid project id")
                with store._db() as db:
                    if db.execute("UPDATE projects SET pinned=? WHERE id=?",
                                  (1 if action == "pin" else 0, pid)).rowcount != 1:
                        raise ValueError("project not found")
            elif action == "workspace":
                directory = self.directory(body.get("workspace"))
                return store.change("new", workspace=directory, project_id="", tail=tail)
            elif action == "enter":
                # Conversation-level scope: an empty conversation is rebound in place;
                # one with history stays untouched and a new conversation is opened.
                pid = body.get("id", "")
                if not isinstance(pid, str):
                    raise ValueError("invalid project id")
                if pid:
                    project = next((p for p in self.projects() if p["id"] == pid), None)
                    if project is None:
                        raise ValueError("project not found")
                    directory = self.project_workspace(project)
                elif body.get("workspace"):
                    directory = self.directory(body.get("workspace"))
                else:
                    directory = self.default_workspace
                with store._db() as db:
                    self._enter(db, directory, pid)
                selected = store.current(tail=tail)
                from .sessions import restore
                if not selected["messages"]:
                    restore(store.agent, {})
                return selected
            elif action == "delete":
                # Unlink chats (they move to the no-project list); memory files are kept.
                pid = body.get("id")
                with store._db() as db:
                    if db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone() is None:
                        raise ValueError("project not found")
                    db.execute("UPDATE sessions SET project_id='' WHERE project_id=?", (pid,))
                    name = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
                    db.execute("DELETE FROM projects WHERE id=?", (pid,))
                    # Its memory folder is kept; don't let discovery list it again.
                    db.execute("INSERT OR IGNORE INTO project_ignored VALUES (?)", (name,))
            elif action == "move":
                # Re-file one chat under another project (or none); its workspace and
                # history stay, only future turns use the new project's memory.
                sid, pid = body.get("session_id"), body.get("project_id", "")
                if not isinstance(sid, str) or not isinstance(pid, str):
                    raise ValueError("invalid session or project id")
                if pid and not any(p["id"] == pid for p in self.projects()):
                    raise ValueError("project not found")
                if sid in getattr(store, "active", ()):
                    raise RuntimeError("wait for this chat's run to finish")
                with store._db() as db:
                    if db.execute("UPDATE sessions SET project_id=? WHERE id=? AND deleted=0",
                                  (pid, sid)).rowcount != 1:
                        raise ValueError("session not found")
            elif action == "select":
                pid = body.get("id", "")
                if not isinstance(pid, str):
                    raise ValueError("invalid project id")
                project = next((p for p in self.projects() if p["id"] == pid), None)
                if pid and project is None:
                    raise ValueError("project not found")
                target = next((s for s in store.listing() if s["project_id"] == pid), None)
                if target:
                    return store.change("select", target["id"], tail=tail)
                return store.change("new", workspace=self.project_workspace(project),
                                    project_id=pid, tail=tail)
            else:
                raise ValueError("unknown workspace action")
            return store.current(tail=tail)

    def request(self, request, nxt):
        """Reserve selection BEFORE queueing; keep it reserved until GA really stops.

        A timeout may return before GA finishes aborting. In that case the release
        thread drains its queue before allowing another scope or request.
        """
        store = self.sessions
        with store.lock:
            store._idle()
            context = self.current()
            context["workspace"] = self.directory(context["workspace"])
            self.active = context
            self.ga_project(store.agent, context)
            store.reserved = True
        try:
            return nxt(request)
        finally:
            def release():
                q = getattr(store.agent, "task_queue", None)
                if q is not None:
                    q.join()
                with store.lock:
                    if self.active is context:
                        self.active = None
                        store.reserved = False
                        store.save(store.current()["messages"])
            q = getattr(store.agent, "task_queue", None)
            if getattr(q, "unfinished_tasks", 0):
                threading.Thread(target=release, name="workspace-drain", daemon=True).start()
            else:
                release()

    def bind(self, g, nxt):
        """GA's existing agent_before hook receives the actual mutable handler."""
        handler = g.get("handler")
        if handler is not None and getattr(handler, "parent", None) is self.sessions.agent:
            if self.active is None:
                raise RuntimeError("no reserved workspace for this request")
            handler.cwd = self.active["workspace"]
            Workspaces.ga_project(handler.parent, self.active)
        return nxt(g)

    def inject(self, g, nxt):
        """Inject the pinned scope into GA's system message without overwriting it on Turn 2+.

        GA sends the full system message on turn 1 and replaces ``messages`` with only
        the new user/tool_results turn afterwards; ``NativeToolClient`` keeps
        ``backend.system`` from turn 1 unless a later call includes a ``role="system"``
        entry. Inserting a synthetic system message when none is present would wipe out
        GA's base prompt and bust prompt caching.
        """
        handler = g.get("handler")
        if handler is not None and getattr(handler, "parent", None) is self.sessions.agent and self.active:
            context = self.active
            project = context["project"]
            text = ("[Harness execution context]\n"
                    f"Actual tool working directory (cwd): {context['workspace']}\n"
                    "This overrides any default cwd above. Relative tool paths resolve here. "
                    "This directory is not a security sandbox.\n")
            if not project:
                text += "No project is selected. Do not use any project's memory.\n"
            messages = g.get("messages", [])
            system = next((m for m in messages if isinstance(m, dict) and m.get("role") == "system"), None)
            if system is not None and isinstance(system.get("content"), str):
                original = _HARNESS_CONTEXT_BLOCK.sub("", system["content"]).rstrip("\n")
                original = re.sub(r"(?m)^cwd = .*?$", "cwd = " + context["workspace"].replace("\\", "\\\\") + " (./)", original, count=1)
                system["content"] = (original + "\n" + text) if original else text
        return nxt(g)
