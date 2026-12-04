"""Local stops retain the owner, per-step outcomes and completed work."""

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from flowyml import Pipeline, step
from flowyml.core.conditional import If
from flowyml.core.executor import LocalExecutor, MonitorThread, StopExecution
from flowyml.storage.sql import SQLMetadataStore
from flowyml.tracking.runs import Run


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_SERVER_URL", "http://127.0.0.1:1")

    def unavailable(*args, **kwargs):
        raise requests.ConnectionError("dashboard is offline")

    monkeypatch.setattr(requests, "post", unavailable)
    original = MonitorThread.__init__

    def fast(self, *args, **kwargs):
        return original(self, *args, **{**kwargs, "interval": 0.03})

    monkeypatch.setattr(MonitorThread, "__init__", fast)


def build(*steps, store=None, tracking=False):
    pipeline = Pipeline.from_steps(
        *steps,
        name="local-cancellation",
        stack="local",
        enable_cache=False,
        enable_checkpointing=False,
        enable_experiment_tracking=tracking,
    )
    if store:
        pipeline.stack.metadata_store = store
        pipeline.metadata_store = store
    return pipeline


def check_saved(pipeline, run_id, state, steps):
    record = pipeline.metadata_store.load_run(run_id)
    assert record["status"] == state and record["end_time"]
    assert {name: v["status"] for name, v in record["steps"].items()} == steps
    path = pipeline.runs_dir / f"{run_id}.json"
    saved = json.loads(path.read_text())
    assert saved["state"] == state and {k: v["status"] for k, v in saved["steps"].items()} == steps
    tracked = Run.load(run_id, str(pipeline.runs_dir))
    assert tracked.metadata.status == state or (state == "completed" and tracked.metadata.status == "success")
    assert json.loads(path.read_text()) == saved


def test_offline_cli_stops_group_in_its_custom_store(tmp_path, source_pythonpath):
    entered, release = threading.Event(), threading.Event()
    store = SQLMetadataStore(str(tmp_path / "custom-store.db"))

    @step(outputs=["data"], execution_group="group")
    def prepare():
        return 3

    @step(inputs=["data"], outputs=["model"], execution_group="group", retry=2)
    def train(data):
        entered.set()
        while not release.wait(0.01):
            pass
        return data

    @step(inputs=["model"], outputs=["score"], execution_group="group")
    def evaluate(model):
        raise AssertionError("unstarted grouped worker ran")

    @step(inputs=["score"])
    def publish(score):
        raise AssertionError("unstarted downstream worker ran")

    pipeline = build(prepare, train, evaluate, publish, store=store, tracking=True)
    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(pipeline.run, run_id="offline-stop", auto_start_ui=False)
        try:
            assert entered.wait(10)
            assert store.load_run("offline-stop")["steps"]["train"]["status"] == "running"
            command = subprocess.run(
                [sys.executable, "-m", "flowyml.cli.main", "runs", "stop", "offline-stop"],
                cwd=tmp_path,
                env={**os.environ, "PYTHONPATH": source_pythonpath},
                text=True,
                capture_output=True,
                timeout=15,
            )
            assert command.returncode == 0, command.stdout + command.stderr
            result = work.result(timeout=8)
        finally:
            release.set()
    assert result.state == "stopped" and not result.success and result.outputs["data"] == 3
    assert result.step_results["train"].stopped and result.step_results["train"].retries == 0
    check_saved(
        pipeline,
        "offline-stop",
        "stopped",
        {"prepare": "completed", "train": "stopped", "evaluate": "skipped", "publish": "skipped"},
    )


@pytest.mark.parametrize("interrupt", [False, True])
def test_branch_interrupt_records_selected_step_and_skips_remaining(interrupt):
    @step(outputs=["value"])
    def prepare():
        return 1

    @step
    def selected():
        raise KeyboardInterrupt if interrupt else StopExecution

    @step
    def unused():
        raise AssertionError

    @step(inputs=["value"])
    def following(value):
        raise AssertionError

    pipeline = build(prepare, following)
    pipeline.add_control_flow(If(condition=lambda ctx: True, then_step=selected, else_step=unused))
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            pipeline.run(run_id="conditional", auto_start_ui=False)
    else:
        assert pipeline.run(run_id="conditional", auto_start_ui=False).state == "stopped"
    check_saved(
        pipeline,
        "conditional",
        "stopped",
        {"prepare": "completed", "selected": "stopped", "unused": "skipped", "following": "skipped"},
    )


