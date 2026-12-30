"""web-ga-update: fast-forward only, local edits survive, and a blocked update changes nothing."""
import hashlib
import importlib.util
import io
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

MAIN = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "web-ga-update" / "main.py"
BODY = "".join(f"line{i} = {i}\n" for i in range(20))


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def commit(repo, files, msg="change"):
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode("utf-8"))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location("web_ga_update_main", MAIN)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def repos(tmp_path, mod, monkeypatch):
    up, ga = tmp_path / "up", tmp_path / "ga"
    up.mkdir()
    git(up, "init", "-q", "-b", "main")
    commit(up, {"agentmain.py": BODY, "memory/sop.md": BODY, "old.py": "x = 1\n", ".gitignore": "temp/\n"}, "base")
    git(tmp_path, "clone", "-q", str(up), str(ga))
    monkeypatch.setattr(mod, "URL", str(up))
    return up, ga


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAH_HOME", str(tmp_path / "home"))


def post(u, action, **body):
    return u.change({"body": {"action": action, **body}})


def read(path):
    return path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")


def test_git_check_then_update(mod, repos):
    up, ga = repos
    u = mod.Updater(ga)
    assert post(u, "check")["check"]["behind"] == 0
    head = commit(up, {"agentmain.py": BODY + "new = 1\n", "old.py": None, "pyproject.toml": "[project]\n"}, "feat: x")
    s = post(u, "check")
    assert s["check"]["behind"] == 1 and s["check"]["commits"][0]["title"] == "feat: x"
    assert not s["restart_required"]
    s = post(u, "update")
    assert s["current"] == head and s["restart_required"] and "blocked" not in s
    assert s["result"]["deps_changed"] == ["pyproject.toml"] and s["result"]["backup"] == ""
    assert "new = 1" in read(ga / "agentmain.py") and not (ga / "old.py").exists()
    assert git(ga, "status", "--porcelain") == ""


def test_git_update_merges_local_edits_and_backs_them_up(mod, repos):
    up, ga = repos
    local = BODY.replace("line0 = 0", "line0 = 'mine'")
    (ga / "memory/sop.md").write_bytes(local.encode())
    (ga / "old.py").write_bytes(b"x = 'untouched upstream'\n")
    (ga / "notes.txt").write_text("untracked")
    head = commit(up, {"memory/sop.md": BODY.replace("line19 = 19", "line19 = 'theirs'")})
    s = post(mod.Updater(ga), "update")
    assert s["current"] == head and s["result"]["kept"] == ["memory/sop.md"]
    merged = read(ga / "memory/sop.md")
    assert "line0 = 'mine'" in merged and "line19 = 'theirs'" in merged
    assert read(ga / "old.py") == "x = 'untouched upstream'\n" and (ga / "notes.txt").read_text() == "untracked"
    assert read(Path(s["result"]["backup"]) / "memory/sop.md") == local


@pytest.mark.parametrize("case", ["conflict", "untracked", "syntax", "diverged", "merging", "busy"])
def test_git_blocked_update_changes_nothing(mod, repos, case):
    up, ga = repos
    runs, code = SimpleNamespace(busy=case == "busy"), case
    change = {"agentmain.py": BODY.replace("line5 = 5", "line5 = 'theirs'")}
    if case == "conflict":
        (ga / "agentmain.py").write_bytes(BODY.replace("line5 = 5", "line5 = 'mine'").encode())
    elif case == "untracked":
        (ga / "added.txt").write_text("mine")
        change["added.txt"], code = "theirs", "conflict"
    elif case == "syntax":
        change["agentmain.py"] = "def broken(:\n"
    elif case == "diverged":
        commit(ga, {"local.py": "y = 1\n"}, "local")
    elif case == "merging":
        (ga / ".git/MERGE_HEAD").write_text(git(ga, "rev-parse", "HEAD") + "\n")
    commit(up, change)
    head, status, text = git(ga, "rev-parse", "HEAD"), git(ga, "status", "--porcelain"), read(ga / "agentmain.py")
    s = post(mod.Updater(ga, runs), "update")
    assert s["blocked"]["code"] == code and s["result"] is None
    assert (git(ga, "rev-parse", "HEAD"), git(ga, "status", "--porcelain"), read(ga / "agentmain.py")) == (head, status, text)


