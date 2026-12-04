"""Ordinary SDK runs and enterprise audits share the terminal run history."""

import json
import os
import subprocess
import sys

import pytest
import yaml
from click.testing import CliRunner

from flowyml.cli.main import cli
from flowyml.core.project import ProjectManager
from flowyml.stacks.enterprise.audit import AuditRecord, AuditStore
from flowyml.ui.backend import dependencies


def test_compact_inspection_keeps_profiles_and_current_attempt_samples(history):
    store = dependencies.get_store()
    start = "2026-03-10T18:00:00Z"
    store.save_run(
        "profiled",
        {
            "run_id": "profiled",
            "status": "running",
            "start_time": start,
            "steps": {"fit": {"status": "running", "source_code": "def fit(): pass"}},
        },
    )
    store.save_artifact(
        "table",
        {
            "run_id": "profiled",
            "name": "table",
            "data": {"x": [1, 2]},
            "properties": {"samples": 2, "_full_data": {"x": [1, 2]}},
        },
    )
    store.record_step_heartbeat("profiled", "fit", {"memory_mb": 12.5, "cpu_percent": 0}, start)
    args = ["runs", "inspect", "profiled", "--format", "json"]
    reduced = json.loads(history.invoke(cli, [*args, "--compact"]).stdout)
    original = json.loads(history.invoke(cli, args).stdout)
    assert reduced["artifacts"][0]["properties"] == {"samples": 2}
    assert "data" not in reduced["artifacts"][0] and "source_code" not in reduced["steps"]["fit"]
    assert reduced["steps"]["fit"]["telemetry"]["memory_mb"] == 12.5
    assert reduced["steps"]["fit"]["telemetry"]["cpu_percent"] == 0
    assert original["artifacts"][0]["data"] == {"x": [1, 2]} and "source_code" in original["steps"]["fit"]


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dependencies, "_store", None)
    default = dependencies.get_store()
    project = ProjectManager().create_project("research").metadata_store
    for store, run_id, status, when in [
        (default, "newest", "running", "2026-03-10T18:00:00Z"),
        (project, "actual-long-run-id", "failed", "2026-03-10T15:00:00+02:00"),
    ]:
        store.save_run(run_id, {"status": status, "pipeline_name": "train", "start_time": when, "steps": {"fit": {}}})
    project.save_metric("actual-long-run-id", "loss", 0.125, step=3)
    project.save_artifact("out", {"run_id": "actual-long-run-id", "name": "[model]", "path": "artifacts/model"})

    audits = tmp_path / ".flowyml/audit"
    audits.mkdir(parents=True)
    for run_id, status, when in [
        ("actual-long-run-id", "pending", "2026-03-10T13:00:00Z"),
        ("audit-only", "succeeded", "2026-03-10T14:00:00Z"),
    ]:
        record = AuditRecord(
            run_id=run_id,
            status=status,
            started_at=when,
            project="research",
            pipeline="train",
            stack_name="azure",
            stack_version="1",
            stack_digest="abc",
        )
        (audits / f"{run_id}.json").write_text(record.model_dump_json())
    return CliRunner()


def test_history_filters_and_sorts_before_limit_and_preserves_audits(history):
    result = history.invoke(cli, ["runs", "list", "--format", "json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert [row["run_id"] for row in rows] == ["newest", "audit-only", "actual-long-run-id"]
    assert rows[-1]["status"] == "failed" and rows[-1]["stack_name"] == "azure"
    for status, expected in [("completed", "audit-only"), ("failed", "actual-long-run-id")]:
        result = history.invoke(
            cli,
            [
                "runs",
                "list",
                "--project",
                "research",
                "--pipeline",
                "train",
                "--status",
                status,
                "--limit",
                "1",
                "--format",
                "json",
            ],
        )
        assert [row["run_id"] for row in json.loads(result.stdout)] == [expected]
    assert "actual-long-run-id" in history.invoke(cli, ["runs", "list"]).stdout
    assert AuditStore().list_records(limit=1)[0].run_id == "audit-only"


@pytest.mark.parametrize("fmt", ["json", "yaml"])
def test_inspect_and_export_include_runtime_history_and_preserve_audit_fields(history, tmp_path, fmt):
    run_id = "actual-long-run-id"
    inspect = history.invoke(cli, ["runs", "inspect", run_id, "--format", fmt])
    assert inspect.exit_code == 0, inspect.output
    load = json.loads if fmt == "json" else yaml.safe_load
    detail = load(inspect.stdout)
    assert detail["stack_digest"] == "abc"
    execution = detail["execution"]
    assert execution["status"] == "failed" and execution["project"] == "research"
    assert execution["artifacts"][0]["name"] == "[model]"
    assert execution["metric_history"][0]["step"] == 3
    destination = tmp_path / f"export.{fmt}"
    export = history.invoke(cli, ["runs", "export", run_id, "--format", fmt, "-o", str(destination)])
    assert export.exit_code == 0 and load(destination.read_text()) == detail
    old = destination.read_bytes()
    missing = history.invoke(cli, ["runs", "export", "missing", "-o", str(destination)])
    assert missing.exit_code and destination.read_bytes() == old
    assert json.loads(history.invoke(cli, ["runs", "export", "audit-only"]).stdout)["status"] == "succeeded"


def test_json_history_keeps_summary_separate_and_represents_divergence(history):
    store = dependencies.get_store()
    store.save_run("diverged", {"metrics": {"best_loss": 2.0}})
    store.save_metric("diverged", "loss", float("inf"), step=1)
    result = history.invoke(cli, ["runs", "export", "diverged", "-o", "-"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["metrics"] == {"best_loss": 2.0}
    assert [(row["name"], row["value"]) for row in document["metric_history"]] == [("loss", None)]


def test_dashboard_and_cli_sort_the_same_instant_across_timezones(history):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from flowyml.ui.backend.routers import runs

    dependencies.get_store().save_run("different-zone", {"start_time": "2026-03-11T00:30:00+10:00"})
    app = FastAPI()
    app.include_router(runs.router, prefix="/runs")
    with TestClient(app) as client:
        assert [r["run_id"] for r in client.get("/runs/?limit=2").json()["runs"]] == ["newest", "different-zone"]
    result = history.invoke(cli, ["runs", "list", "--format", "json", "--limit", "2"])
    assert [r["run_id"] for r in json.loads(result.stdout)] == ["newest", "different-zone"]


def test_separate_cli_process_finds_programmatic_local_stack(history, tmp_path, source_pythonpath):
    from flowyml import Pipeline, step
    from flowyml.stacks.local import LocalStack

    @step
    def example():
        return "ok"

    stack = LocalStack(name="custom", metadata_path=str(tmp_path / "custom-store.db"))
    pipeline = Pipeline.from_steps(example, name="local-example", stack=stack, enable_experiment_tracking=False)
    assert pipeline.run(run_id="custom-run", auto_start_ui=False).success
    command = [sys.executable, "-m", "flowyml.cli.main", "runs", "inspect", "custom-run", "--format", "json"]
    child = subprocess.run(
        command,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": source_pythonpath},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert child.returncode == 0, child.stderr
    inspected = json.loads(child.stdout)
    assert inspected["steps"]["example"]["status"] == "completed" and inspected["stack_name"] == "custom"
    rows = json.loads(history.invoke(cli, ["runs", "list", "--pipeline", "local-example", "--format", "json"]).stdout)
    assert rows[0]["stack_name"] == "custom"
