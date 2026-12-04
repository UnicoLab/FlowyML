"""Operation-level regressions for stopping local and asynchronous provider runs."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.cli.main import cli
from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend import cloud_providers, cloud_sync, dependencies
from flowyml.ui.backend.routers import runs
from tests.test_run_metric_history import db_url as db_url


@pytest.fixture
def stored(tmp_path, monkeypatch, db_url):
    monkeypatch.chdir(tmp_path)
    store = SQLMetadataStore(db_url=db_url)
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, store)])
    monkeypatch.setattr(dependencies, "iter_metadata_stores", lambda: [(None, store)])
    app = FastAPI()
    app.include_router(runs.router, prefix="/runs")
    with TestClient(app) as client:
        yield store, client
    store.engine.dispose()


def test_provider_stop_is_idempotent_and_visible_through_stale_status(stored, monkeypatch):
    store, client = stored
    record = {"status": "running", "platform": "azure_ml", "remote_job_id": "job", "steps": {}}
    store.save_run("training", record)
    calls = []
    monkeypatch.setattr(cloud_providers.AzureProvider, "cancel", lambda _, job: calls.append(job))
    state = ["running"]
    monkeypatch.setattr(
        cloud_providers.AzureProvider,
        "get_run_status",
        lambda *_: cloud_providers.CloudRunInfo(state=state[0], status=state[0]),
    )
    monkeypatch.setattr(cloud_providers.AzureProvider, "discover_artifacts", lambda *_: [])
    for _ in range(2):
        response = client.post("/runs/training/stop")
        assert response.status_code == 200 and response.json()["run_status"] == "stopping"
        assert client.get("/runs/training").json()["status"] == "stopping"
    assert calls == ["job"]
    state[0] = "completed"  # A job can finish naturally while a cancellation is in flight.
    assert client.get("/runs/training").json()["status"] == "completed"
    assert client.post("/runs/training/stop").json()["run_status"] == "completed"
    assert calls == ["job"]


def test_stop_from_terminal_retries_after_provider_error(stored, monkeypatch):
    store, client = stored
    store.save_run("training", {"status": "submitted", "remote_job_id": "job", "platform": "azure_ml"})
    attempts = []

    def cancel(_, job):
        attempts.append(job)
        if len(attempts) == 1:
            raise RuntimeError("access denied")

    monkeypatch.setattr(cloud_providers.AzureProvider, "cancel", cancel)
    runner = CliRunner()
    failed = runner.invoke(cli, ["runs", "stop", "training"])
    assert failed.exit_code != 0 and "access denied" in failed.output
    assert store.load_run("training")["status"] == "submitted"
    done = runner.invoke(cli, ["runs", "stop", "training"])
    assert done.exit_code == 0 and "stopping" in done.output
    assert client.post("/runs/training/stop").json()["run_status"] == "stopping"
    assert attempts == ["job", "job"]


def test_simultaneous_stops_preserve_progress_and_terminal_races(stored, monkeypatch):
    store, _ = stored
    ready, release = Event(), Event()
    calls = []
    record = {"status": "running", "platform": "azure_ml", "remote_job_id": "job"}
    store.save_run("training", record)

    def cancel(_, job):
        calls.append(job)
        ready.set()
        assert release.wait(5)

    monkeypatch.setattr(cloud_providers.AzureProvider, "cancel", cancel)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(cloud_sync.stop_recorded_run, store.load_run("training"), store) for _ in range(2)]
        try:
            assert ready.wait(5)
            store.save_run("training", {**record, "metrics": {"epoch": 5}})
        finally:
            release.set()
        assert [p.result(timeout=5)["run_status"] for p in pending] == ["stopping", "stopping"]
    assert store.load_run("training")["metrics"] == {"epoch": 5} and calls == ["job"]
    store.save_run("training", {**record, "metrics": {"epoch": 6}})
    assert store.load_run("training")["status"] == store.get_run_status("training") == "stopping"
    store.save_run("training", {**record, "status": "completed"})
    assert store.get_run_status("training") == "completed"
    store.save_run("training", record)  # Explicitly reusing a finished run ID starts fresh.
    monkeypatch.setattr(
        cloud_providers.AzureProvider,
        "cancel",
        lambda *_: store.save_run("training", {**record, "status": "failed"}),
    )
    assert cloud_sync.stop_recorded_run(record | {"run_id": "training"}, store)["run_status"] == "failed"
    store.save_run("training", record)
    monkeypatch.setattr(
        cloud_providers.AzureProvider,
        "cancel",
        lambda *_: store.save_run("training", {**record, "remote_job_id": "replacement"}),
    )
    with pytest.raises(cloud_sync.StopTargetError, match="new attempt"):
        cloud_sync.stop_recorded_run(record | {"run_id": "training"}, store)
    assert store.load_run("training")["status"] == "running"


@pytest.mark.parametrize(
    "record,status",
    [
        ({"status": "running"}, 200),
        ({"status": "succeeded", "remote_job_id": "unknown"}, 200),
        ({"status": "cancelled"}, 200),
        ({"status": "submitted", "remote_job_id": "unknown"}, 409),
        ({"status": "submitted", "is_remote": True, "platform": "azure_ml"}, 409),
    ],
)
def test_stop_handles_local_legacy_and_unidentified_jobs(stored, record, status):
    store, client = stored
    store.save_run("r", record)
    assert client.post("/runs/r/stop").status_code == status
    assert store.load_run("r")["status"] == ("stopping" if record == {"status": "running"} else record["status"])
    assert client.post("/runs/missing/stop").status_code == 404
    assert CliRunner().invoke(cli, ["runs", "stop", "missing"]).exit_code != 0


def test_slow_cloud_poll_cannot_attach_old_outputs_to_a_replacement(stored, monkeypatch):
    store, _ = stored
    record = {"status": "running", "platform": "azure_ml", "remote_job_id": "first"}
    store.save_run("training", record)
    monkeypatch.setattr(
        cloud_providers.AzureProvider,
        "get_run_status",
        lambda *_: cloud_providers.CloudRunInfo(state="Completed", status="completed"),
    )

    def finish_first(*_):
        store.save_run("training", {**record, "remote_job_id": "second"})
        return [cloud_providers.CloudArtifact("stale", "weights", metrics={"loss": 1.0})]

    monkeypatch.setattr(cloud_providers.AzureProvider, "discover_artifacts", finish_first)
    result = cloud_sync.sync_cloud_run(store.load_run("training"), store)
    assert result["remote_job_id"] == "second" and result["status"] == "running"
    assert store.list_assets(run_id="training") == [] and store.get_metrics("training") == []


def test_cloud_artifacts_and_metrics_commit_together(stored, monkeypatch):
    store, _ = stored
    store.save_run("training", {"status": "running", "platform": "azure_ml", "remote_job_id": "first"})
    items = [
        cloud_providers.CloudArtifact("good", "weights", metrics={"score": 0.9}),
        cloud_providers.CloudArtifact("bad", "config", properties={"invalid": object()}),
    ]
    monkeypatch.setattr(
        cloud_providers.AzureProvider,
        "get_run_status",
        lambda *_: cloud_providers.CloudRunInfo(state="Completed", status="completed"),
    )
    monkeypatch.setattr(cloud_providers.AzureProvider, "discover_artifacts", lambda *_: items)
    result = cloud_sync.sync_cloud_run(store.load_run("training"), store)
    assert result["status"] == "completed" and not result["cloud_sync_complete"] and result["cloud_sync_error"]
    assert not store.list_assets(run_id="training") and not store.get_metrics("training")
    items[1].properties = {"valid": True}
    result = cloud_sync.sync_cloud_run(result, store)
    assert result["cloud_sync_complete"] and result["metrics"] == {"score": 0.9}
    assert {a["artifact_id"] for a in store.list_assets(run_id="training")} == {"good", "bad"}
