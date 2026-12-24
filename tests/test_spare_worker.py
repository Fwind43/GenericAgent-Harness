"""The process that waits for the next run with its imports done (ga_harness/spare_worker.py)."""
import multiprocessing
import os
import time

import pytest

from ga_harness.spare_worker import SpareWorker


def report(connection, recipe, payload):
    """Stands in for run_worker and tells which process got the run."""
    connection.send((os.getpid(), multiprocessing.current_process().name, recipe, payload))


@pytest.fixture
def spare():
    spare = SpareWorker(multiprocessing.get_context("spawn"), report)
    yield spare
    spare.close()


def ready(spare):
    """Starts a spare, waits until its imports are done and returns its process."""
    spare.prepare(0)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        waiting = spare.waiting
        if waiting and waiting[1].poll():
            return waiting[0]
        time.sleep(0.05)
    pytest.fail("no spare process became ready")


def test_a_spare_takes_one_run(spare):
    waiting = ready(spare)
    process, connection = spare.take()
    assert process is waiting and spare.take() is None
    connection.send(("gah-run-1", ["recipe"], {"task": "hello"}))
    assert connection.poll(30)
    assert connection.recv() == (process.pid, "gah-run-1", ["recipe"], {"task": "hello"})
    process.join(30)
    assert process.exitcode == 0


def test_a_spare_ends_when_the_host_lets_go(spare):
    process = ready(spare)
    spare.take()[1].close()
    process.join(30)
    assert process.exitcode == 0


def test_a_spare_from_another_environment_is_dropped(spare, monkeypatch):
    process = ready(spare)
    monkeypatch.setenv("SPARE_WORKER_TEST", "1")
    assert spare.take() is None and spare.waiting is None
    process.join(30)
    assert process.exitcode == 0


def test_a_spare_that_died_is_dropped(spare):
    process = ready(spare)
    process.terminate()
    process.join(30)
    assert spare.take() is None and spare.waiting is None


def test_close_ends_the_spare_for_good(spare):
    process = ready(spare)
    spare.close()
    process.join(30)
    assert not process.is_alive()
    spare.prepare(0)
    assert spare.timer is None and spare.waiting is None
