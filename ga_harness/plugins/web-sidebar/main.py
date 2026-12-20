"""web-sidebar: a right-hand workbench for ui-web -- file tree, file viewer/editor and Git changes.

Everything is fenced to a selected browsing root, independently of the chat's execution cwd.
All endpoints accept ``root=auto|workspace|project`` and an optional ``project_id`` (project mode only).
Auto uses the project's memory directory when its default workspace is blank and the chat has no
workspace override; otherwise it uses the workspace of ``sid`` (the current chat when absent).

GET  /api/p/web-sidebar/tree?sid=&path=DIR   -> {root, path, git, entries: [{name, type, size, status}], truncated}
GET  /api/p/web-sidebar/file?sid=&path=FILE  -> {path, abs, kind: text|image|binary, size, mtime, text, eol, bom, truncated}
POST /api/p/web-sidebar/file {sid, path, text, mtime, eol, bom} -> {path, size, mtime}   (409 when changed on disk)
GET  /api/p/web-sidebar/search?sid=&q=TEXT   -> {files: [path], truncated}
GET  /api/p/web-sidebar/git?sid=             -> {git, branch, files: [{path, status}]}
GET  /api/p/web-sidebar/diff?sid=&path=FILE  -> {path, diff, truncated}

Inspired by omdsh-dev/DSH-better-sidebar (MIT); see NOTICE.md. Written for GA Harness, no code shared.
"""
from collections import deque
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from . import office

HERE = Path(__file__).resolve().parent

TEXT_LIMIT = 1 << 20          # largest file opened (and saved) as text
DIFF_LIMIT = 400_000
LIST_LIMIT = 2000
SEARCH_LIMIT = 200
SEARCH_SCAN = 40_000
SEARCH_SECONDS = 2.0
GIT_TIMEOUT = 8
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build", ".next", "target"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg", ".avif"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".m4v", ".ogv", ".mkv"}
AUDIO_EXT = {".mp3", ".wav", ".ogg", ".oga", ".m4a", ".aac", ".flac", ".opus"}
# Viewed through the host's /api/file (range-streamed media, inline PDF), never read as text here.
MEDIA_KIND = {**{e: "image" for e in IMAGE_EXT}, **{e: "video" for e in VIDEO_EXT},
              **{e: "audio" for e in AUDIO_EXT}, ".pdf": "pdf"}
BOM = b"\xef\xbb\xbf"


