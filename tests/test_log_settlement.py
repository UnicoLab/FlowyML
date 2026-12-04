"""Provider publication can lag behind a job's terminal status."""

import time
from unittest.mock import Mock

import pytest
from filelock import FileLock

from flowyml.ui.backend.cloud_providers import AWSBatchProvider, CloudRunInfo
from flowyml.ui.backend.log_events import LOG_SETTLE_SECONDS, observe_log_status, read_events
from flowyml.ui.backend.routers import runs
from flowyml.ui.backend.run_logs import job_log_messages, read_log_snapshot
from flowyml.utils.config import get_config


@pytest.fixture
def clock(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def advance(seconds):
        now[0] += seconds

    monkeypatch.setattr(time, "sleep", advance)
    return advance


def test_tail_waits_for_backfilled_events_and_delivers_the_final_cursor(clock, monkeypatch):
    run = {"run_id": "batch", "remote_job_id": "worker", "platform": "aws_batch", "status": "running"}
    monkeypatch.setattr(runs, "_log_run", lambda *args, **kw: run)
    origin = time.time()
    since_values = []

    def fetch(since, until):
        since_values.append(since)
        yield "first", int(origin * 1000), "worker started"
        if time.time() >= origin + 8:
            yield "last", int((origin + 5) * 1000), "worker finished"
        if time.time() >= origin + LOG_SETTLE_SECONDS and since is None:
            yield "delayed", int((origin - 120) * 1000), "backfilled event"

    monkeypatch.setattr(AWSBatchProvider, "get_step_logs", lambda self, data, *args: read_events(data, "batch", fetch))

    def page(previous=None):
        previous = previous or {}
        return runs._log_page("batch", None, previous.get("offset", 0), previous.get("cursor"), True)

    first = page()
    assert first["logs"] == "worker started\n" and not first["finished"]
    run["status"] = "completed"
    observe_log_status(run)
    closing = page(first)
    assert closing["logs"] == "" and not closing["finished"]
    clock(8)
    later = page(closing)
    assert later["logs"] == "worker finished\n" and not later["finished"]
    clock(LOG_SETTLE_SECONDS - 8)
    final = page(later)
    assert final["logs"] == "backfilled event\nworker started\nworker finished\n"
    assert final["finished"] and final["reset"] and since_values[-1] is None
    replay = page(final)
    assert replay["finished"] and replay["logs"] == "" and not replay["reset"]


def test_sdk_yields_complete_lines_and_a_single_terminal_event(clock):
    provider = Mock()
    start = time.time()
    provider.get_run_status.side_effect = lambda _: CloudRunInfo(
        state="Done" if time.time() > start else "Active",
        status="completed" if time.time() > start else "running",
    )
    provider.get_step_logs.side_effect = lambda *args: "loading\nlast fragment" if time.time() >= start + 6 else "loa"
    stream = list(job_log_messages(provider, "job", {"platform": "aws_batch"}, interval=2))
    assert [event["message"] for event in stream] == ["loading", "last fragment", "Job completed"]
    assert [event["is_finished"] for event in stream] == [False, False, True]


def test_older_job_finishes_in_one_read_and_busy_final_reader_stays_open(clock):
    run = {"run_id": "old", "remote_job_id": "job", "platform": "aws_batch", "status": "completed"}
    observe_log_status(run, "2024-01-01T10:00:00Z")
    provider = Mock()
    provider.get_step_logs.return_value = "done\n"
    assert read_log_snapshot(run, None, provider).finished
    (lock,) = (get_config().runs_dir / "old" / "cloud-logs").glob("*.lock")
    with FileLock(lock):
        snapshot = read_log_snapshot(run, None, provider)
        assert snapshot.text == "done\n" and not snapshot.finished
    assert read_log_snapshot(run, None, provider).finished


def test_observed_running_job_and_late_children_get_their_final_polling_window(clock):
    from flowyml.ui.backend.log_events import LogPhase, log_phase

    run = {"run_id": "late", "remote_job_id": "job", "platform": "azure_ml", "status": "running"}
    observe_log_status(run)
    clock(2)
    run["status"] = "completed"
    old_end = "2024-01-01T10:00:00Z"
    observe_log_status(run, old_end, children_pending=True)
    assert log_phase(run) == LogPhase.SETTLING
    clock(LOG_SETTLE_SECONDS + 1)
    observe_log_status(run, old_end)
    assert log_phase(run) == LogPhase.SETTLING
    clock(LOG_SETTLE_SECONDS)
    assert log_phase(run) == LogPhase.FINISHED