def test_update_while_a_task_runs_needs_force(mod, repos):
    up, ga = repos
    head = commit(up, {"agentmain.py": BODY + "new = 1\n"})
    u = mod.Updater(ga, SimpleNamespace(busy=True))
    assert post(u, "check")["check"]["behind"] == 1
    assert post(u, "update", force="yes")["blocked"]["code"] == "busy"
    s = post(u, "update", force=True)
    assert "blocked" not in s and s["current"] == head and s["restart_required"]


@pytest.mark.parametrize("kind", ["git", "bundle"])
def test_file_edited_during_update_is_not_overwritten(mod, repos, tmp_path, monkeypatch, kind):
    up, root = repos
    new = commit(up, {"agentmain.py": BODY + "new = 1\n", "old.py": "x = 2\n"})
    if kind == "bundle":
        old, root = "a" * 40, tmp_path / "bundle"
        root.mkdir()
        trees = {old: {"agentmain.py": BODY.encode(), "old.py": b"x = 1\n"},
                 new: {"agentmain.py": (BODY + "new = 1\n").encode(), "old.py": b"x = 2\n"}}
        for rel, data in trees[old].items():
            (root / rel).write_bytes(data)
        (root / ".gah-ga-ref").write_text(old + "\n")
        monkeypatch.setattr(mod.BundleCopy, "tree", lambda self, ref: trees[ref])
        monkeypatch.setattr(mod.BundleCopy, "check", lambda self: {"latest": new, "behind": 1, "ahead": 0, "commits": []})
    backup = mod._backup

    def task_writes(*args):
        (root / "agentmain.py").write_bytes(b"task = 1\n")
        return backup(*args)

    monkeypatch.setattr(mod, "_backup", task_writes)
    u = mod.Updater(root, SimpleNamespace(busy=True))
    before = u.status()["current"]
    s = post(u, "update", force=True)
    assert s["blocked"]["code"] == "changed" and s["blocked"]["files"] == ["agentmain.py"]
    assert s["current"] == before and s["result"] is None
    assert read(root / "agentmain.py") == "task = 1\n" and read(root / "old.py") == "x = 1\n"


def test_git_failed_merge_restores_local_edits(mod, repos, monkeypatch):
    up, ga = repos
    local = BODY.replace("line0 = 0", "line0 = 'mine'")
    (ga / "agentmain.py").write_bytes(local.encode())
    commit(up, {"agentmain.py": BODY.replace("line19 = 19", "line19 = 'theirs'")})
    u, real = mod.Updater(ga), mod.GitCopy.git

    def fail(self, *args, **kw):
        if args[0] == "merge":
            raise RuntimeError("git merge: locked")
        return real(self, *args, **kw)
    monkeypatch.setattr(mod.GitCopy, "git", fail)
    code, body = post(u, "update")
    assert code == 502 and "locked" in body["error"] and read(ga / "agentmain.py") == local


def test_fetch_retries_without_proxy(mod, repos, monkeypatch):
    up, ga = repos
    commit(up, {"old.py": "x = 2\n"})
    real, seen = mod.GitCopy.git, []

    def flaky(self, *args, **kw):
        if "fetch" in args:
            seen.append(args[0])
            if args[0] == "fetch":
                raise RuntimeError("Failed to connect to 127.0.0.1 port 7897")
        return real(self, *args, **kw)
    monkeypatch.setattr(mod.GitCopy, "git", flaky)
    assert post(mod.Updater(ga), "check")["check"]["behind"] == 1 and seen == ["fetch", "-c"]


