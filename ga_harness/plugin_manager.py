"""Local plugin preferences, independent of any frontend.

Only manifest-declared public fields are exposed. "Hot" plugins (built-in or
user, see ``hot_capable``) are unmounted/remounted in place after a successful
save; changes to host-bound plugins are staged for the next launch. Inspection never imports or unloads a plugin.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from . import paths

from .packages import index_url as package_index, install_for as install_packages, missing_for as missing_packages, set_index_url

HOST_CAPABILITIES = {"plugin.catalog"}
PROTECTED = {"plugin-manager", "ga-core"}
SENSITIVE = re.compile(r"key|secret|password|token|credential|authorization", re.I)
MAX_FILE = 1 << 20
# Former plugin names -> current ones; saved preferences follow the rename on read.
RENAMED = {"web-island": "desktop-island"}


def settings_path():
    return Path(os.environ.get("GAH_PLUGIN_CONFIG") or paths.home() / "plugins.json").expanduser()


def frontend_capabilities(manifests):
    """Capabilities only a frontend provides (e.g. ``web.host``). Plugins that need one of these
    are add-ons for that frontend: when another frontend is selected they stay dormant."""
    return {cap for m in manifests.values() if "frontend" in m.provides
            for cap in m.provides if cap != "frontend"}


# Capabilities whose owners cannot be swapped while the host is running.
HOST_ONLY = {"agent", "frontend", "web.host", "sessions", "runs", "workspaces", "models",
             "plugin.manager", "plugin.catalog"}


def user_plugin_dir():
    return (paths.home() / "plugins").resolve()


def user_plugin(manifest):
    """True if the plugin lives in the user plugin directory (agent-managed)."""
    try:
        return Path(manifest.path).resolve().is_relative_to(user_plugin_dir())
    except (OSError, TypeError, ValueError):
        return False


def _host_bound(manifest):
    return protected(manifest) or bool(set(manifest.provides) & HOST_ONLY)


def hot_capable(manifest, manifests=None):
    """True if the plugin can be (un)mounted at runtime without a restart.

    Built-in and user plugins alike, unless the plugin hosts a core capability or
    remounting it would suspend one that does: withdrawing a capability suspends
    every plugin that requires it (transitively), so a capability required by a
    host-bound plugin (e.g. ``ga.hooks`` for ``workspace-store``) is not hot.
    """
    if _host_bound(manifest):
        return False
    if not manifests:
        return True
    seen, caps = {manifest.name}, set(manifest.provides)
    while caps:
        nxt = set()
        for other in manifests.values():
            if other.name in seen:
                continue
            if {c for c in other.inject if not c.endswith("?")} & caps:
                if _host_bound(other):
                    return False
                seen.add(other.name)
                nxt |= set(other.provides)
        caps = nxt
    return True


# Capabilities a plugin may require and still be (un)mounted while a task runs.
RUN_SAFE_REQUIRES = {"web.host"}


def run_safe(manifest, manifests=None):
    """True if hot-applying the plugin cannot disturb a running task.

    Only hot plugins that provide nothing and require nothing beyond the web
    host qualify (web UI panels, LAN/tailnet forwarders, themes): they never
    hook into the agent, tools, runs or sessions that a task is using.
    """
    if not hot_capable(manifest, manifests) or getattr(manifest, "worker_only", False):
        return False
    if manifest.provides:
        return False
    return {c.rstrip("?") for c in manifest.inject} <= RUN_SAFE_REQUIRES


def purge_modules(name):
    pkg = "ga_harness_ext_" + name.replace("-", "_")
    for key in [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]:
        del sys.modules[key]


CHOICE_ALIASES = {"select", "enum"}


def protected(manifest):
    return manifest.name in PROTECTED or bool(set(manifest.provides) & {"agent", "frontend", "plugin.manager", "plugin.catalog"})


def _dynamic_options(source):
    """Extra choice options computed at read time (``options_from`` in a manifest)."""
    if source == "mykey-models":
        try:
            from .llmconfig import model_choices
            return [{"value": k, "label": label} for k, label in model_choices()]
        except Exception:
            return []
    return []


def choice_options(spec):
    """Normalise ``options`` of a choice field to ``[{value, label, label_zh}]``; None if malformed.

    ``options_from`` appends options computed on every read (e.g. ``"mykey-models"``:
    the models currently configured in mykey.py), after the static ``options``.
    """
    raw = spec.get("options")
    if not isinstance(raw, list) or not raw:
        return None
    if spec.get("options_from"):
        seen = {o if isinstance(o, str) else (o or {}).get("value") for o in raw}
        raw = raw + [o for o in _dynamic_options(spec["options_from"]) if o["value"] not in seen]
    out = []
    for o in raw:
        o = {"value": o} if isinstance(o, str) else o
        if not isinstance(o, dict) or not isinstance(o.get("value"), str):
            return None
        out.append({"value": o["value"], "label": str(o.get("label") or o["value"]),
                    "label_zh": str(o.get("label_zh") or "")})
    return out if len({o["value"] for o in out}) == len(out) else None


SECRET_REF_SUFFIXES = ("_name", "_env", "_var", "_id", "_path", "_file", "_url", "_header")


def is_secret(key, spec):
    """Write-only string setting: ``secret = true``, or a credential-like key name.

    ``secret = false`` opts a credential-looking string out (e.g. a key *name*).
    """
    if spec.get("type") != "string":
        return False
    if "secret" in spec:
        return spec["secret"] is True
    if key.lower().endswith(SECRET_REF_SUFFIXES):
        return False  # names/locations of a secret, not the secret itself
    return bool(SENSITIVE.search(key))


def public_fields(manifest):
    """Editable settings. Secret fields are included and marked ``secret``; their
    values never leave the server (see ``PluginManager.catalog``)."""
    fields = {}
    for k, v in manifest.settings.items():
        if not isinstance(v, dict):
            continue
        if v.get("type") in CHOICE_ALIASES:  # common third-party spelling of ``choice``
            v = {**v, "type": "choice"}
        if v.get("type") in {"string", "integer", "boolean"}:
            fields[k] = {**v, "secret": True} if is_secret(k, v) else v
        elif v.get("type") == "choice" and (options := choice_options(v)):
            fields[k] = {**v, "options": options}
    return fields


def validate_values(manifest, values):
    if not isinstance(values, dict):
        raise ValueError("config must be an object")
    fields = public_fields(manifest)
    for key, value in values.items():
        spec = fields.get(key)
        if spec is None:
            raise ValueError("configuration field is not publicly editable")
        kind = spec["type"]
        valid = ((kind == "string" and isinstance(value, str) and len(value) <= min(spec.get("max_length", 8000), 8000))
                 or (kind == "integer" and type(value) is int and spec.get("min", -1000000) <= value <= spec.get("max", 1000000))
                 or (kind == "boolean" and type(value) is bool)
                 or (kind == "choice" and isinstance(value, str)
                     and (value in {o["value"] for o in spec["options"]}
                          # options_from (e.g. mykey models) is empty before GA loads mykey.py at
                          # launch; a saved dynamic choice must not block startup.
                          or (spec.get("options_from") and len(value) <= 256))))
        if not valid:
            raise ValueError(f"invalid value for {key}")
    return copy.deepcopy(values)


class PluginPreferences:
    def __init__(self, path, profile, manifests, baseline):
        self.path = Path(path)
        self.profile = profile
        self.manifests = manifests
        self.baseline = copy.deepcopy(baseline)
        self.lock = threading.RLock()

    def read(self):
        try:
            with self.path.open("rb") as f:
                raw = f.read(MAX_FILE + 1)
        except FileNotFoundError:
            raw = b""
        if len(raw) > MAX_FILE:
            raise ValueError("plugin settings file is too large")
        try:
            data = json.loads(raw) if raw else {"version": 1, "profiles": {}}
            if data.get("version") != 1 or not isinstance(data.get("profiles"), dict):
                raise ValueError()
            for entries in data["profiles"].values():
                if not isinstance(entries, dict):
                    raise ValueError()
                for old, new in RENAMED.items():  # carry saved preferences over to the new name
                    if old in entries:
                        entries.setdefault(new, entries.pop(old))
                for item in entries.values():
                    if (not isinstance(item, dict) or set(item) - {"enabled", "config"}
                            or ("enabled" in item and type(item["enabled"]) is not bool)
                            or not isinstance(item.get("config", {}), dict)):
                        raise ValueError()
        except (ValueError, AttributeError, TypeError):
            raise ValueError("invalid plugin settings; repair the local file before saving") from None
        return data, hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _valid_config(manifest, config):
        """Saved values that still validate; a stale field (plugin upgrade changed its
        schema, removed option, ...) is dropped with a warning instead of refusing to
        start the whole backend. The file is not rewritten, so nothing is lost."""
        try:
            return validate_values(manifest, config)
        except ValueError:
            pass
        values = {}
        for key, value in config.items():
            try:
                values.update(validate_values(manifest, {key: value}))
            except ValueError:
                print(f"[gah] ignoring invalid saved setting {manifest.name}.{key}; "
                      "using the default", file=sys.stderr, flush=True)
        return values

    def resolve(self, data):
        tree = copy.deepcopy(self.baseline)
        entries = {e["name"]: e for e in tree}
        for name, patch in data["profiles"].get(self.profile, {}).items():
            manifest = self.manifests.get(name)
            if manifest is None:
                continue  # keep preferences for temporarily absent plugin directories
            if protected(manifest):
                raise ValueError("protected plugins cannot be overridden by plugin settings")
            values = self._valid_config(manifest, patch.get("config", {}))
            if name not in entries:
                entries[name] = {"name": name, "disabled": True, "config": {}}
                index = next((i for i, e in enumerate(tree) if "frontend" in self.manifests[e["name"]].provides), len(tree))
                tree.insert(index, entries[name])
            entry = entries[name]
            if "enabled" in patch:
                entry["disabled"] = not patch["enabled"]
            entry["config"].update(values)
        return tree

    def issues(self, tree):
        dormant = frontend_capabilities(self.manifests)
        # worker_only plugins never mount in the host (their deps, e.g. run.host,
        # exist only inside a run), so a stale enabled entry must not block saves.
        enabled = {e["name"] for e in tree if not e["disabled"]
                   and not getattr(self.manifests.get(e["name"]), "worker_only", False)}
        available = set(HOST_CAPABILITIES)
        ready = set()
        while True:
            found = {name for name in enabled - ready if name in self.manifests and
                     all(cap.endswith("?") or cap in available for cap in self.manifests[name].inject)}
            if not found:
                break
            ready.update(found)
            for name in found:
                available.update(self.manifests[name].provides)
        issues = []
        for name in sorted(enabled - ready):
            m = self.manifests.get(name)
            missing = [c for c in m.inject if not c.endswith("?") and c not in available] if m else ["manifest"]
            if m and missing and set(missing) <= dormant:
                continue    # add-on for a frontend that is not selected: dormant, not broken
            issues.append(f"{name}: missing {', '.join(missing)}")
        owners = {}
        for name in sorted(enabled):
            m = self.manifests.get(name)
            for cap in m.provides if m else []:
                if cap in owners:
                    issues.append(f"{name}: {cap} conflicts with {owners[cap]}")
                owners[cap] = name
        return issues

    def write(self, data):
        raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(raw) > MAX_FILE:
            raise ValueError("plugin settings file is too large")
        fd, tmp = tempfile.mkstemp(prefix=".plugins-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


class PluginManager:
    def __init__(self, ctx, preferences, running_tree):
        self.ctx = ctx
        self.preferences = preferences
        self.running_tree = copy.deepcopy(running_tree)

    def catalog(self):
        p = self.preferences
        with p.lock:
            data, revision = p.read()
            desired = {e["name"]: e for e in p.resolve(data)}
            running = {e["name"]: e for e in self.running_tree}
            items = []
            for name, m in sorted(p.manifests.items()):
                absent = {"name": name, "disabled": True, "config": {}}
                target, current = desired.get(name, absent), running.get(name, absent)
                h = self.ctx.runtime.handles.get(name)
                fields = public_fields(m) if not protected(m) else {}
                values, secrets_set = {}, []
                for key, spec in fields.items():
                    value = target["config"].get(key, spec.get("default"))
                    if spec.get("secret"):
                        if isinstance(value, str) and value:
                            secrets_set.append(key)
                        continue  # write-only: never sent to the browser or the agent
                    try:
                        values.update(validate_values(m, {key: value}))
                    except ValueError:
                        pass
                pending = (target["disabled"] != current["disabled"] or target["config"] != current["config"]
                           or (not current["disabled"] and h is None and name in getattr(
                               self.ctx.runtime, "unmet_packages", {})))
                lack = missing_packages(m)
                from .plugin_import import read_source_meta
                items.append({"name": name, "version": getattr(m, "version", "") or "",
                              "description": m.description,
                              "description_zh": getattr(m, "description_zh", ""),
                              "category": getattr(m, "category", "other"),
                              "worker_only": getattr(m, "worker_only", False),
                              "workers": list(getattr(m, "workers", [])),
                              "state": h.state if h else ("missing_packages" if lack and not current["disabled"]
                                                          else "disabled"),
                              "packages": list(getattr(m, "packages", [])), "missing_packages": lack,
                              "error": "plugin activation failed; see local logs" if h and h.error else None,
                              "enabled": not target["disabled"], "restart_required": pending,
                              "protected": protected(m), "hot": hot_capable(m, p.manifests),
                              "run_safe": run_safe(m, p.manifests),
                              "source": "user" if user_plugin(m) else "builtin",
                              "source_meta": read_source_meta(m.path) if user_plugin(m) else {},
                              "fields": {k: ({x: y for x, y in v.items() if x != "default"} if v.get("secret") else v)
                                         for k, v in fields.items()},
                              "config": values, "secrets_set": secrets_set,
                              "requires": m.inject, "provides": m.provides,
                              "missing": [c for c in m.inject if not c.endswith("?") and not self.ctx.has(c)],
                              "dependents": sorted(n for n, other in p.manifests.items()
                                                   if n != name and n in desired and not desired[n]["disabled"]
                                                   and set(other.inject) & set(m.provides)),
                              "overridden": name in data["profiles"].get(p.profile, {})})
            return {"items": items, "revision": revision, "profile": p.profile,
                    "restart_required": any(i["restart_required"] for i in items),
                    "issues": p.issues(list(desired.values())),
                    "install_job": self.install_status(), "package_index": package_index()}

    _install_lock = threading.Lock()
    _install_job = None
    _JOB_LOG_LINES = 400

    def install_status(self):
        """Snapshot of the current/last background package install, or None."""
        job = self._install_job
        if job is None:
            return None
        return {**{k: v for k, v in job.items() if k != "log"}, "log": "\n".join(list(job["log"]))}

    def install(self, body):
        """Start installing a plugin's declared ``packages`` (explicit user action).

        The install runs in a background thread and returns at once; progress (state
        and the installer's output, line by line) is reported as ``install_job`` in
        :meth:`catalog`, which the UI polls. ``index_url`` in ``body`` (may be "")
        saves the package index (mirror) first; a body with only ``index_url`` just
        saves it. A hot plugin can then be re-enabled/saved to activate without a
        restart.
        """
        if not isinstance(body, dict):
            raise ValueError("unknown plugin")
        if "index_url" in body:
            if self._install_job is not None and self._install_job["state"] == "running":
                raise RuntimeError("another package installation is running")
            set_index_url(body.get("index_url"))
        name = body.get("name")
        if name is None and "index_url" in body:
            return {"ok": True, "catalog": self.catalog()}
        m = self.preferences.manifests.get(name) if isinstance(name, str) else None
        if m is None:
            raise ValueError("unknown plugin")
        lack = missing_packages(m)
        if not lack:
            return {"ok": True, "started": False, "catalog": self.catalog()}
        if not self._install_lock.acquire(blocking=False):
            raise RuntimeError("another package installation is running")
        try:
            index = package_index()
            job = {"name": name, "packages": list(lack), "index_url": index, "state": "running",
                   "ok": None, "started": time.time(), "finished": None, "log": []}
            log_lines = job["log"]

            def on_line(line):
                log_lines.append(line.rstrip("\r\n"))
                if len(log_lines) > self._JOB_LOG_LINES:
                    del log_lines[:len(log_lines) - self._JOB_LOG_LINES]

            def work():
                ok = False
                try:
                    result = install_packages(m, lack, on_line=on_line, index_url=index)
                    ok = bool(result.get("ok"))
                    if not ok and not log_lines:
                        on_line(result.get("output") or "")
                except Exception as e:  # never leave the job "running"
                    logging.getLogger(__name__).exception("package install for %s failed", name)
                    on_line(f"error: {e!r}")
                finally:
                    job.update(ok=ok, state="ok" if ok else "failed", finished=time.time())
                    self._install_lock.release()

            type(self)._install_job = job
            threading.Thread(target=work, name=f"gah-install-{name}", daemon=True).start()
        except BaseException:
            self._install_lock.release()
            raise
        return {"ok": True, "started": True, "catalog": self.catalog()}

    def run_safe(self, name):
        """True if ``name`` may be changed while a task is running."""
        m = self.preferences.manifests.get(name) if isinstance(name, str) else None
        return bool(m) and run_safe(m, self.preferences.manifests)

    def change(self, body):
        p = self.preferences
        with p.lock:
            name = body.get("name")
            if not isinstance(name, str) or name not in p.manifests:
                raise ValueError("unknown plugin")
            if protected(p.manifests[name]):
                raise ValueError("this plugin is protected; use startup configuration")
            if getattr(p.manifests[name], "worker_only", False):
                raise ValueError("worker-only plugin; it is loaded automatically inside task workers")
            action = body.get("action", "save")
            if action not in {"save", "reset"}:
                raise ValueError("unknown plugin action")
            p.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = p.path.with_name(p.path.name + ".lock")
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                raise RuntimeError("plugin settings are locked by another writer") from None
            try:
                os.close(fd)
                data, revision = p.read()
                if body.get("revision") != revision:
                    raise RuntimeError("plugin settings changed; reload before saving")
                entries = data["profiles"].setdefault(p.profile, {})
                if action == "reset":
                    entries.pop(name, None)
                else:
                    if type(body.get("enabled")) is not bool:
                        raise ValueError("enabled must be a boolean")
                    values = self._merge_secrets(p.manifests[name], entries.get(name, {}),
                                                 body.get("config", {}), body.get("clear_secrets", []))
                    entries[name] = {"enabled": body["enabled"], "config": values}
                issues = p.issues(p.resolve(data))
                if issues:
                    raise RuntimeError("dependency check failed: " + "; ".join(issues))
                p.write(data)
            finally:
                lock_path.unlink()
            result = {}
            if hot_capable(p.manifests[name], p.manifests):
                entry = next((e for e in p.resolve(data) if e["name"] == name),
                             {"name": name, "disabled": True, "config": {}})
                try:
                    self._hot_apply(name, entry)
                    result["applied"] = True
                except Exception as error:  # keep secrets out: report the class only
                    result["applied"] = False
                    result["hot_error"] = f"hot apply failed ({type(error).__name__}); restart to apply"
            return {**self.catalog(), **result}

    def update_config(self, name, values):
        """Merge ``values`` into ``name``'s saved settings without remounting it.

        For a plugin that edits its own settings from its page (and applies them
        live itself): validates, writes under the settings lock and keeps the
        running entry in step so no pending restart is reported."""
        p = self.preferences
        with p.lock:
            manifest = p.manifests.get(name)
            if manifest is None or protected(manifest):
                raise ValueError("unknown or protected plugin")
            values = validate_values(manifest, values)
            p.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = p.path.with_name(p.path.name + ".lock")
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                raise RuntimeError("plugin settings are locked by another writer") from None
            try:
                os.close(fd)
                data, _revision = p.read()
                entry = data["profiles"].setdefault(p.profile, {}).setdefault(name, {})
                entry["config"] = {**entry.get("config", {}), **values}
                p.write(data)
            finally:
                lock_path.unlink()
            for item in self.running_tree:
                if item.get("name") == name:
                    item["config"] = {**item.get("config", {}), **values}
            return values

    @staticmethod
    def _merge_secrets(manifest, saved, config, clear):
        """Validate ``config``; an omitted or empty secret keeps the saved value and
        ``clear`` (secret keys) stores an empty string, which also masks startup config."""
        if not isinstance(config, dict):
            raise ValueError("config must be an object")
        if not isinstance(clear, list) or not all(isinstance(k, str) for k in clear):
            raise ValueError("clear_secrets must be a list of field names")
        fields = public_fields(manifest)
        secret = {k for k, v in fields.items() if v.get("secret")}
        if set(clear) - secret:
            raise ValueError("clear_secrets may only name secret fields")
        config = {k: v for k, v in config.items() if not (k in secret and v == "")}
        values = validate_values(manifest, config)
        old = saved.get("config", {}) if isinstance(saved, dict) else {}
        for key in secret:
            if key in clear:
                values[key] = ""
            elif key not in values and isinstance(old.get(key), str):
                values[key] = old[key]
        return values

    def _hot_apply(self, name, entry):
        """Unmount ``name`` and remount it from disk with ``entry``'s config."""
        rt = self.ctx.runtime
        m = self.preferences.manifests[name]
        unmet = getattr(rt, "unmet_packages", None)
        if unmet is None:
            unmet = rt.unmet_packages = {}
        if name in rt.handles:
            rt.remove(name)
        purge_modules(name)
        unmet.pop(name, None)
        running = {"name": name, "disabled": entry["disabled"], "config": copy.deepcopy(entry["config"])}
        if not entry["disabled"]:
            lack = missing_packages(m)
            if lack:
                unmet[name] = lack
            else:
                # On failure the running tree keeps its previous entry, so the
                # catalog still reports restart_required for this plugin.
                rt.add(m.to_plugin(), copy.deepcopy(entry["config"]))
        for i, e in enumerate(self.running_tree):
            if e["name"] == name:
                self.running_tree[i] = {**e, **running}
                break
        else:
            self.running_tree.append(running)

    def rescan(self):
        """Pick up plugins added to (or edited in) the user plugin directory."""
        from .kernel.loader import discover
        p = self.preferences
        with p.lock:
            for name, m in discover([user_plugin_dir()]).items():
                old = p.manifests.get(name)
                if old is None or (user_plugin(old) and hot_capable(old, p.manifests)):
                    p.manifests[name] = m
        return self.catalog()

    _import_lock = threading.Lock()

    def import_plugin(self, source, filename="", replace=False, subdir=None):
        """Install a user plugin from zip bytes or ``{"url", "ref", "subdir", "replace"}`` (git).

        The plugin lands in the user directory and is rescanned but stays disabled.
        Built-in names are refused; an existing user plugin is replaced only when it is disabled.
        """
        from . import plugin_import
        if not isinstance(source, (bytes, bytearray, dict)):
            raise ValueError("expected a zip archive or a git URL")
        if not self._import_lock.acquire(blocking=False):
            raise RuntimeError("another plugin import is in progress")
        try:
            items = {i["name"]: i for i in self.catalog()["items"]}
            manifests = self.preferences.manifests
            reserved = {n for n, m in manifests.items() if not user_plugin(m)} | PROTECTED
            replaceable = {n for n, m in manifests.items()
                           if user_plugin(m) and (not items.get(n, {}).get("enabled") or hot_capable(m, manifests))}
            try:
                result = plugin_import.install(source, user_plugin_dir(), reserved=reserved,
                                               replaceable=replaceable, filename=filename,
                                               replace=bool(replace), subdir=subdir or None)
            except plugin_import.PluginImportError as e:
                raise ValueError(str(e)) from None
            except FileExistsError as e:
                raise RuntimeError(str(e)) from None
            name = result["name"]
            old = manifests.get(name)
            was_enabled = bool(items.get(name, {}).get("enabled"))
            old_hot = bool(old is not None and hot_capable(old, manifests))
            if result["replaced"]:  # drop the cached old code so remount/enable loads the new files
                purge_modules(name)
            self.rescan()
            new_m = self.preferences.manifests.get(name)
            new_hot = bool(new_m is not None and hot_capable(new_m, self.preferences.manifests))
            if result["replaced"] and was_enabled:
                if old_hot and new_hot:
                    p = self.preferences
                    with p.lock:
                        data, _ = p.read()
                        entry = next((e for e in p.resolve(data) if e["name"] == name),
                                     {"name": name, "disabled": False, "config": {}})
                    try:
                        self._hot_apply(name, entry)
                        result["applied"] = True
                        result["hot_reloaded"] = True
                        result["restart_required"] = False
                    except Exception as error:
                        result["applied"] = False
                        result["restart_required"] = True
                        result["hot_error"] = f"hot apply failed ({type(error).__name__}); restart to apply"
                else:
                    result["restart_required"] = True
            else:
                result["restart_required"] = bool(result["replaced"] and old is not None and not old_hot)
            catalog = self.catalog()
            return {**catalog, "imported": result}
        finally:
            self._import_lock.release()

    def agent_control(self, body):
        """Small, revision-free surface for the agent: list / enable / disable / rescan.

        Only hot-capable (user directory) plugins can be toggled, so the agent can never
        disable core/host plugins or leave the host waiting for a restart.
        """
        body = body if isinstance(body, dict) else {}
        action = body.get("action", "list")
        if action == "rescan":
            catalog = self.rescan()
        elif action in {"enable", "disable"}:
            name = body.get("name")
            m = self.preferences.manifests.get(name) if isinstance(name, str) else None
            if m is None:
                raise ValueError("unknown plugin")
            if getattr(m, "worker_only", False):
                raise ValueError("worker-only plugin; it is loaded automatically inside task workers")
            if not (user_plugin(m) and hot_capable(m, self.preferences.manifests)):
                raise ValueError(f"only plugins in {paths.home().resolve() / 'plugins'} can be toggled at runtime")
            current = next(i for i in self.catalog()["items"] if i["name"] == name)
            catalog = self.change({"name": name, "action": "save", "enabled": action == "enable",
                                   "config": current["config"], "revision": self.catalog()["revision"]})
        elif action == "list":
            catalog = self.catalog()
        else:
            raise ValueError("unknown action; use list, enable, disable or rescan")
        items = [{k: i[k] for k in ("name", "version", "category", "state", "enabled", "hot", "source", "restart_required",
                                    "description", "missing_packages", "requires", "provides", "missing")} for i in catalog["items"]
                 if not i.get("worker_only")]
        out = {"items": items, "issues": catalog["issues"]}
        for k in ("applied", "hot_error"):
            if k in catalog:
                out[k] = catalog[k]
        return out
