"""A CLI monitoring session stays with one submitted job across errors and timeouts."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from click import unstyle
from click.testing import CliRunner

from flowyml.cli.main import cli
from flowyml.ui.backend import cloud_sync, run_logs
from flowyml.cli import monitoring


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = {"run_id": "test run", "remote_job_id": "job1", "platform": "azure_ml", "status": "running", "steps": {}}
    monkeypatch.setattr(monitoring, "_find_run", lambda _: (dict(run), None))
    elapsed = [0.0]

    def advance(seconds):
        elapsed[0] += seconds
        assert elapsed[0] < 60, "monitor exceeded the test deadline"

    monkeypatch.setattr("time.monotonic", lambda: elapsed[0])
    monkeypatch.setattr("time.sleep", advance)
    return run, elapsed


def test_sync_wait_recovers_and_retries_forced_refresh(job, monkeypatch):
    run, _ = job
    run.update(status="completed", cloud_sync_complete=True)
    poll = Mock(
        side_effect=[
            {**run, "cloud_sync_pending": "Sync in progress"},
            {**run, "cloud_sync_error": "upstream timeout", "cloud_sync_retryable": True},
            {**run, "cloud_sync_error": "upstream timeout", "cloud_sync_retryable": True},
            dict(run),
        ],
    )
    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    result = CliRunner().invoke(cli, ["sync", run["run_id"], "--refresh", "--wait"])
    assert result.exit_code == 0, result.output
    assert len(poll.call_args_list) == 4 and all(call.kwargs["refresh"] for call in poll.call_args_list)
    assert result.stderr.count("upstream timeout") == 1


@pytest.mark.parametrize(("wait", "retryable", "expected"), [(False, True, 1), (True, False, 1), (True, True, 4)])
def test_sync_keeps_one_shot_errors_and_bounds_consecutive_failures(job, monkeypatch, wait, retryable, expected):
    run, _ = job
    poll = Mock(return_value={**run, "cloud_sync_retryable": retryable, "cloud_sync_error": "upstream error"})
    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    result = CliRunner().invoke(cli, ["sync", run["run_id"], *(["--wait"] if wait else [])])
    assert result.exit_code == 1 and "upstream error" in result.stderr
    assert poll.call_count == expected


def test_log_follow_recovers_a_final_page_and_prints_cached_output_once(job, monkeypatch):
    run, _ = job
    run.update(status="completed", cloud_sync_complete=True)
    read = Mock(
        side_effect=[
            SimpleNamespace(text="cached\n", finished=False, error="throttled", retryable=True),
            SimpleNamespace(text="cached\nlate\n", finished=True, error=None),
        ],
    )
    monkeypatch.setattr(run_logs, "read_log_snapshot", read)
    result = CliRunner().invoke(cli, ["logs", run["run_id"], "--follow", "--timeout", "8"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "cached\nlate\n" and result.stderr.count("throttled") == 1


@pytest.mark.parametrize("follow", [False, True])
def test_permanent_log_error_keeps_cached_text_and_reports_failure(job, monkeypatch, follow):
    run, _ = job
    run.update(status="completed", cloud_sync_complete=True)
    read = Mock(return_value=SimpleNamespace(text="cached\n", finished=False, error="denied", retryable=False))
    monkeypatch.setattr(run_logs, "read_log_snapshot", read)
    result = CliRunner().invoke(cli, ["logs", run["run_id"], *(["--follow"] if follow else [])])
    assert result.exit_code == 1 and result.stdout == "cached\n" and "denied" in result.stderr
    assert read.call_count == 1


def test_submission_shares_one_deadline_for_logs_and_artifacts(job, monkeypatch):
    run, elapsed = job
    submitted = Mock(return_value={**run, "status": "submitted"})
    monkeypatch.setattr("flowyml.cli.run.run_pipeline", submitted)
    polls = []

    def poll(_run, _store, *, include_outputs=True, **kwargs):
        polls.append((elapsed[0], include_outputs))
        if not include_outputs and elapsed[0] >= 2:
            run.update(status="completed")
        return {**run, "cloud_sync_complete": False, "cloud_sync_pending": "Waiting for artifacts"}

    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    monkeypatch.setattr(
        run_logs,
        "read_log_snapshot",
        lambda *_, **kw: SimpleNamespace(
            text="hi\n",
            finished=run["status"] == "completed",
            error=None,
        ),
    )
    result = CliRunner().invoke(cli, ["run", "train", "--follow", "--timeout", "3"])
    assert result.exit_code == 124, result.output
    assert elapsed[0] == 3 and polls == [(0, False), (2, False), (2, True)]
    assert run["status"] == "completed" and submitted.call_count == 1 and run["run_id"] in result.stderr


def test_submission_timeout_while_reading_logs_does_not_start_another_wait(job, monkeypatch):
    run, elapsed = job
    monkeypatch.setattr("flowyml.cli.run.run_pipeline", Mock(return_value={**run, "status": "submitted"}))
    poll = Mock(return_value=run)
    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    monkeypatch.setattr(
        run_logs,
        "read_log_snapshot",
        lambda *_, **kw: SimpleNamespace(text="", finished=False, error=None),
    )
    result = CliRunner().invoke(cli, ["run", "train", "--follow", "--timeout", "1"])
    assert result.exit_code == 124 and elapsed[0] == 1
    assert run["status"] == "running" and poll.call_count == 1 and not poll.call_args.kwargs["include_outputs"]


def test_cli_refuses_to_follow_a_replacement_submission(job, monkeypatch):
    run, _ = job
    submit = Mock(return_value={**run, "status": "submitted", "remote_job_id": "original"})
    monkeypatch.setattr("flowyml.cli.run.run_pipeline", submit)
    poll = Mock()
    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    result = CliRunner().invoke(cli, ["run", "train", "--follow"])
    assert result.exit_code == 1 and "different execution" in result.stderr
    poll.assert_not_called()


@pytest.mark.parametrize("args", [["run", "train"], ["sync", "id"], ["logs", "id"]])
def test_timeout_requires_wait_mode_before_attempting_work(args, monkeypatch):
    submit = Mock()
    monkeypatch.setattr("flowyml.cli.run.run_pipeline", submit)
    result = CliRunner().invoke(cli, [*args, "--timeout", "1"])
    assert result.exit_code == 2 and "--timeout requires" in unstyle(result.stderr)
    submit.assert_not_called()


def test_follow_waits_for_a_discovered_step_and_replays_its_replacement_worker(job, monkeypatch):
    run, _ = job
    run["cloud_discovered_steps"] = True
    poll = Mock(
        side_effect=[
            dict(run),
            {**run, "steps": {"train": {"cloud_job_name": "attempt-1"}}},
            {**run, "steps": {"train": {"cloud_job_name": "attempt-2"}}, "status": "completed"},
        ],
    )
    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    monkeypatch.setattr(
        run_logs,
        "read_log_snapshot",
        lambda record, *_, **kw: SimpleNamespace(
            text="starting\n" if record["steps"] else "",
            finished=record["status"] == "completed",
            error=None,
        ),
    )
    result = CliRunner().invoke(cli, ["logs", run["run_id"], "--step", "train", "--follow", "--timeout", "8"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "starting\nstarting\n" and poll.call_count == 3


def test_follow_reports_an_undiscovered_step_when_the_job_finishes(job, monkeypatch):
    run, _ = job
    poll = Mock(side_effect=[dict(run), {**run, "status": "completed"}])
    monkeypatch.setattr(cloud_sync, "sync_cloud_run", poll)
    monkeypatch.setattr(
        run_logs,
        "read_log_snapshot",
        lambda *_, **kw: SimpleNamespace(text="", finished=False, error=None),
    )
    result = CliRunner().invoke(cli, ["logs", run["run_id"], "--step", "train", "--follow", "--timeout", "8"])
    assert result.exit_code == 1 and "Unknown step train" in result.stderr and poll.call_count == 2