def test_bundle_update_keeps_edits_and_user_files(mod, tmp_path, monkeypatch):
    old, new = "a" * 40, "b" * 40
    trees = {old: {"agentmain.py": b"a = 1\n", "gone.py": b"g = 1\n", "demo.txt": b"1", "memory/sop.md": BODY.encode()},
             new: {"agentmain.py": b"a = 2\n", "demo.txt": b"2", "memory/sop.md": BODY.replace("line19 = 19", "z").encode()}}
    for rel, data in trees[old].items():
        if rel != "demo.txt":  # not shipped in the bundle
            (tmp_path / rel).parent.mkdir(exist_ok=True)
            (tmp_path / rel).write_bytes(data)
    (tmp_path / "memory/sop.md").write_bytes(BODY.replace("line0 = 0", "mine").encode())
    (tmp_path / "mykey.py").write_text("secret")
    (tmp_path / ".gah-ga-ref").write_text(old + "\n")
    monkeypatch.setattr(mod.BundleCopy, "tree", lambda self, ref: trees[ref])
    monkeypatch.setattr(mod.BundleCopy, "check", lambda self: {"latest": new, "behind": 1, "ahead": 0, "commits": []})
    u = mod.Updater(tmp_path)
    s = post(u, "update")
    assert s["kind"] == "bundle" and s["current"] == new and s["restart_required"]
    assert (tmp_path / "agentmain.py").read_bytes() == b"a = 2\n"
    assert not (tmp_path / "gone.py").exists() and not (tmp_path / "demo.txt").exists()
    sop = read(tmp_path / "memory/sop.md")
    assert "mine" in sop and sop.endswith("z\n") and (tmp_path / "mykey.py").read_text() == "secret"


