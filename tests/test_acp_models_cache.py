"""acp-agents cached_models: reads only the picker cache and never fails on a bad file."""
import importlib.util
import json
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"


@pytest.fixture
def acp(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("gah_acp_agents_cache_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "options_file", lambda: tmp_path / "gah-acp-options.json")
    return mod


@pytest.mark.parametrize("content", [None, "", "{not json", "[]", "null", '{"agy": 3}',
                                     '{"agy": {"data": {"model": {"options": "x"}}}}'])
def test_cached_models_tolerates_missing_or_bad_cache(acp, content):
    if content is not None:
        acp.options_file().write_text(content, "utf-8")
    assert acp.cached_models("agy") == []


def test_cached_models_reads_values(acp):
    acp.options_file().write_text(json.dumps({"agy": {"data": {"model": {"options": [
        {"value": "gemini-4-neon"}, {"value": "provider/m:tag"}, {"name": "no value"}, "junk"]}}}}), "utf-8")
    assert acp.cached_models("agy") == ["gemini-4-neon", "provider/m:tag"]
    assert acp.cached_models("codex") == []
