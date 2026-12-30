"""web-ga-update: check for and install upstream GenericAgent updates from the web UI.

Works on a git checkout (fast-forward only) and on a bundled copy without ``.git`` (compared
against the commit in ``.gah-ga-ref``). Uncommitted local edits are kept: files changed on both
sides are three-way merged, and any conflict aborts before a single file is touched. Everything
that can fail (merge, syntax check) runs first; edited files are backed up under GA's ``temp/``.
The running process keeps the old code, so a finished update asks for a restart.

On Windows without git the panel can also install a pinned portable git (MinGit) into
``<home>/tools``. It is only added to this process's PATH; the system is not changed.

Downloads for mainland China: MinGit comes from npmmirror first (its checksum is pinned here).
GenericAgent itself has no pinned checksum, so its third-party proxy is only used when chosen.
"""
import difflib
import hashlib
import http.client
import io
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

NAME = "web-ga-update"
HERE = Path(__file__).resolve().parent
SLUG = "lsdefine/GenericAgent"
URL = f"https://github.com/{SLUG}.git"
BRANCH = "main"
UPSTREAM = "refs/gah/upstream"
REF_FILE = ".gah-ga-ref"
DEPS = {"pyproject.toml", "requirements.txt"}
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")

# Where GenericAgent is fetched from: a prefix put before the github.com URL. The user can also
# save a "custom" one, which may contain {url} to place the original URL instead.
SOURCES = {"github": "", "gh-proxy": "https://gh-proxy.com/"}

MINGIT = (  # tried in order
    "https://registry.npmmirror.com/-/binary/git-for-windows/v2.56.1.windows.2/MinGit-2.56.1.2-",
    "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-2.56.1.2-",
)
MINGIT_BUILDS = {  # platform.machine(): (file suffix, sha256)
    "AMD64": ("64-bit.zip", "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28"),
    "ARM64": ("arm64.zip", "84ae1d8b39131a6ad363004a3681cc9fa7490ce8eb82bc4f956fa047a2701caf"),
}


class Blocked(Exception):
    """The update cannot run safely; ``code`` is localized by the client."""

    def __init__(self, code, files=(), detail=""):
        super().__init__(detail or code)
        self.code, self.files, self.detail = code, list(files), detail


def _lf(data):
    return data if data is None or b"\0" in data else data.replace(b"\r\n", b"\n")


