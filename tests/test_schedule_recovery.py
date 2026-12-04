"""Public schedule entrypoints, worker recovery, and coordination across local services."""

import importlib
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.cli.main import cli
from flowyml.core.schedule_target import ScheduledPipeline
from flowyml.core.scheduler import PipelineScheduler, Schedule, ScheduleExecution, _next_occurrence
from flowyml.core.scheduler_config import SchedulerConfig
from flowyml.ui.backend.routers import schedules
from flowyml.utils.config import reset_config


@pytest.fixture
def project(tmp_path, monkeypatch, source_pythonpath):
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PYTHONPATH", source_pythonpath)
    monkeypatch.setenv("FLOWYML_SCHEDULER_DB_PATH", str(tmp_path / "scheduler.db"))
    monkeypatch.setenv("FLOWYML_SCHEDULER_CHECK_INTERVAL", "0.05")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    reset_config()
    monkeypatch.setattr("flowyml.ui.backend.dependencies._store", None)
    (folder / "pipelines").mkdir()
    (folder / "pipelines/train.py").write_text(
        "from pathlib import Path\nfrom flowyml import Pipeline, step\n"
        "@step(outputs=['metric'])\ndef fit():\n"
        "    Path('trained.txt').open('a').write('trained\\n')\n    return 17\n"
        "def create_pipeline():\n    p = Pipeline('train')\n    p.add_step(fit)\n    return p\n",
    )
    yield folder
    reset_config()


def due(scheduler, name):
    item = next(s for s in scheduler.list_schedules() if s.pipeline_name == name)
    item.next_run = datetime.now(timezone.utc) - timedelta(seconds=1)
    scheduler._persistence.save_schedule(item)
    return item


def wait_for(get, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = get()
        if value:
            return value
        time.sleep(0.02)
    pytest.fail("Scheduled operation did not complete")


def test_installed_cli_recovers_and_executes_from_the_original_project(project):
    runner = CliRunner()
    result = runner.invoke(cli, ["schedule", "create", "train", "interval", "3600", "--stack", "local"])
    assert result.exit_code == 0, result.output
    assert "train" in runner.invoke(cli, ["schedule", "list"]).output
    assert runner.invoke(cli, ["schedule", "pause", "train"]).exit_code == 0
    assert "paused" in runner.invoke(cli, ["schedule", "list"]).output
    assert runner.invoke(cli, ["schedule", "resume", "train"]).exit_code == 0
    scheduler = PipelineScheduler()
    record = due(scheduler, "train")
    assert record.target["directory"] == str(project) and record.target["stack"] == "local"
    with (project / "service.log").open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "flowyml.cli.main", "schedule", "start"],
            cwd=project.parent,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:

            def completed():
                assert proc.poll() is None, (project / "service.log").read_text()
                history = scheduler.get_history("train")
                return history and history[0]["completed_at"] and history[0]

            row = wait_for(completed, seconds=20)
            assert row["success"] and row["run_id"] and row["status"] == "completed", (
                row,
                (project / "service.log").read_text(),
            )
            assert (project / "trained.txt").read_text() == "trained\n"
            assert len(scheduler.get_history("train")) == 1
            from flowyml.storage.run_stores import find_stored_run
            from flowyml.ui.backend.dependencies import iter_metadata_stores

            run, _ = find_stored_run(row["run_id"], iter_metadata_stores())
            assert run["status"] == "completed" and run["pipeline_name"] == "train"
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def test_api_creates_reloadable_alias_and_rejects_nonexecutable_history_and_invalid_controls(project, monkeypatch):
    monkeypatch.setattr(schedules, "_scheduler", None)
    app = FastAPI()
    app.include_router(schedules.router, prefix="/api/schedules")
    with TestClient(app) as client:
        route = "/api/schedules/"
        request = {
            "name": "nightly",
            "pipeline_name": "train",
            "project_name": "team",
            "schedule_type": "interval",
            "interval_seconds": 3600,
            "stack": "local",
        }
        assert client.post(route, json=request).status_code == 200
        (record,) = client.get(route, params={"project": "team"}).json()
        assert record["name"] == "nightly" and record["target"]["name"] == "train" and record["runnable"]
        assert client.get(route, params={"project": "another"}).json() == []
        assert client.post(route, json={**request, "interval_seconds": 0}).status_code == 422
        assert client.post(route, json={**request, "timezone": "missing/zone"}).status_code == 422
        assert client.post(route, json={**request, "pipeline_name": "history_only"}).status_code == 422
        assert client.post(route + "missing/disable").status_code == 404
        assert client.delete(route + "missing").status_code == 404
        assert client.post(route + "nightly/disable").status_code == 200
    restored = PipelineScheduler().list_schedules()[0]
    assert restored.target == record["target"] and not restored.enabled and restored.next_run is not None