class Fence(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def inside(root, rel, must_exist=True):
    """Resolve ``rel`` under ``root``; symlinks that leave the workspace are refused."""
    rel = str(rel or "").replace("\\", "/").strip("/")
    if "\x00" in rel or any(part == ".." for part in rel.split("/")):
        raise Fence(400, "invalid path")
    root = Path(os.path.realpath(root))
    target = Path(os.path.realpath(root / rel)) if rel else root
    if target != root and root not in target.parents:
        raise Fence(403, "path is outside the workspace")
    if must_exist and not target.exists():
        raise Fence(404, "not found")
    return root, target


def relpath(root, target):
    return "" if target == root else target.relative_to(root).as_posix()


def git(cwd, *args, ok=(0,)):
    """Run a read-only git command; None when git is missing, times out or fails."""
    cmd = ["git", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false", "-C", str(cwd), *args]
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=GIT_TIMEOUT, env=env, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode in ok else None


def git_top(root):
    out = git(root, "rev-parse", "--show-toplevel")
    top = out.decode("utf-8", "replace").strip() if out else ""
    return Path(os.path.realpath(top)) if top else None


def git_status(root):
    """{workspace-relative path: status letter} for the repository containing ``root``, or None.

    An untracked directory is reported once, with a trailing slash.
    """
    top = git_top(root)
    if top is None:
        return None
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal", "--", ".")
    if out is None:
        return None
    result, parts, i = {}, out.decode("utf-8", "replace").split("\0"), 0
    while i < len(parts):
        item = parts[i]
        i += 1
        if len(item) < 4:
            continue
        x, y, name = item[0], item[1], item[3:]
        if x in "RC":
            i += 1  # the original path follows a rename/copy
        if x == "?":
            code = "?"
        elif "U" in (x, y) or (x == y and x in "AD"):
            code = "U"
        else:
            code = x if x != " " else y
        target = Path(os.path.realpath(top / name.rstrip("/")))
        if target == root or root in target.parents:
            result[relpath(root, target) + ("/" if name.endswith("/") else "")] = code
    return result


def dir_status(status, rel):
    """Status letter for a directory: its own (untracked dir) or 'M' when anything below changed."""
    prefix = rel + "/"
    if prefix in status:
        return status[prefix]
    return "M" if any(key.startswith(prefix) for key in status) else ""


def under_untracked(status, rel):
    return next((code for key, code in status.items() if key.endswith("/") and (rel + "/").startswith(key)), "")


def list_dir(root, target, status):
    entries, truncated = [], False
    base = relpath(root, target)
    try:
        with os.scandir(target) as it:
            rows = sorted(it, key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError as e:
        raise Fence(403, f"cannot read directory: {e.strerror or e}")
    for entry in rows:
        if entry.name == ".git":
            continue
        if len(entries) >= LIST_LIMIT:
            truncated = True
            break
        rel = f"{base}/{entry.name}" if base else entry.name
        is_dir = entry.is_dir()
        try:
            st = entry.stat()
            size = 0 if is_dir else st.st_size
            mtime = st.st_mtime
        except OSError:
            size, mtime = 0, 0.0
        code = ""
        if status:
            code = (dir_status(status, rel) if is_dir else status.get(rel, "")) or under_untracked(status, rel)
        entries.append({"name": entry.name, "type": "dir" if is_dir else "file",
                        "size": size, "mtime": mtime, "status": code})
    return entries, truncated


def read_file(root, target):
    st = target.stat()
    out = {"path": relpath(root, target), "abs": str(target), "size": st.st_size, "mtime": str(st.st_mtime_ns),
           "kind": "binary", "text": "", "eol": "\n", "bom": False, "truncated": False}
    media = MEDIA_KIND.get(target.suffix.lower())
    if media:
        out["kind"] = media
        return out
    if target.suffix.lower() in office.OFFICE_EXT:
        # Rendered on demand by the ``office`` route; ``convert`` says whether LibreOffice can make a PDF.
        out.update(kind="office", convert=office.soffice() is not None)
        return out
    with open(target, "rb") as fh:
        data = fh.read(TEXT_LIMIT + 1)
    if b"\x00" in data[:8192]:
        return out
    out["truncated"] = len(data) > TEXT_LIMIT
    out["bom"] = data.startswith(BOM)
    body = data[len(BOM) if out["bom"] else 0:TEXT_LIMIT]
    try:
        text = body.decode("utf-8", "ignore" if out["truncated"] else "strict")
    except UnicodeDecodeError:
        return out
    out["eol"] = "\r\n" if "\r\n" in text else "\n"
    out.update(kind="text", text=text.replace("\r\n", "\n"))
    return out


def write_file(root, target, text, mtime, eol="\n", bom=False):
    if ".git" in target.relative_to(root).parts:
        raise Fence(403, "refusing to write inside .git")
    if not target.is_file():
        raise Fence(404, "not a file")
    before = target.stat()
    if str(before.st_mtime_ns) != str(mtime):
        raise Fence(409, "file changed on disk; reload before saving")
    data = text.replace("\r\n", "\n")
    if eol == "\r\n":
        data = data.replace("\n", "\r\n")
    data = (BOM if bom else b"") + data.encode("utf-8")
    if len(data) > TEXT_LIMIT:
        raise Fence(413, "file too large to save")
    fd, tmp = tempfile.mkstemp(prefix=".gah-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        try:
            os.chmod(tmp, before.st_mode & 0o7777)
        except OSError:
            pass
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    st = target.stat()
    return {"path": relpath(root, target), "size": st.st_size, "mtime": str(st.st_mtime_ns)}


def _no_git(root, target):
    if target != root and ".git" in target.relative_to(root).parts:
        raise Fence(403, "refusing to modify inside .git")


def create_entry(root, rel, kind, content=""):
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel:
        raise Fence(400, "path is required")
    if kind not in ("file", "dir"):
        raise Fence(400, "type must be file or dir")
    root, target = inside(root, rel, must_exist=False)
    if target == root:
        raise Fence(400, "invalid path")
    _no_git(root, target)
    if not target.parent.exists():
        raise Fence(404, "parent folder not found")
    if not target.parent.is_dir():
        raise Fence(400, "parent is not a folder")
    if target.exists() or target.is_symlink():
        raise Fence(409, "already exists")
    if kind == "dir":
        target.mkdir()
        st = target.stat()
        return {"path": relpath(root, target), "type": "dir", "size": 0, "mtime": st.st_mtime}
    if not isinstance(content, str):
        raise Fence(400, "content must be text")
    data = content.encode("utf-8")
    if len(data) > TEXT_LIMIT:
        raise Fence(413, "file too large")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(target), flags, 0o666)
    except FileExistsError:
        raise Fence(409, "already exists")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    st = target.stat()
    return {"path": relpath(root, target), "type": "file", "size": st.st_size, "mtime": st.st_mtime}


def rename_entry(root, rel, target_rel):
    rel = str(rel or "").replace("\\", "/").strip("/")
    target_rel = str(target_rel or "").replace("\\", "/").strip("/")
    if not rel or not target_rel:
        raise Fence(400, "path and target are required")
    root, src = inside(root, rel, must_exist=True)
    _, dst = inside(root, target_rel, must_exist=False)
    if src == root or dst == root:
        raise Fence(400, "cannot rename workspace root")
    _no_git(root, src)
    _no_git(root, dst)
    if not dst.parent.is_dir():
        raise Fence(404, "destination folder not found")
    if src.is_dir() and dst != src and dst.is_relative_to(src):
        raise Fence(400, "cannot move a folder into itself")
    if dst.exists() or dst.is_symlink():
        try:
            same = os.path.samefile(src, dst)
        except OSError:
            same = False
        if not same:
            raise Fence(409, "destination already exists")
    if str(src) != str(dst):
        os.rename(src, dst)
    return {"from": relpath(root, src), "to": relpath(root, dst)}


def delete_entry(root, rel):
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel:
        raise Fence(400, "path is required")
    root, target = inside(root, rel, must_exist=True)
    if target == root:
        raise Fence(400, "cannot delete workspace root")
    _no_git(root, target)
    deleted = relpath(root, target)
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"deleted": deleted}


def search(root, query):
    words = [w for w in query.lower().split() if w]
    entries, scanned, deadline = [], 0, time.monotonic() + SEARCH_SECONDS
    if not words:
        return entries, False
    root_path = Path(root)
    queue = deque([root_path])
    while queue:
        base = queue.popleft()
        try:
            with os.scandir(base) as it:
                children = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            continue
        prefix = relpath(root_path, base)
        for entry in children:
            name = entry.name
            is_dir = entry.is_dir(follow_symlinks=False)
            if is_dir and name in SKIP_DIRS:
                continue
            scanned += 1
            rel = f"{prefix}/{name}" if prefix else name
            low = rel.lower()
            if all(w in low for w in words):
                entries.append({"path": rel, "type": "dir" if is_dir else "file"})
            if is_dir:
                queue.append(Path(entry.path))
            if len(entries) >= SEARCH_LIMIT or scanned >= SEARCH_SCAN or time.monotonic() > deadline:
                return entries, True
    return entries, False


def diff(root, target, status):
    rel = relpath(root, target)
    code = status.get(rel, "") or under_untracked(status, rel)
    common = ("--no-color", "--no-ext-diff", "--no-textconv")
    if code == "?":
        out = git(root, "diff", *common, "--no-index", "--", os.devnull, str(target), ok=(0, 1))
    else:
        out = git(root, "diff", *common, "HEAD", "--", str(target))
        if out is None:  # no commit yet
            out = git(root, "diff", *common, "--cached", "--", str(target))
    if out is None:
        raise Fence(502, "git diff failed")
    return {"path": rel, "diff": out[:DIFF_LIMIT].decode("utf-8", "replace"), "truncated": len(out) > DIFF_LIMIT}


def apply(ctx, config):
    host = ctx.get("web.host")

    def workspace(req, source="query"):
        workspaces, sessions = ctx.get("workspaces"), ctx.get("sessions")
        if workspaces is None or sessions is None:
            raise Fence(503, "workspaces are not enabled")
        params = req.get(source) or {}
        sid = str(params.get("sid") or "")
        mode = params.get("root") or "auto"
        pid = str(params.get("project_id") or "")
        if mode not in ("auto", "workspace", "project") or (pid and mode != "project"):
            raise Fence(400, "invalid browsing root")
        try:
            context = workspaces.context(sid or sessions.current()["id"])
        except (ValueError, KeyError, TypeError) as e:
            raise Fence(404, f"session not found: {e}")
        project = context.get("project")
        if pid:
            project = next((p for p in workspaces.projects() if p["id"] == pid), None)
        if mode == "auto":
            # Keep an explicitly chosen chat workspace, even for a project with no default.
            use_project = (project and not project.get("workspace") and workspaces.projects_root is not None
                           and Path(context["workspace"]).resolve() == Path(workspaces.default_workspace).resolve())
            mode = "project" if use_project else "workspace"
        if mode == "project":
            if project is None:
                raise Fence(404, "project not found")
            if workspaces.projects_root is None:
                raise Fence(404, "project directory is not configured")
            root = (workspaces.projects_root / project["name"]).resolve()
            if not root.is_relative_to(workspaces.projects_root.resolve()):
                raise Fence(403, "project directory is outside the projects root")
        else:
            root = Path(context["workspace"]).resolve()
        if not root.is_dir():
            raise Fence(404, f"{mode} directory does not exist")
        return str(root)

    def guarded(fn):
        def run(req):
            try:
                return fn(req)
            except Fence as e:
                return e.code, {"error": str(e)}
            except OSError as e:
                return 500, {"error": e.strerror or str(e)}
        return run

    def tree(req):
        root, target = inside(workspace(req), req["query"].get("path"))
        if not target.is_dir():
            raise Fence(400, "not a directory")
        status = git_status(root)
        entries, truncated = list_dir(root, target, status)
        return {"root": str(root), "path": relpath(root, target), "git": status is not None,
                "entries": entries, "truncated": truncated}

    def file_get(req):
        root, target = inside(workspace(req), req["query"].get("path"))
        if not target.is_file():
            raise Fence(400, "not a file")
        return read_file(root, target)

    def file_post(req):
        body = req.get("body") or {}
        text = body.get("text")
        if not isinstance(text, str):
            raise Fence(400, "text is required")
        root, target = inside(workspace(req, "body"), body.get("path"))
        return write_file(root, target, text, body.get("mtime"),
                          "\r\n" if body.get("eol") == "\r\n" else "\n", bool(body.get("bom")))

    def find(req):
        root, _ = inside(workspace(req), "")
        entries, truncated = search(root, str(req["query"].get("q") or "")[:200])
        files = [e["path"] for e in entries if e["type"] == "file"]
        return {"files": files, "entries": entries, "truncated": truncated}

    def create(req):
        body = req.get("body") or {}
        return create_entry(workspace(req, "body"), body.get("path"), body.get("type") or "file", body.get("content", ""))

    def rename(req):
        body = req.get("body") or {}
        return rename_entry(workspace(req, "body"), body.get("path"), body.get("target"))

    def delete(req):
        body = req.get("body") or {}
        return delete_entry(workspace(req, "body"), body.get("path"))

    def changes(req):
        root, _ = inside(workspace(req), "")
        status = git_status(root)
        if status is None:
            return {"root": str(root), "git": False, "branch": "", "files": []}
        branch = git(root, "symbolic-ref", "--short", "HEAD") or git(root, "rev-parse", "--short", "HEAD") or b""
        files = [{"path": key, "status": code} for key, code in sorted(status.items())]
        return {"root": str(root), "git": True, "branch": branch.decode("utf-8", "replace").strip(), "files": files}

    def file_diff(req):
        root, target = inside(workspace(req), req["query"].get("path"), must_exist=False)
        status = git_status(root)
        if status is None:
            raise Fence(400, "not a git repository")
        return diff(root, target, status)

    def site_url(root, target):
        """Capability URL for ``target`` served from ``root`` so relative links inside it resolve."""
        if host is None or not hasattr(host, "site"):
            raise Fence(501, "this host cannot serve previews")
        return host.site(root) + quote(relpath(root, target))

    def site(req):
        root, target = inside(workspace(req), req["query"].get("path"))
        if not target.is_file():
            raise Fence(400, "not a file")
        return {"url": site_url(root, target)}

    def office_get(req):
        root, target = inside(workspace(req), req["query"].get("path"))
        if not target.is_file():
            raise Fence(400, "not a file")
        ext = target.suffix.lower()
        if ext not in office.OFFICE_EXT:
            raise Fence(415, "not an Office document")
        try:
            if ext in office.OOXML_EXT and req["query"].get("mode") != "pdf":
                return {"kind": "html", "html": office.render(target)}
            pdf = office.to_pdf(target)
            return {"kind": "pdf", "abs": str(pdf)}   # plain file URL: Chrome refuses PDFs in CSP-sandboxed frames
        except office.OfficeError as e:
            raise Fence(422, str(e))

    routes = {("GET", "tree"): tree, ("GET", "file"): file_get, ("POST", "file"): file_post,
              ("POST", "create"): create, ("POST", "rename"): rename, ("POST", "delete"): delete,
              ("GET", "search"): find, ("GET", "git"): changes, ("GET", "diff"): file_diff,
              ("GET", "site"): site, ("GET", "office"): office_get}
    ctx.scope.add(host.register("web-sidebar", script=HERE / "client.js", style=HERE / "client.css", order=60,
                                routes={key: guarded(fn) for key, fn in routes.items()}))