def test_bundle_update_without_git(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    test_bundle_update_keeps_edits_and_user_files(mod, tmp_path, monkeypatch)


def test_merge_without_git(mod, monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    base = BODY.encode()
    mine, theirs = base.replace(b"line0 = 0", b"mine"), base.replace(b"line19 = 19", b"theirs")
    both = mine.replace(b"line19 = 19", b"theirs")
    assert mod.merge3(mine, base, theirs) == both
    assert mod.merge3(mine.replace(b"\n", b"\r\n"), base, theirs) == both.replace(b"\n", b"\r\n")
    assert mod.merge3(mine, base, mine + b"end\n") == mine + b"end\n"
    assert mod.merge3(mine, base, base.replace(b"line0 = 0", b"other")) is None
    assert mod.merge3(mine, base, base.replace(b"line1 = 1", b"next")) is None  # touching edits
    assert mod.merge3(b"\0a", b"\0b", b"\0c") is None


def test_git_checkout_without_git_is_blocked(mod, repos, monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    assert post(mod.Updater(repos[1]), "update")["blocked"]["code"] == "no_git"


def test_bundle_check_uses_feed_when_rate_limited(mod, tmp_path, monkeypatch):
    new, old = "b" * 40, "a" * 40
    entry = "<entry><id>tag:github.com,2008:Grit::Commit/{0}</id><title>\n  t{0}\n</title><updated>2026-01-01T00:00:00Z</updated></entry>"
    feed = f'<feed xmlns="http://www.w3.org/2005/Atom">{entry.format(new)}{entry.format(old)}</feed>'

    def get(url, *args):
        if url.startswith("https://api.github.com/"):
            raise mod.urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        return feed.encode()

    monkeypatch.setattr(mod, "_get", get)
    ref = tmp_path / ".gah-ga-ref"
    ref.write_text(old)
    assert post(mod.Updater(tmp_path), "check")["check"] == {
        "latest": new, "behind": 1, "ahead": 0,
        "commits": [{"sha": new, "date": "2026-01-01T00:00:00Z", "title": "t" + new}]}
    ref.write_text(new)
    assert post(mod.Updater(tmp_path), "check")["check"]["behind"] == 0
    ref.write_text("c" * 40)  # older than the feed reaches
    status, body = post(mod.Updater(tmp_path), "check")
    assert status == 502 and "rate limit" in body["error"]


def test_bundle_without_base_commit_is_blocked(mod, tmp_path):
    (tmp_path / ".gah-ga-ref").write_text("unknown\n")
    assert post(mod.Updater(tmp_path), "check")["blocked"]["code"] == "no_base"


def test_install_git_verifies_then_joins_path(mod, tmp_path, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cmd/git.exe", "fake")
    data, tools = buf.getvalue(), tmp_path / "home" / "tools"
    monkeypatch.setenv("GAH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(mod.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_get", lambda *a: data)
    monkeypatch.setattr(mod, "_run", lambda *a, **k: SimpleNamespace(returncode=0, stderr=b""))
    monkeypatch.setattr(mod, "_mingit", lambda: ("x.zip", "0" * 64))
    u = mod.Updater(tmp_path)
    assert post(u, "install_git")[0] == 502 and not tools.exists()  # wrong checksum
    monkeypatch.setattr(mod, "_mingit", lambda: ("x.zip", hashlib.sha256(data).hexdigest()))
    assert "blocked" not in post(u, "install_git")
    assert [p.name for p in tools.iterdir()] == ["mingit"]
    mod.use_portable_git()  # adding it twice changes nothing
    assert os.environ["PATH"].split(os.pathsep).count(str(tools / "mingit" / "cmd")) == 1


def test_install_git_unsupported_system_is_blocked(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_mingit", lambda: None)
    assert post(mod.Updater(tmp_path), "install_git")["blocked"]["code"] == "no_git"


def test_git_download_falls_back_to_github(mod, monkeypatch):
    good, seen = b"zip", []
    sha = hashlib.sha256(good).hexdigest()

    def get(first):
        def fetch(url, *args):
            seen.append(url)
            if "npmmirror" not in url:
                return good
            if isinstance(first, Exception):
                raise first
            return first
        return fetch

    for first in (OSError("down"), mod.http.client.IncompleteRead(b""), b"tampered"):
        seen.clear()
        monkeypatch.setattr(mod, "_get", get(first))
        assert mod._download_git("64-bit.zip", sha) == good
        assert ["npmmirror" in u for u in seen] == [True, False]


def test_source_is_remembered_and_used(mod, tmp_path, monkeypatch):
    urls = []

    def get(url, *args):
        urls.append(url)
        raise OSError("offline")

    monkeypatch.setattr(mod, "_get", get)
    (tmp_path / ".gah-ga-ref").write_text("a" * 40)
    u = mod.Updater(tmp_path)
    assert u.status()["source"] == "github"
    post(u, "check")
    u.checked = {"latest": "b" * 40}
    s = post(u, "set_source", source="gh-proxy")
    assert s["source"] == "gh-proxy" and s["check"] is None
    post(mod.Updater(tmp_path), "check")  # a new process keeps the choice
    assert urls[0].startswith("https://api.github.com/")
    assert urls[1].startswith("https://gh-proxy.com/https://api.github.com/")
    assert post(u, "set_source", source="https://evil.example/")[0] == 502
    assert u.status()["source"] == "gh-proxy"


def test_custom_mirror(mod, tmp_path, monkeypatch):
    urls = []

    def get(url, *args):
        urls.append(url)
        raise OSError("offline")

    monkeypatch.setattr(mod, "_get", get)
    (tmp_path / ".gah-ga-ref").write_text("a" * 40)
    u = mod.Updater(tmp_path)
    for bad in (None, "", "http://m.example/", "https://", "https://u:p@m.example/", "https://m.example/a b",
                "https://{url}", "https://m.example:x/", "--upload-pack=x", ["https://m.example/"]):
        assert post(u, "set_source", source="custom", mirror=bad)[0] == 502, bad
    assert u.status()["source"] == "github"
    for mirror in ("https://m.example/gh", "https://m.example/get?u={url}"):
        s = post(u, "set_source", source="custom", mirror=f" {mirror} ")
        assert (s["source"], s["mirror"]) == ("custom", mirror)
        post(mod.Updater(tmp_path), "check")  # a new process keeps the address
    assert urls[0].startswith("https://m.example/gh/https://api.github.com/")
    assert urls[1].startswith("https://m.example/get?u=https://api.github.com/")
    s = post(u, "set_source", source="github")
    assert s["mirror"] == mirror and u.copy.mirror == ""  # remembered, not used
    assert mod.Updater(tmp_path).status()["mirror"] == mirror


def test_custom_mirror_is_used_by_git(mod, repos, monkeypatch):
    seen = []
    monkeypatch.setattr(mod.GitCopy, "git", lambda self, *a, **k: seen.append(a) or "0 0")
    copy = mod.GitCopy(Path("."))
    copy.mirror = "https://m.example/"
    copy.check()
    assert f"https://m.example/{mod.URL}" in seen[0]


def test_unknown_action(mod, tmp_path):
    assert post(mod.Updater(tmp_path), "nope")[0] == 400