def _run(args, cwd=None, data=None, timeout=120):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    return subprocess.run(args, cwd=cwd, input=data, capture_output=True, timeout=timeout, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _tools():
    from ga_harness.paths import home
    return home() / "tools"


def _mingit():
    """(file suffix, sha256) of the portable git for this machine, or None."""
    return MINGIT_BUILDS.get(platform.machine().upper()) if os.name == "nt" else None


def use_portable_git():
    """Put an installed portable git last on this process's PATH, so a system git still wins."""
    folder = _tools() / "mingit" / "cmd"
    paths = os.environ.get("PATH", "").split(os.pathsep)
    if (folder / "git.exe").is_file() and str(folder) not in paths:
        os.environ["PATH"] = os.pathsep.join([*paths, str(folder)])


def _download_git(suffix, sha256):
    error = None
    for base in MINGIT:
        try:
            data = _get(base + suffix, "*/*", 30)
        except (OSError, http.client.HTTPException) as e:
            error = e
            continue
        if hashlib.sha256(data).hexdigest() == sha256:
            return data
        error = RuntimeError("Git 安装包校验失败，未安装 / The Git download failed its checksum; nothing was installed")
    raise RuntimeError(str(error) or type(error).__name__)


def _settings_file():
    return _tools().parent / "web-ga-update.json"


def _mirrored(mirror, url):
    if "{url}" in mirror:
        return mirror.replace("{url}", url)
    return f"{mirror.rstrip('/')}/{url}" if mirror else url


def _clean_mirror(value):
    """The custom mirror address, or ValueError unless it is plain HTTPS without credentials."""
    value = value.strip() if isinstance(value, str) else ""
    try:
        p = urllib.parse.urlsplit(value)
        ok = (p.scheme == "https" and p.hostname and "@" not in p.netloc and "{" not in p.netloc and p.port != 0
              and not p.fragment and value.isascii() and value.isprintable() and not set(value) & set(' "\\<>'))
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("镜像地址必须以 https:// 开头，且不能包含账号密码或空格 / "
                         "The mirror must be an https:// address without credentials or spaces")
    return value


def _load_source():
    """(source, custom mirror address) as saved; GitHub if nothing usable is."""
    try:
        saved = json.loads(_settings_file().read_text(encoding="utf-8"))
        source, address = saved["source"], saved.get("mirror") or ""
        address = _clean_mirror(address) if address else ""
        return (source, address) if source in SOURCES or (source == "custom" and address) else ("github", address)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "github", ""


def install_git():
    if shutil.which("git"):
        return
    build = _mingit()
    if not build:
        raise Blocked("no_git")
    data = _download_git(*build)
    tools = _tools()
    tools.mkdir(parents=True, exist_ok=True)
    tmp, target = Path(tempfile.mkdtemp(prefix="mingit-", dir=tools)), tools / "mingit"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.extractall(tmp)
        r = _run([str(tmp / "cmd" / "git.exe"), "--version"])
        if r.returncode:
            raise RuntimeError("git --version: " + r.stderr.decode("utf-8", "replace").strip()[-500:])
        if target.exists():  # an incomplete copy, or which() would have found it
            shutil.rmtree(target)
        for attempt in range(5):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:  # antivirus may still be scanning the new files
                if attempt == 4:
                    raise
                time.sleep(1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    use_portable_git()


def _merge_lines(local, base, new):
    """Three-way merge without git; edits that overlap or touch are conflicts unless identical."""
    if any(b"\0" in data for data in (local, base, new)):
        return None
    old, sides = base.split(b"\n"), (local.split(b"\n"), new.split(b"\n"))
    hunks = sorted((i1, i2, side, lines[j1:j2]) for side, lines in enumerate(sides)
                   for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, lines, False).get_opcodes()
                   if tag != "equal")
    out, pos, i = [], 0, 0
    while i < len(hunks):
        start, end = hunks[i][:2]
        group = []
        while i < len(hunks) and (not group or hunks[i][0] <= end):
            group.append(hunks[i])
            end = max(end, hunks[i][1])
            i += 1
        results = []
        for side in sorted({h[2] for h in group}):
            text, at = [], start
            for i1, i2, owner, lines in group:
                if owner == side:
                    text += old[at:i1] + lines
                    at = i2
            results.append(text + old[at:end])
        if any(r != results[0] for r in results):
            return None
        out += old[pos:start] + results[0]
        pos = end
    return b"\n".join(out + old[pos:])


def merge3(local, base, new):
    """Merged bytes keeping local line endings, or None on conflict."""
    if base is None or new is None:
        return None
    if not shutil.which("git"):
        merged = _merge_lines(_lf(local), _lf(base), _lf(new))
        return merged.replace(b"\n", b"\r\n") if merged is not None and b"\r\n" in local else merged
    with tempfile.TemporaryDirectory(prefix="gah-merge-") as d:
        paths = []
        for name, data in (("local", local), ("base", base), ("new", new)):
            p = Path(d, name)
            p.write_bytes(_lf(data))
            paths.append(str(p))
        r = _run(["git", "merge-file", "-p", *paths], cwd=d)
    if r.returncode:
        return None
    return r.stdout.replace(b"\n", b"\r\n") if b"\r\n" in local else r.stdout


def plan(before, changes):
    """Split {path: (base, new)} into (take, keep): upstream content vs. locally edited results.

    ``before`` is the local content from ``_snapshot``.
    """
    take, keep, conflicts = {}, {}, []
    for rel, (base, new) in changes.items():
        local = before[rel]
        if _lf(local) == _lf(base):
            take[rel] = new
        elif _lf(local) == _lf(new):
            keep[rel] = local
        elif local is None:
            keep[rel] = None  # deleted locally (or never bundled): stays deleted
        else:
            merged = merge3(local, base, new)
            if merged is None:
                conflicts.append(rel)
            else:
                keep[rel] = merged
    if conflicts:
        raise Blocked("conflict", sorted(conflicts))
    bad = []
    for rel, data in {**take, **keep}.items():
        if rel.endswith(".py") and data is not None:
            try:
                compile(data, rel, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as e:
                bad.append(f"{rel}: {e}")
    if bad:
        raise Blocked("syntax", bad)
    return take, keep


def _write(root, rel, data):
    path = root / rel
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _snapshot(root, rels):
    return {rel: (root / rel).read_bytes() if (root / rel).is_file() else None for rel in rels}


def _unchanged(root, before):
    """Last check before writing: a running task may have edited these files since the snapshot."""
    now = _snapshot(root, before)
    if now != before:
        raise Blocked("changed", sorted(rel for rel in before if now[rel] != before[rel]))


def _backup(root, files):
    files = {rel: data for rel, data in files.items() if data is not None}
    if not files:
        return ""
    dest = root / "temp" / "ga_update_backup" / time.strftime("%Y%m%d-%H%M%S")
    for rel, data in files.items():
        _write(dest, rel, data)
    return str(dest)


def _changed(base, new):
    return {rel: (base.get(rel), new.get(rel)) for rel in {**base, **new} if base.get(rel) != new.get(rel)}


def _result(changes, keep, backup):
    kept = [rel for rel, data in keep.items() if data is not None and _lf(data) != _lf(changes[rel][1])]
    return {"files": len(changes), "kept": sorted(kept), "backup": backup,
            "deps_changed": sorted(DEPS & set(changes))}


def _edited(changes, keep, before):
    """Local versions worth backing up: files whose content differs from the new upstream one."""
    return {rel: before[rel] for rel in keep if _lf(before[rel]) != _lf(changes[rel][1])}


class GitCopy:
    kind = "git"
    mirror = ""

    def __init__(self, root):
        self.root = root

    def git(self, *args, data=None, raw=False):
        if not shutil.which("git"):
            raise Blocked("no_git")
        r = _run(["git", *args], cwd=self.root, data=data)
        if r.returncode:
            err = (r.stderr or r.stdout).decode("utf-8", "replace").strip()
            raise RuntimeError(f"git {args[0]}: {err[-500:]}")
        return r.stdout if raw else r.stdout.decode("utf-8", "replace").strip()

    def current(self):
        return self.git("rev-parse", "HEAD")

    def guard(self):
        for name in IN_PROGRESS:
            if (self.root / self.git("rev-parse", "--git-path", name)).exists():
                raise Blocked("merging")

    def check(self):
        fetch = ("fetch", "-q", "--no-tags", _mirrored(self.mirror, URL), f"+refs/heads/{BRANCH}:{UPSTREAM}")
        try:
            self.git(*fetch)
        except RuntimeError as first:  # often a configured proxy that is not running
            try:
                self.git("-c", "http.proxy=", *fetch)
            except RuntimeError:
                raise first from None
        latest = self.git("rev-parse", UPSTREAM)
        ahead, behind = map(int, self.git("rev-list", "--left-right", "--count", f"HEAD...{latest}").split())
        log = self.git("log", "-n30", "--format=%H%x1f%cI%x1f%s", f"HEAD..{latest}")
        commits = [dict(zip(("sha", "date", "title"), line.split("\x1f", 2))) for line in log.splitlines()]
        return {"latest": latest, "behind": behind, "ahead": ahead, "commits": commits}

    def names(self, *args):
        out = self.git("diff", "--name-only", "-z", "--no-renames", *args, raw=True)
        return [n.decode("utf-8", "surrogateescape") for n in out.split(b"\0") if n]

    def blobs(self, ref, names):
        """{path: bytes} for the paths that exist in ``ref``."""
        feed = b"".join(f"{ref}:{n}\n".encode("utf-8", "surrogateescape") for n in names)
        out, found = io.BytesIO(self.git("cat-file", "--batch", data=feed, raw=True)), {}
        for name in names:
            head = out.readline().rstrip(b"\n")
            if head.endswith(b" missing"):
                continue
            _, kind, size = head.rsplit(b" ", 2)
            data = out.read(int(size))
            out.read(1)
            if kind != b"blob":
                raise RuntimeError(f"unsupported entry: {name}")
            found[name] = data
        return found

    def _paths(self, args, names):
        for i in range(0, len(names), 100):  # stay below the Windows command line limit
            self.git("--literal-pathspecs", *args, "--", *names[i:i + 100])

    def update(self, latest):
        head = self.current()
        names = self.names(head, latest)
        base, new = self.blobs(head, names), self.blobs(latest, names)
        changes = {n: (base.get(n), new.get(n)) for n in names}
        before = _snapshot(self.root, names)
        take, keep = plan(before, changes)
        backup = _backup(self.root, _edited(changes, keep, before))
        dirty = sorted((set(self.names(head)) & set(names)) | set(keep))
        _unchanged(self.root, before)
        try:
            # Make the touched paths clean so git can fast-forward, then put the merged edits back.
            self._paths(("reset", "-q", head), dirty)
            self._paths(("checkout", "-q", head), [n for n in dirty if n in base])
            for n in dirty:
                if n not in base:
                    (self.root / n).unlink(missing_ok=True)
            self.git("merge", "-q", "--ff-only", latest)
            for n, data in keep.items():
                _write(self.root, n, data)
        except BaseException:
            try:
                self.git("reset", "-q", "--soft", head)
                self._paths(("reset", "-q", head), names)
            finally:
                for n, data in before.items():
                    _write(self.root, n, data)
            raise
        return _result(changes, keep, backup)


def _get(url, accept="application/vnd.github+json", timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "ga-harness", "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError:
        raise
    except OSError as first:  # often a configured proxy that is not running
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout) as r:
                return r.read()
        except OSError:
            raise first from None


class BundleCopy:
    kind = "bundle"
    mirror = ""

    def __init__(self, root):
        self.root = root

    def current(self):
        try:
            return (self.root / REF_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def guard(self):
        ref = self.current()
        if len(ref) != 40 or set(ref) - set("0123456789abcdef"):
            raise Blocked("no_base")

    def feed(self, base):
        """check() from the commit feed, which has no hourly API quota; None if ``base`` is too old for it."""
        ns, commits = "{http://www.w3.org/2005/Atom}", []
        for e in ElementTree.fromstring(_get(_mirrored(self.mirror, f"https://github.com/{SLUG}/commits/{BRANCH}.atom"), "*/*")).iter(ns + "entry"):
            commits.append({"sha": e.findtext(ns + "id").rsplit("/", 1)[-1], "date": e.findtext(ns + "updated"),
                            "title": " ".join(e.findtext(ns + "title").split())})
        shas = [c["sha"] for c in commits]
        if base not in shas:
            return None
        behind = shas.index(base)
        return {"latest": shas[0], "behind": behind, "ahead": 0, "commits": commits[:behind]}

    def check(self):
        self.guard()
        api, base = f"https://api.github.com/repos/{SLUG}", self.current()
        try:
            latest = _get(_mirrored(self.mirror, f"{api}/commits/{BRANCH}"), "application/vnd.github.sha").decode("ascii").strip()
            data = json.loads(_get(_mirrored(self.mirror, f"{api}/compare/{base}...{latest}")))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise Blocked("no_base") from None
            if e.code not in (403, 429):
                raise
            found = self.feed(base)
            if found is None:
                raise RuntimeError("GitHub API 请求次数已达上限，请一小时后再试 / GitHub API rate limit reached, try again in an hour") from None
            return found
        commits = [{"sha": c["sha"], "date": c["commit"]["committer"]["date"],
                    "title": c["commit"]["message"].split("\n", 1)[0]} for c in data["commits"][-30:]]
        return {"latest": latest, "behind": data["ahead_by"], "ahead": data["behind_by"], "commits": commits[::-1]}

    def tree(self, ref):
        """{path: bytes} of every regular file in the upstream commit."""
        data, files = _get(_mirrored(self.mirror, f"https://codeload.github.com/{SLUG}/tar.gz/{ref}"), "*/*", 180), {}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for m in tar:
                parts = PurePosixPath(m.name).parts[1:]
                if not m.isfile() or not parts:
                    continue
                if ".." in parts or any("\\" in p or ":" in p for p in parts):
                    raise RuntimeError(f"unsafe path in archive: {m.name}")
                files["/".join(parts)] = tar.extractfile(m).read()
        if not files:
            raise RuntimeError("empty archive")
        return files

    def update(self, latest):
        changes = _changed(self.tree(self.current()), self.tree(latest))
        before = _snapshot(self.root, [*changes, REF_FILE])
        take, keep = plan(before, changes)
        backup = _backup(self.root, _edited(changes, keep, before))
        _unchanged(self.root, before)
        try:
            for rel, data in {**take, **keep}.items():
                _write(self.root, rel, data)
            _write(self.root, REF_FILE, f"{latest}\n".encode())
        except BaseException:
            for rel, data in before.items():
                _write(self.root, rel, data)
            raise
        return _result(changes, keep, backup)


class Updater:
    def __init__(self, root, runs=None):
        self.root = Path(root)
        self.runs = runs  # the run manager, or a callable returning it
        self.copy = (GitCopy if (self.root / ".git").exists() else BundleCopy)(self.root)
        self.lock = threading.Lock()
        self.checked = self.result = None
        self._use(*_load_source())
        self.started = self._current()

    def _use(self, source, address):
        self.source, self.address = source, address  # the address is kept while a built-in source is used
        self.copy.mirror = address if source == "custom" else SOURCES[source]

    def _set_source(self, source, mirror=None):
        address = self.address
        if source == "custom":
            address = _clean_mirror(mirror)
        elif source not in SOURCES:
            raise ValueError("unknown source")
        path = _settings_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"source": source, "mirror": address}), encoding="utf-8")
        self._use(source, address)
        self.checked = None  # what was listed came from the other source

    def _current(self):
        try:
            return self.copy.current()
        except (Blocked, RuntimeError, OSError, subprocess.SubprocessError):
            return ""

    def busy(self):
        runs = self.runs() if callable(self.runs) else self.runs
        return bool(getattr(runs, "busy", False))

    def status(self, _req=None):
        current = self._current()
        return {"root": str(self.root), "kind": self.copy.kind, "current": current, "source": self.source,
                "mirror": self.address, "check": self.checked,
                "result": self.result, "restart_required": bool(self.started) and current != self.started,
                "git": bool(shutil.which("git")), "git_installable": bool(_mingit())}

    def _update(self, force=False):
        """``force``: the user chose to update although tasks are running. They are not stopped."""
        if not force and self.busy():
            raise Blocked("busy")
        self.copy.guard()
        self.checked = self.copy.check()
        if not self.checked["behind"]:
            return
        if self.checked["ahead"]:
            raise Blocked("diverged")
        if not force and self.busy():  # a run may have started during the download
            raise Blocked("busy")
        latest = self.checked["latest"]
        self.result = self.copy.update(latest)
        self.checked = {"latest": latest, "behind": 0, "ahead": 0, "commits": []}

    def change(self, req):
        action = (req.get("body") or {}).get("action")
        if action not in ("check", "update", "install_git", "set_source"):
            return 400, {"error": "unknown action"}
        if not self.lock.acquire(blocking=False):
            return 409, {"error": "another check or update is in progress"}
        try:
            if action == "check":
                self.checked = self.copy.check()
            elif action == "set_source":
                self._set_source(req["body"].get("source"), req["body"].get("mirror"))
            elif action == "install_git":
                install_git()
                self.started = self.started or self._current()  # unreadable until git was there
            else:
                self._update(force=req["body"].get("force") is True)
        except Blocked as e:
            return {**self.status(), "blocked": {"code": e.code, "files": e.files, "detail": e.detail}}
        except (RuntimeError, OSError, ValueError, KeyError, tarfile.TarError, subprocess.SubprocessError) as e:
            return 502, {"error": str(e) or type(e).__name__}
        finally:
            self.lock.release()
        return self.status()


def apply(ctx, config):
    use_portable_git()
    root = (config or {}).get("ga_root") or os.environ.get("GA_ROOT")
    if not root:
        raise RuntimeError("web-ga-update needs a GenericAgent folder (ga_root)")
    updater = Updater(root, lambda: ctx.get("runs"))
    ctx.scope.add(ctx.get("web.host").register(
        NAME, script=HERE / "client.js", style=HERE / "client.css", order=61,
        routes={("GET", ""): updater.status, ("POST", ""): updater.change}))
