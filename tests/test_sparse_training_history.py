"""Sparse validation metrics retain their epoch positions in storage and charts."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend.routers import runs


def test_training_history_ignores_run_summaries_and_aligns_sparse_values(tmp_path, monkeypatch):
    store = SQLMetadataStore(str(tmp_path / "metrics.db"))
    store.save_run("training", {"status": "running", "metrics": {"val_loss": 0.01}})
    store.save_metric("training", "loss", 4.0, step=0)
    store.save_metric("training", "loss", 2.0, step=1)
    store.save_metric("training", "val_loss", 0.75, step=1)
    store.save_metric("training", "loss", 1.0, step=2)
    store.save_metric("training", "temperature", float("inf"), step=2)
    store.save_artifact("short", {"run_id": "training", "training_history": {"epochs": [1], "val_loss": [0.9]}})
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, store)])
    app = FastAPI()
    app.include_router(runs.router, prefix="/runs")
    with TestClient(app) as client:
        result = client.get("/runs/training/training-history").json()
        assert result["source"] == "metrics"
        assert result["training_history"] == {
            "epochs": [1, 2, 3],
            "train_loss": [4.0, 2.0, 1.0],
            "val_loss": [None, 0.75, None],
            "temperature": [None, None, None],
        }
        longer = {"epochs": [1, 2, 3, 4], "val_loss": [None, 0.75, None, 0.5]}
        store.save_artifact("model", {"run_id": "training", "properties": json.dumps({"training_history": longer})})
        restored = client.get("/runs/training/training-history").json()
        assert restored["source"] == "artifact" and restored["training_history"] == longer


def test_keras_callback_saves_sparse_history_and_last_observed_summary(tmp_path, monkeypatch):
    from flowyml.integrations.keras import FlowymlKerasCallback, keras

    if keras is None:
        pytest.skip("Optional Keras backend unavailable")
    monkeypatch.chdir(tmp_path)
    store = SQLMetadataStore(str(tmp_path / "callback.db"))
    callback = FlowymlKerasCallback("training", run_name="run", metadata_store=store, log_model=False)
    callback.on_epoch_end(0, {"loss": 4.0})
    callback.on_epoch_end(1, {"loss": 2.0, "val_loss": 0.75})
    callback.on_epoch_end(2, {"loss": 1.0})
    callback.on_train_end()
    saved = store.load_artifact("run_training_history")
    assert saved["training_history"]["val_loss"] == [None, 0.75, None]
    assert saved["properties"]["final_val_loss"] == saved["properties"]["best_val_loss"] == 0.75


def test_divergent_measurements_keep_dashboard_endpoints_readable(tmp_path, monkeypatch):
    from flowyml.ui.backend.main import app

    store = SQLMetadataStore(str(tmp_path / "divergence.db"))
    store.save_run("failed-fit", {"status": "failed", "metrics": {"loss": float("inf")}})
    store.save_metric("failed-fit", "loss", float("-inf"), step=0)
    store.save_artifact(
        "divergent",
        {
            "run_id": "failed-fit",
            "training_history": {
                "epochs": [1, 2],
                "val_loss": [0.5, float("nan")],
            },
        },
    )
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, store)])
    with TestClient(app) as client:
        path = "/api/runs/failed-fit"
        assert client.get("/api/runs/").json()["runs"][0]["metrics"]["loss"] is None
        assert client.get(path).json()["metrics"]["loss"] is None
        assert all(m["value"] is None for m in client.get(f"{path}/metrics").json()["metrics"])
        assert client.get(f"{path}/artifacts").json()["artifacts"][0]["training_history"]["val_loss"] == [0.5, None]
        assert client.get(f"{path}/training-history").json()["training_history"]["val_loss"] == [0.5, None]
