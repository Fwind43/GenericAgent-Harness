"""Where ga-harness keeps its own data.

``home()`` is ``$GAH_HOME`` when set, else ``~/.ga-harness``. The desktop app sets
``GAH_HOME`` to a ``data`` folder next to the program (see desktop-tauri/src/backend.rs), so an
installed or unpacked copy keeps its settings, plugins, uploads and chat history beside
itself; the CLI and the web launcher keep using ``~/.ga-harness``.

Chat history is per GenericAgent folder: ``session_db(ga_root)`` is
``<home>/sessions/<name>-<hash>/sessions.sqlite3``. The databases that hang off the
session store (channels, run queue, worldline) are siblings of that file, so they follow
the same split. The single pre-split ``<home>/sessions.sqlite3`` is claimed once by the
first GenericAgent folder that starts afterwards: it is copied (with its sibling
databases) and left in place, and later folders start empty.

A Tauri install that imported an Electron install keeps the import receipt next to its
data (``<home>/../.electron-handoff``). When that import copied the GenericAgent folder
(or recorded it under another spelling), the new folder's empty store inherits a copy of
the original folder's history once; the original stays untouched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import sqlite3
from pathlib import Path

SESSION_FILE = "sessions.sqlite3"
SESSION_SIBLINGS = ("channels.db", "run-queue.db", "worldline.db")
CLAIM_MARK = ".legacy-claimed"
HANDOFF_RECEIPT = ".electron-handoff"
# Written by the desktop shell when it moved the bundled GenericAgent folder.
RELOCATED_FROM = ".relocated-from"


def home() -> Path:
    return Path(os.environ.get("GAH_HOME") or Path.home() / ".ga-harness").expanduser()


def _plain(path: str) -> str:
    """Drop a Windows verbatim prefix (``\\\\?\\``), as produced by Rust's canonicalize."""
    path = os.fspath(path)
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _full(ga_root: str) -> str:
    return os.path.normcase(os.path.abspath(_plain(ga_root)))


def ga_key(ga_root: str) -> str:
    """Stable, readable folder name for a GenericAgent folder."""
    full = _full(ga_root)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(full.rstrip("\\/")) or "ga")[:40]
    return f"{name}-{hashlib.sha1(full.encode('utf-8')).hexdigest()[:10]}"


def _copy_db(src: Path, dst: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        s = src.with_name(src.name + suffix)
        if s.is_file():
            shutil.copy2(s, dst.with_name(dst.name + suffix))


def _claim_legacy(base: Path, target: Path) -> None:
    legacy = base / SESSION_FILE
    root = base / "sessions"
    mark = root / CLAIM_MARK
    if not legacy.is_file() or mark.exists() or target.exists():
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".claiming")
        _copy_db(legacy, tmp)
        for name in SESSION_SIBLINGS:
            if (base / name).is_file():
                _copy_db(base / name, target.with_name(name))
        for suffix in ("-wal", "-shm"):
            t = tmp.with_name(tmp.name + suffix)
            if t.is_file():
                os.replace(t, target.with_name(target.name + suffix))
        os.replace(tmp, target)
        mark.write_text(str(target.parent.name), encoding="utf-8")
    except OSError:
        pass  # fall back to an empty per-folder store; the legacy file is untouched


def _raw_key(ga_root: str) -> str:
    """Key as computed before verbatim prefixes were stripped."""
    full = os.path.normcase(os.path.abspath(ga_root))
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(full.rstrip("\\/")) or "ga")[:40]
    return f"{name}-{hashlib.sha1(full.encode('utf-8')).hexdigest()[:10]}"


def _imported_from(base: Path, ga_root: str) -> str | None:
    """Original Electron GenericAgent folder when ``ga_root`` is the one it was imported as."""
    receipt_file = Path(os.environ.get("GAH_IMPORT_RECEIPT") or base.parent / HANDOFF_RECEIPT)
    try:
        receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
        old = receipt["gaRoot"]
        mode = receipt.get("gaRootMode")
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(old, str) or not old:
        return None
    if mode == "copy":
        # The copy may have moved next to the home (install folder) or stayed by the receipt.
        expected = {_full(str(base.parent / "GenericAgent")), _full(str(receipt_file.parent / "GenericAgent"))}
    else:
        expected = {_full(old)}
    return old if _full(ga_root) in expected else None


def _relocated_from(base: Path, ga_root: str) -> str | None:
    """Where the desktop shell moved the bundled GenericAgent copy from, if it now is ``ga_root``."""
    try:
        marker = json.loads((base / RELOCATED_FROM).read_text(encoding="utf-8"))
        old, new = marker["gaRoot"], marker["to"]
        if not (isinstance(old, str) and old and isinstance(new, str)):
            return None
        return old if _full(new) == _full(ga_root) else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _has_sessions(db: Path) -> bool:
    """True unless ``db`` is missing or provably holds no chat at all (unknown => True)."""
    if not db.is_file():
        return False
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=1)
        try:
            names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("sessions", "session_messages"):
                if table in names and con.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return True
            return False
        finally:
            con.close()
    except sqlite3.Error:
        return True  # unreadable: never treat as empty


def _inherit(base: Path, ga_root: str, target: Path) -> None:
    folder = target.parent
    if folder.exists() and _has_sessions(target):
        return
    sources = []
    moved = _relocated_from(base, ga_root)
    if moved:
        sources.append(ga_key(moved))
    if _raw_key(ga_root) != folder.name:
        sources.append(_raw_key(ga_root))
    old = _imported_from(base, ga_root)
    if old:
        sources.append(ga_key(old))
    for key in sources:
        src = base / "sessions" / key
        if key == folder.name or not (src / SESSION_FILE).is_file():
            continue
        tmp = folder.with_name(folder.name + ".inheriting")
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(src, tmp)
            if folder.exists():
                # An empty store made before the fix: keep it aside instead of deleting it.
                os.replace(folder, folder.with_name(f"{folder.name}.empty-{int(time.time())}"))
            os.replace(tmp, folder)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
            continue  # the source is untouched; fall through to an empty store
        return


def session_db(ga_root: str | None) -> Path:
    base = home()
    if not ga_root:
        return base / SESSION_FILE
    target = base / "sessions" / ga_key(ga_root) / SESSION_FILE
    _inherit(base, ga_root, target)
    _claim_legacy(base, target)
    return target
