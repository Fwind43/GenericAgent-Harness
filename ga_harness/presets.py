"""Agent presets (modes): what an isolated worker run can do beyond the runtime.

A mode is defined by the plugins it enables. Every run mounts the infrastructure
in ``worker.DEFAULT_PLUGINS``; all agent capabilities (tools, prompt additions)
come from the mode's ``plugins``. Sessions without a preset use the built-in
``standard`` preset (shown as "Standard" and not listed as a separate mode).

A preset is a TOML file in the built-in ``ga_harness/presets/`` directory or in
``~/.ga-harness/presets/`` (user files override built-ins with the same id).
Fields (all optional except a usable file stem as id)::

    name / name_zh               display name
    plugins = ["..."]            plugins mounted in the run; one that also runs in the
                                 host is skipped while disabled there, a worker_only
                                 one is mounted with its default config; "*" adds
                                 every agent plugin enabled in the host when the run
                                 starts (worker.host_agent_plugins)
    description / description_zh
    prompt = "..."               appended to the system prompt (ga-prompt ``append``);
                                 ``{data_dir}`` becomes the absolute ga-harness data
                                 directory (``paths.home()``, i.e. ``$GAH_HOME``)
    prompt_file = "...md"        optional relative file in the preset directory (or
                                 built-in presets dir) appended to ``prompt``
    disable_tools = ["..."]      merged into ga-tools ``disable``
    [config.<plugin>]            shallow-merged into the config of a plugin that is
                                 already part of the worker recipe

Presets cannot remove or configure protected plugins.
"""
from __future__ import annotations

import copy
import re
import tomllib
from pathlib import Path
from . import paths

BUILTIN_DIR = Path(__file__).with_name("presets")
USER_DIR = paths.home() / "presets"
_INITIAL_USER_DIR = USER_DIR
PROTECTED = frozenset(("ga-core", "ga-hooks", "ga-events", "ga-stdout"))
STANDARD = "standard"
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _read_prompt_file(base_dir: Path, rel) -> str:
    if not isinstance(rel, str) or not rel.strip() or Path(rel).is_absolute():
        raise ValueError("prompt_file must be a relative path")
    for folder in (base_dir, BUILTIN_DIR):
        root = folder.resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError as e:
            raise ValueError("prompt_file must stay within the preset directory") from e
        if target.is_file():
            return target.read_text(encoding="utf-8")
    raise ValueError(f"prompt_file not found: {rel}")


def _parse(path):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tools = data.get("disable_tools", [])
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        raise ValueError("disable_tools must be a list of strings")
    plugins = data.get("plugins", [])
    if not isinstance(plugins, list) or not all(isinstance(p, str) and p for p in plugins):
        raise ValueError("plugins must be a list of plugin names")
    prompt = data.get("prompt", "")
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    if "prompt_file" in data:
        extra = _read_prompt_file(path.parent, data["prompt_file"])
        prompt = f"{prompt.rstrip()}\n\n{extra.strip()}" if prompt.strip() else extra
    config = data.get("config", {})
    if not isinstance(config, dict) or not all(isinstance(v, dict) for v in config.values()):
        raise ValueError("config must be a table of plugin tables")
    bad = PROTECTED & set(config)
    if bad:
        raise ValueError("protected plugins cannot be configured: " + ", ".join(sorted(bad)))
    return {"id": path.stem, "name": str(data.get("name") or path.stem),
            "name_zh": str(data.get("name_zh") or ""),
            "description": str(data.get("description") or ""),
            "description_zh": str(data.get("description_zh") or ""),
            "prompt": prompt, "disable_tools": list(tools), "config": config,
            "plugins": list(dict.fromkeys(plugins)),
            "builtin": path.parent == BUILTIN_DIR}


def _user_dir() -> Path:
    return USER_DIR if USER_DIR != _INITIAL_USER_DIR else paths.home() / "presets"


def expand_prompt(preset) -> str:
    """Return ``preset['prompt']`` with ``{data_dir}`` resolved to the live data directory."""
    prompt = (preset or {}).get("prompt") or ""
    return prompt.replace("{data_dir}", str(paths.home().resolve())) if prompt else ""


def load(dirs=None):
    """Return {id: preset}; invalid files are skipped and reported under ``errors``."""
    presets, errors = {}, {}
    for folder in dirs or (BUILTIN_DIR, _user_dir()):
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.toml")):
            if not _ID.match(path.stem):
                errors[path.name] = "invalid preset id"
                continue
            try:
                presets[path.stem] = _parse(path)
            except Exception as e:  # noqa: BLE001 - surfaced to the UI, never fatal
                errors[path.name] = str(e)
    return presets, errors


def catalog(current=None, dirs=None):
    presets, errors = load(dirs)
    # The standard preset is what "no preset" means; the UI shows it as Standard.
    items = [{k: p[k] for k in ("id", "name", "name_zh", "description", "description_zh", "builtin")}
             for p in presets.values() if p["id"] != STANDARD]
    current = None if current == STANDARD else current
    # ``missing``: the session stored a preset whose file is gone or invalid; runs refuse it,
    # so the UI must not present the session as Standard.
    return {"current": current if current in presets else None,
            "missing": current if current and current not in presets else None,
            "items": items, "errors": errors}


def get(preset_id, dirs=None):
    """The preset for a session; no id means the standard mode (None if absent)."""
    presets, _ = load(dirs)
    return presets.get(preset_id or STANDARD)


def apply(recipe, preset):
    """Return a new recipe with ``preset`` applied; raises if a needed plugin is absent."""
    if not preset:
        return recipe
    recipe = [(manifest, copy.deepcopy(config)) for manifest, config in recipe]
    configs = {manifest.name: config for manifest, config in recipe}

    def need(name):
        if name not in configs:
            raise ValueError(f"preset {preset['id']!r} needs plugin {name!r} to be active")
        return configs[name]

    if preset.get("prompt"):
        config = need("ga-prompt")
        old = config.get("append", "")
        prompt = expand_prompt(preset)
        config["append"] = (old + "\n\n" if old else "") + prompt
    if preset.get("disable_tools"):
        config = need("ga-tools")
        disabled = list(config.get("disable", []))
        config["disable"] = disabled + [t for t in preset["disable_tools"] if t not in disabled]
    for name, values in (preset.get("config") or {}).items():
        if name in PROTECTED:
            raise ValueError(f"protected plugin {name!r} cannot be configured")
        need(name).update(copy.deepcopy(values))
    return recipe
