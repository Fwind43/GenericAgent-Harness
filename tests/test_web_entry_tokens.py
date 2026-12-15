"""web-lan / web-tailscale: each entry owns its access token; resetting it never touches the main one."""
import importlib.util
from pathlib import Path

import pytest

PLUGINS = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins"


class FakeHost:
    def __init__(self, main=None):
        self.main, self.extra, self.main_sets = main, {}, 0

    def access(self):
        return {"token_required": bool(self.main), "port": 1, "host": "127.0.0.1"}

    def set_token(self, token):
        self.main, self.main_sets = token, self.main_sets + 1

    def set_access_token(self, name, token):
        if token and token == self.main:
            raise ValueError("an access token must differ from the main token")
        if token:
            self.extra[name] = token
        else:
            self.extra.pop(name, None)

    def entry_url(self, base=None, name=None):
        return f"{base}/?gah_token={self.extra.get(name) or self.main}"


def _plugin(name, cls, tmp_path, monkeypatch, host):
    spec = importlib.util.spec_from_file_location("gah_test_" + name.replace("-", "_"), PLUGINS / name / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.paths, "home", lambda: tmp_path)
    obj = getattr(mod, cls)(host, {})
    obj.state_file = tmp_path / (name + ".json")
    return mod, obj


CASES = [("web-tailscale", "Tailscale", "tailscale"), ("web-lan", "Lan", "lan")]


@pytest.mark.parametrize("name,cls,entry", CASES)
def test_reset_token_only_replaces_the_entry_token(name, cls, entry, tmp_path, monkeypatch):
    host = FakeHost("m" * 32)
    mod, obj = _plugin(name, cls, tmp_path, monkeypatch, host)
    try:
        assert mod.ENTRY == entry and obj.ensure_token() is False
        first = host.extra[entry]
        assert first != host.main and obj._load()["token"] == first
        obj.ensure_token()
        assert host.extra[entry] == first  # stable across restarts: phones stay signed in
        obj.reset_token()
        assert host.extra[entry] not in (first, host.main) and obj._load()["token"] == host.extra[entry]
        assert host.main == "m" * 32 and host.main_sets == 0
    finally:
        obj.close()


@pytest.mark.parametrize("name,cls,entry", CASES)
def test_entry_token_shared_with_main_by_older_versions_is_replaced(name, cls, entry, tmp_path, monkeypatch):
    host = FakeHost("m" * 32)
    mod, obj = _plugin(name, cls, tmp_path, monkeypatch, host)
    try:
        obj._save(token="m" * 32)
        obj.ensure_token()
        assert host.extra[entry] != "m" * 32 and host.main_sets == 0
    finally:
        obj.close()


@pytest.mark.parametrize("name,cls,entry", CASES)
def test_host_without_a_token_gets_a_main_token_and_a_separate_entry_token(name, cls, entry, tmp_path, monkeypatch):
    host = FakeHost(None)
    mod, obj = _plugin(name, cls, tmp_path, monkeypatch, host)
    try:
        assert obj.ensure_token() is True
        assert host.main and host.extra[entry] and host.main != host.extra[entry]
        assert obj._load()["host_token"] == host.main
    finally:
        obj.close()
