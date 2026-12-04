"""Worker liveness follows the current run attempt through dashboard restarts."""

import json
import os
import subprocess
import sys
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend.routers import runs
from tests.test_run_metric_history import db_url as db_url


def test_heartbeat_survives_a_restart_and_expires_only_for_running_steps(
    db_url,
    tmp_path,
    monkeypatch,
    source_pythonpath,
):
    store = SQLMetadataStore(db_url=db_url)
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, store)])
    app = FastAPI()
    app.include_router(runs.router, prefix="/runs")
    record = {
        "status": "running",
        "start_time": "2026-03-01T10:00:00",
        "steps": {
            "prepare": {"status": "completed"},
            "train": {"status": "running", "metrics": {"batches": 12}},
        },
    }
    store.save_run("worker", record)
    with TestClient(app) as client:
        for name in record["steps"]:
            response = client.post(
                f"/runs/worker/steps/{name}/heartbeat",
                json={"step_name": name, "metrics": {"memory_mb": 240}},
            )
            assert response.json() == {"action": "continue"}
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import json; from fastapi import FastAPI; from fastapi.testclient import TestClient; "
                    "from flowyml.ui.backend.routers import runs; app=FastAPI(); app.include_router(runs.router); "
                    "print(json.dumps(TestClient(app).get('/worker').json()['steps']['train']))"
                ),
            ],
            env={**os.environ, "PYTHONPATH": source_pythonpath, "FLOWYML_DATABASE_URL": db_url},
            cwd=tmp_path,
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
        after_restart = json.loads(child.stdout)
        assert after_restart["last_heartbeat"] > 0 and after_restart["metrics"] == {"batches": 12, "memory_mb": 240}
        with store.engine.begin() as conn:
            conn.execute(store.step_heartbeats.update().values(last_heartbeat=time.time() - 60))
        assert client.get("/runs/worker/dead-steps").json() == {"dead_steps": ["train"]}
        assert client.get("/runs/worker").json()["steps"]["train"]["status"] == "dead"
        assert store.load_run("worker")["steps"]["train"]["status"] == "running"
        client.post("/runs/worker/steps/train/heartbeat", json={"step_name": "train"})
        step = client.get("/runs/worker").json()["steps"]["train"]
        assert step["status"] == "running" and step["metrics"]["memory_mb"] == 240
        store.save_run("worker", {**record, "status": "stopped"})
        assert client.get("/runs/worker/dead-steps").json() == {"dead_steps": []}
        assert client.post("/runs/worker/steps/train/heartbeat", json={"step_name": "train"}).json() == {
            "action": "stop",
        }
        assert client.get("/runs/missing/dead-steps").status_code == 404
    store.engine.dispose()


def test_old_attempt_cannot_repopulate_the_new_attempt(db_url, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = SQLMetadataStore(db_url=db_url)
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, store)])
    app = FastAPI()
    app.include_router(runs.router, prefix="/runs")
    old = {"start_time": "2025-01-01", "status": "running", "steps": {"train": {"status": "running"}}}
    store.save_run("repeat", old)
    path = "/runs/repeat/steps/train/heartbeat"
    with TestClient(app) as client:
        beat = {"step_name": "train", "run_start_time": old["start_time"], "metrics": {"memory_mb": 200}}
        unknown = client.post("/runs/other-database/steps/train/heartbeat", json={**beat, "run_file_id": "private"})
        assert unknown.status_code == 404
        assert client.post(path, json=beat).json() == {"action": "continue"}
        store.save_run("repeat", {**old, "status": "failed"})
        store.save_run("repeat", {**old, "start_time": "2025-03-02"})
        assert store.get_run_status("repeat", start_time=old["start_time"]) is None
        assert not store.save_run_for_attempt("repeat", {**old, "status": "stopped"})
        assert client.post(path, json=beat).json() == {"action": "stop"}
        logs = "/runs/repeat/steps/train/logs"
        assert client.post(logs, json={"content": "late", "run_start_time": old["start_time"]}).json() == {
            "status": "superseded",
        }
        assert client.post(logs, json={"content": "new output", "run_start_time": "2025-03-02"}).json() == {
            "status": "success",
        }
        output = client.get("/runs/repeat/logs/tail", params={"step": "train"}).json()["logs"]
        assert "new output" in output and "late" not in output
        step = client.get("/runs/repeat").json()["steps"]["train"]
        assert "last_heartbeat" not in step and "metrics" not in step
        assert client.post(path, json={"step_name": "train"}).json() == {"action": "continue"}
        fresh = client.get("/runs/repeat").json()["steps"]["train"]
        assert fresh.get("last_heartbeat") and not fresh.get("metrics")
    store.engine.dispose()


def test_remote_metadata_worker_observes_cancellation_and_attempt_boundaries(db_url, monkeypatch):
    from flowyml.storage.remote import RemoteMetadataStore

    store = SQLMetadataStore(db_url=db_url)
    monkeypatch.setattr(runs, "get_store", lambda: store)
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, store)])
    app = FastAPI()
    app.include_router(runs.router, prefix="/api/runs")
    remote = RemoteMetadataStore("http://testserver/api")
    name = "test #1?"
    old = {"start_time": "2025-01-01", "status": "running", "pipeline_name": "train"}
    with TestClient(app) as remote._session:
        remote.save_run(name, old)
        assert remote.get_run_status(name, start_time=old["start_time"]) == "running"
        assert remote.load_run(name)["pipeline_name"] == "train"
        store.request_stop(name)
        assert remote.get_run_status(name) == "stopping"
        assert remote.save_run_for_attempt(name, {**old, "status": "stopped"})
        remote.save_run(name, {**old, "start_time": "2025-02-01"})
        assert remote.get_run_status(name, start_time=old["start_time"]) is None
        assert not remote.save_run_for_attempt(name, {**old, "status": "failed"})
        assert remote.get_run_status(name) == "running"
        remote.save_run("minimal", {"metrics": {"loss": float("inf"), "accuracy": 0.8}})
        assert remote.load_run("minimal")["metrics"] == {"loss": None, "accuracy": 0.8}
        assert [metric["name"] for metric in store.get_metrics("minimal")] == ["accuracy"]
    store.engine.dispose()