@pytest.mark.parametrize(
    "more,fail,expected",
    [(True, False, "stopped"), (False, False, "completed"), (True, True, "failed")],
)
def test_stop_arriving_between_units_preserves_completed_or_failed_work(monkeypatch, more, fail, expected):
    @step(outputs=["x"])
    def first():
        if fail:
            raise ValueError("actual failure")
        return 1

    @step(inputs=["x"])
    def second(x):
        raise AssertionError

    pipeline = build(first, *([second] if more else []))
    execute = LocalExecutor.execute_step

    def request_after_step(self, step, *args, **kwargs):
        outcome = execute(self, step, *args, **kwargs)
        pipeline.metadata_store.request_stop("between")
        return outcome

    monkeypatch.setattr(LocalExecutor, "execute_step", request_after_step)
    result = pipeline.run(run_id="between", auto_start_ui=False)
    assert result.state == expected
    assert result.step_results["first"].status == ("failed" if fail else "completed")
    assert pipeline.metadata_store.get_run_status("between") == expected
    if more:
        assert pipeline.metadata_store.load_run("between")["steps"]["second"]["status"] == "skipped"


def test_offline_replaced_attempt_cannot_publish_over_its_successor(tmp_path):
    entered, successor, release = threading.Event(), threading.Event(), threading.Event()
    store = SQLMetadataStore(str(tmp_path / "attempts.db"))

    @step
    def previous():
        entered.set()
        while not release.wait(0.01):
            pass

    @step
    def current():
        successor.set()
        while not release.wait(0.01):
            pass
        return "current output"

    first, second = build(previous, store=store), build(current, store=store)
    with ThreadPoolExecutor(2) as pool:
        old = pool.submit(first.run, run_id="reused", auto_start_ui=False)
        try:
            assert entered.wait(8)
            new = pool.submit(second.run, run_id="reused", auto_start_ui=False)
            assert successor.wait(8)
            assert old.result(timeout=8).state == "stopped"
            assert store.get_run_status("reused") == "running"
            assert set(store.load_run("reused")["steps"]) == {"current"}
            assert not (first.runs_dir / "reused.json").exists()
        finally:
            release.set()
    assert new.result().state == "completed"
    check_saved(second, "reused", "completed", {"current": "completed"})


def test_worker_telemetry_encodes_names_and_identifies_the_attempt(monkeypatch):
    from types import SimpleNamespace

    posted = []

    def send(url, *, json, timeout):
        posted.append((url, json))
        return SimpleNamespace(status_code=200, json=lambda: {"action": "continue"})

    monkeypatch.setattr(requests, "post", send)

    @step(name="train#?")
    def worker():
        print("worker output")

    pipeline = build(worker)
    result = pipeline.run(run_id="run#?", auto_start_ui=False)
    urls = [url for url, _ in posted]
    assert any(url.endswith("/api/runs/run%23%3F/steps/train%23%3F/logs") for url in urls)
    assert [payload["run_start_time"] for url, payload in posted if url.endswith("/heartbeat")] == [
        result.start_time.isoformat(),
    ]


def test_failed_conditional_remains_failed_and_stops_following_steps():
    executed = []

    @step(outputs=["value"])
    def prepare():
        return 1

    @step
    def branch():
        raise ValueError("failed conditional")

    @step(inputs=["value"])
    def following(value):
        executed.append(value)

    pipeline = build(prepare, following)
    pipeline.add_control_flow(If(condition=lambda ctx: True, then_step=branch))
    result = pipeline.run(run_id="failed-branch", auto_start_ui=False)
    assert result.state == "failed" and result.step_results["branch"].status == "failed"
    assert not executed
