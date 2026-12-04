"""Reconnection by FlowyML run ID through the public Python API."""

import json
from unittest.mock import Mock

import pytest

from flowyml import ProjectManager, Run, RunSyncError, sync_run
from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend import cloud_sync, dependencies
from flowyml.ui.backend.cloud_providers import CloudArtifact, CloudRunInfo, CloudStepInfo
from flowyml.utils import config


@pytest.fixture
def project_provider(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FLOWYML_DATABASE_URL", raising=False)
    monkeypatch.setattr(config, "_global_config", config.FlowymlConfig(flowyml_home=tmp_path))
    monkeypatch.setattr(dependencies, "_store", None)
    project = ProjectManager().create_project("training")
    provider = Mock()
    provider.discover_artifacts.return_value = []
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: provider)
    return project, provider


def test_reconnect_discovers_project_and_finishes_step_metrics_artifacts_and_snapshot(project_provider, monkeypatch):
    project, provider = project_provider
    start, end = "2026-01-05T10:00:00", "2026-01-05T10:03:00"
    record = {
        "platform": "azure_ml",
        "remote_job_id": "job1",
        "status": "submitted",
        "start_time": start,
        "pipeline_name": "train",
        "azureml_nodes": {"task1": ["fit"]},
        "steps": {"fit": {"status": "submitted"}},
    }
    project.metadata_store.save_run("run1", record)
    snapshot = {
        "run_id": "run1",
        "pipeline_name": "train",
        "state": "submitted",
        "status": "submitted",
        "start_time": start,
        "ended_at": None,
        "metadata": {"remote_job_id": "job1"},
        "steps": {},
    }
    (project.runs_dir / "run1.json").write_text(json.dumps(snapshot))
    default_snapshot = config.get_config().runs_dir / "run1.json"
    default_snapshot.parent.mkdir(parents=True, exist_ok=True)
    other_project = {**snapshot, "metadata": {"remote_job_id": "another-job"}}
    default_snapshot.write_text(json.dumps(other_project))
    provider.get_run_status.side_effect = [
        CloudRunInfo("Running", "running"),
        CloudRunInfo(
            "Completed",
            "completed",
            end_time=end,
            steps={
                "task1": CloudStepInfo("task1", "completed", True, cloud_job_name="worker1"),
            },
        ),
    ]
    provider.discover_artifacts.return_value = [
        CloudArtifact("scores", "evaluation", step="fit", path="scores.json", metrics={"accuracy": 0.91}),
    ]
    monkeypatch.setattr("flowyml.tracking.sync.time.sleep", lambda _: None)
    result = sync_run("run1", wait=True, timeout=5)
    assert result["steps"]["fit"]["cloud_job_name"] == "worker1" and result["steps"]["fit"]["success"]
    assert result["metrics"] == {"accuracy": 0.91} and result["cloud_sync_complete"]
    assert result["project"] == "training" and dependencies.get_store().load_run("run1") is None
    independent = SQLMetadataStore(str(project.project_dir / "metadata.db"))
    assert independent.load_run("run1")["status"] == "completed"
    assert independent.list_assets(run_id="run1")[0]["path"] == "scores.json"
    assert sync_run("run1", store=independent)["cloud_sync_complete"]
    assert provider.get_run_status.call_count == 2
    loaded = Run.load("run1", runs_dir=project.runs_dir)
    assert loaded.metadata.status == "completed" and loaded.metadata.ended_at.isoformat() == end
    assert loaded.metadata.metrics == {"accuracy": 0.91}
    assert json.loads(default_snapshot.read_text()) == other_project
    independent.engine.dispose()


def test_failed_job_preserves_completed_sync_and_exposes_provider_reason(project_provider):
    project, provider = project_provider
    store = project.metadata_store
    store.save_run("failed-run", {"platform": "aws_batch", "remote_job_id": "batch-job", "status": "running"})
    provider.get_run_status.return_value = CloudRunInfo("FAILED", "failed", error="Worker exited with code 7")
    observed = sync_run("failed-run", store=store)
    assert observed["status"] == "failed"
    with pytest.raises(RunSyncError, match="Worker exited with code 7") as failed:
        sync_run("failed-run", wait=True, store=store)
    assert failed.value.run["cloud_sync_complete"] and failed.value.run["remote_job_id"] == "batch-job"
    provider.get_run_status.assert_called_once_with("batch-job")


def test_sync_refuses_an_old_submission_before_calling_provider(project_provider):
    project, provider = project_provider
    old = {"run_id": "repeat", "platform": "azure_ml", "status": "submitted", "remote_job_id": "old"}
    store = project.metadata_store
    store.save_run("repeat", {**old, "remote_job_id": "replacement"})
    updated = cloud_sync.sync_cloud_run(old, store, workspace={"workspace_name": "old-workspace"})
    assert updated["remote_job_id"] == "replacement" and "workspace_name" not in updated
    provider.get_run_status.assert_not_called()


def test_sync_validates_wait_and_keeps_local_jobs_out_of_remote_sync(project_provider):
    project, provider = project_provider
    store = project.metadata_store
    store.save_run("local", {"status": "completed"})
    with pytest.raises(ValueError, match="wait=True"):
        sync_run("local", timeout=1)
    with pytest.raises(TimeoutError, match="local"):
        sync_run("local", wait=True, timeout=0)
    with pytest.raises(RunSyncError, match="no remote job ID"):
        sync_run("local", store=store)
    with pytest.raises(RunSyncError, match="was not found"):
        sync_run("absent", store=store)
    provider.get_run_status.assert_not_called()


def test_explicit_store_selects_one_project_when_two_runs_share_an_id(project_provider):
    first, provider = project_provider
    second = ProjectManager().create_project("other")
    for owner in (first, second):
        record = {"platform": "azure_ml", "remote_job_id": owner.name, "status": "submitted"}
        owner.metadata_store.save_run("shared", record)
        (owner.runs_dir / "shared.json").write_text(json.dumps({"state": "submitted", "metadata": record}))
    provider.get_run_status.return_value = CloudRunInfo("Completed", "completed")
    assert sync_run("shared", store=second.metadata_store)["project"] == second.name
    provider.get_run_status.assert_called_once_with(second.name)
    assert json.loads((second.runs_dir / "shared.json").read_text())["state"] == "completed"
    assert json.loads((first.runs_dir / "shared.json").read_text())["state"] == "submitted"
    assert first.metadata_store.load_run("shared")["status"] == "submitted"
