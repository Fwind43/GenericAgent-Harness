"""Tests for the progress that the desktop shell reads while the host starts."""
import json
import multiprocessing

from ga_harness import startup


def test_only_the_host_reports_its_start(tmp_path, monkeypatch):
    """The processes of runs import the launcher too, but the file is about the host alone."""
    target = tmp_path / "progress.json"
    monkeypatch.setenv(startup.ENV, str(target))
    child = multiprocessing.get_context("spawn").Process(target=startup.progress, args=("imports",))
    child.start()
    child.join(60)
    assert child.exitcode == 0 and not target.exists()

    startup.progress("plugins", "1/2 runs")
    assert json.loads(target.read_text(encoding="utf-8"))["stage"] == "plugins"