def test_two_services_claim_once_and_preserve_controls_during_a_slow_job(project, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def launch(target):
        calls.append(target.name)
        started.set()
        release.wait(5)
        return {"run_id": "real-run", "status": "failed", "error": "training failed"}

    monkeypatch.setattr(ScheduledPipeline, "__call__", launch)
    one, two = PipelineScheduler(), PipelineScheduler()
    one.register("nightly", ScheduledPipeline.resolve("train"), "interval", "1", context={"asset": "a"})
    due(one, "nightly")
    one.start()
    two.start()
    try:
        assert started.wait(3)
        assert two.get_history("nightly")[0]["status"] == "running"
        time.sleep(1.15)
        assert calls == ["train"]
        two.disable("nightly")
        release.set()
        row = wait_for(lambda: next((row for row in one.get_history("nightly") if row["completed_at"]), None))
        assert not row["success"] and row["run_id"] == "real-run" and row["error"] == "training failed"
        saved = one.list_schedules()[0]
        assert (
            saved.target["name"] == "train" and saved.context == {"asset": "a"} and saved.last_run and not saved.enabled
        )
        two.enable("nightly")
        assert one.list_schedules()[0].next_run > datetime.now(timezone.utc)
        one.unschedule("nightly")
        assert two.list_schedules() == []
    finally:
        release.set()
        one.stop()
        two.stop()


def test_interrupted_occurrence_is_visible_and_is_not_submitted_again(project, monkeypatch):
    runner = PipelineScheduler()
    runner.register("nightly", ScheduledPipeline.resolve("train"), "interval", "36000")
    item = due(runner, "nightly")
    execution = ScheduleExecution("nightly", datetime.now(timezone.utc))
    assert runner._persistence.claim(item, execution, due_only=True)
    assert runner.get_history("nightly")[0]["status"] == "running"
    callback = Mock()
    monkeypatch.setattr(ScheduledPipeline, "__call__", callback)
    recovered = PipelineScheduler()
    recovered._tick()
    history = recovered.get_history("nightly")
    assert len(history) == 1 and history[0]["status"] == "failed" and "exited" in history[0]["error"]
    callback.assert_not_called()


def test_process_local_callbacks_remain_unbound_after_restart_and_can_be_registered_again(project):
    first = PipelineScheduler()
    callback = Mock(return_value={"status": "submitted", "run_id": "remote-run"})
    first.schedule_interval("dynamic", callback, seconds=2, context={"seed": 3})
    first.disable("dynamic")
    second = PipelineScheduler()
    (restored,) = second.list_schedules()
    assert restored.pipeline_func is None and restored.context == {"seed": 3}
    second.schedule_interval("dynamic", callback, seconds=2, context={"seed": 3})
    item = second.list_schedules()[0]
    assert not item.enabled and item.next_run == restored.next_run
    second.enable("dynamic")
    second._run_pipeline(second.list_schedules()[0])
    (row,) = second.get_history("dynamic")
    assert row["run_id"] == "remote-run" and row["success"] is None and row["status"] == "submitted"
    for key in ("started_at", "completed_at"):
        observed = datetime.fromisoformat(row[key])
        assert observed.utcoffset() == timedelta(0)
        assert abs((datetime.now(timezone.utc) - observed).total_seconds()) < 5


def test_invalid_cli_definitions_return_failure_and_hourly_cadence_uses_wall_time(project):
    runner = CliRunner()
    for args in (["train", "interval", "0"], ["train", "daily", "25:00"], ["missing", "interval", "60"]):
        assert runner.invoke(cli, ["schedule", "create", *args]).exit_code != 0
    assert PipelineScheduler().list_schedules() == []
    zone = ZoneInfo("America/New_York")
    schedule = Schedule("clock", "daily", "02:30", None, timezone=zone.key)
    result = _next_occurrence(schedule, datetime(2026, 3, 7, 3, tzinfo=zone))
    assert result == datetime(2026, 3, 9, 2, 30, tzinfo=zone)
    schedule.schedule_value = "01:30"
    result = _next_occurrence(schedule, datetime(2026, 11, 1, 1, 40, tzinfo=zone, fold=0))
    assert result.date().isoformat() == "2026-11-02"


def test_replacing_process_local_callback_never_runs_the_old_function(project):
    old, new = Mock(return_value=True), Mock(return_value=True)
    first, second = PipelineScheduler(), PipelineScheduler()
    previous = first.schedule_interval("same", old, seconds=100)
    second.schedule_interval("same", new, seconds=100)
    assert first.list_schedules()[0].pipeline_func is None
    first._run_pipeline(previous)
    second._run_pipeline(second.list_schedules()[0])
    old.assert_not_called()
    new.assert_called_once_with()


def test_registered_dashboard_factory_executes_after_its_server_exits(project, monkeypatch):
    module_name = "registered_schedule_fixture_" + uuid4().hex
    (project / (module_name + ".py")).write_text(
        (project / "pipelines/train.py").read_text()
        + "\nfrom flowyml.registry.pipeline_registry import register_pipeline\n"
        "@register_pipeline('registered-train')\ndef training_factory():\n    return create_pipeline()\n",
    )
    monkeypatch.syspath_prepend(str(project))
    monkeypatch.setattr(schedules.pipeline_registry, "pipelines", dict(schedules.pipeline_registry.pipelines))
    monkeypatch.setattr(schedules, "_scheduler", None)
    app = FastAPI()
    app.include_router(schedules.router, prefix="/api/schedules")
    try:
        importlib.import_module(module_name)
        with TestClient(app) as client:
            response = client.post(
                "/api/schedules/",
                json={
                    "name": "nightly",
                    "pipeline_name": "registered-train",
                    "schedule_type": "interval",
                    "interval_seconds": 7200,
                },
            )
            assert response.status_code == 200, response.text
    finally:
        sys.modules.pop(module_name, None)
    restarted = PipelineScheduler()
    (record,) = restarted.list_schedules()
    assert record.target["module"] == module_name and record.target["attribute"] == "training_factory"
    restarted._run_pipeline(record)
    (result,) = restarted.get_history("nightly")
    assert result["run_id"] and result["status"] == "completed", result
    assert (project / "trained.txt").read_text() == "trained\n"


def test_reserved_path_databases_own_their_schedules_and_leave_legacy_file_untouched(tmp_path, monkeypatch, caplog):
    # Old SQLAlchemy URL interpolation truncated both project paths at the first
    # question mark. The resulting shared file cannot establish job ownership.
    legacy_path = tmp_path / "workspace"
    legacy = PipelineScheduler(SchedulerConfig(db_path=str(legacy_path)))
    legacy.register("old-job", ScheduledPipeline("old", str(tmp_path)), "interval", "3600")
    due(legacy, "old-job")
    old_contents = legacy_path.read_bytes()
    launched = []

    def launch(target):
        launched.append(target.name)
        return {"run_id": target.name, "status": "completed"}

    monkeypatch.setattr(ScheduledPipeline, "__call__", launch)
    paths = [tmp_path / f"workspace?project={name} #100%" / "scheduler.db" for name in ("left", "right")]
    for path in paths:
        scheduler = PipelineScheduler(SchedulerConfig(db_path=str(path)))
        assert scheduler.list_schedules() == []
        scheduler._tick()
        with scheduler._persistence.engine.connect() as conn:
            attached = {row.name: row.file for row in conn.exec_driver_sql("PRAGMA database_list")}
        assert Path(attached["main"]).resolve() == path.resolve() and path.is_file()
        scheduler.register("nightly", ScheduledPipeline(path.parent.name, str(tmp_path)), "interval", "3600")
    for path in paths:
        scheduler = PipelineScheduler(SchedulerConfig(db_path=str(path)))
        (restored,) = scheduler.list_schedules()
        assert restored.target["name"] == path.parent.name
        scheduler._run_pipeline(restored)
        (row,) = scheduler.get_history("nightly")
        assert row["run_id"] == path.parent.name
    assert launched == [path.parent.name for path in paths]
    assert legacy.get_history("old-job") == [] and legacy_path.read_bytes() == old_contents
    assert "Review that file" in caplog.text
