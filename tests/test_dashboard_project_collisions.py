"""Existing projects can independently reuse provider, run, artifact, experiment and trace IDs."""

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.core.project import ProjectManager
from flowyml.storage.run_stores import find_stored_run
from flowyml.ui.backend import dependencies
from flowyml.ui.backend.routers import ai_context, assets, experiments, metrics, pipelines, projects, stats, traces
from flowyml.utils.config import FlowymlConfig
from flowyml.utils.run_logs import step_log_path

LEFT = "Left ? &"
RIGHT = "Right #"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    cfg = FlowymlConfig(
        flowyml_home=tmp_path,
        metadata_db=tmp_path / "global.db",
        projects_dir=tmp_path / "projects",
        artifacts_dir=tmp_path / "artifacts",
        runs_dir=tmp_path / "runs",
    )
    monkeypatch.setattr("flowyml.utils.config._global_config", cfg)
    monkeypatch.setattr(
        "flowyml.plugins.stack_config.get_stack_manager",
        lambda: SimpleNamespace(list_stacks=lambda: []),
    )
    monkeypatch.delenv("FLOWYML_DATABASE_URL", raising=False)
    monkeypatch.setattr(dependencies, "_store", None)
    manager = ProjectManager()
    left, right = manager.create_project(LEFT), manager.create_project(RIGHT)
    shared = dependencies.get_store()

    def save(store, label, score, *, project=None):
        store.save_run(
            "training",
            {
                "pipeline_name": "training",
                "status": "completed",
                "duration": score,
                "start_time": "2026-01-01T10:00:00Z",
                "project": project,
                "steps": {"fit": {"status": "running", "duration": None}},
            },
        )
        store.log_model_metrics(project=project, model_name="classifier", metrics={"quality": score}, run_id="training")
        store.save_metric("training", "quality", score)
        store.save_artifact(
            "model",
            {
                "run_id": "training",
                "name": "model",
                "step": "fit",
                "path": "result.txt",
                "type": "Model",
                "value": label,
                "project": project,
            },
        )
        store.save_experiment("eval", "Evaluation", description=label, project=project)
        store.log_experiment_run("eval", "training", metrics={"quality": score})
        for key, parent in (("root", None), ("child", "root")):
            store.save_trace_event(
                {
                    "event_id": key,
                    "trace_id": "trace",
                    "parent_id": parent,
                    "event_type": "session" if not parent else "llm",
                    "name": label + " " + key,
                    "start_time": 1 if not parent else 2,
                    "total_tokens": score,
                    "project": project,
                },
            )

    save(shared, "outdated mirror", 99, project=LEFT)
    for project, score in ((left, 1), (right, 2)):
        save(project.metadata_store, project.name, score)
        (project.artifacts_dir / "result.txt").write_text(project.name)
        record, _ = find_stored_run("training", dependencies.iter_metadata_stores(), project=project.name)
        path = step_log_path(cfg.runs_dir, "training", "fit", run=record)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(project.name + " line\n")
    shared.save_run("loose", {"pipeline_name": "loose", "status": "completed"})
    shared.save_artifact("loose", {"run_id": "loose", "name": "unassigned"})
    left.metadata_store.save_run("loose", {"pipeline_name": "loose", "status": "completed"})
    left.metadata_store.save_artifact("loose", {"run_id": "loose", "name": "assigned"})
    shared.save_trace_event({"event_id": "spare-a", "trace_id": "shared-trace", "name": "left root", "project": LEFT})
    shared.save_trace_event(
        {"event_id": "nested-a", "parent_id": "spare-a", "trace_id": "shared-trace", "name": "left child"},
    )
    shared.save_trace_event({"event_id": "spare-b", "trace_id": "shared-trace", "name": "right root", "project": RIGHT})
    app = FastAPI()
    for module in (assets, experiments, metrics, pipelines, projects, stats, traces):
        app.include_router(module.router, prefix="/api/" + module.__name__.rsplit(".", 1)[-1])
    app.include_router(ai_context.router)
    return TestClient(app), left, right, shared


def test_project_counts_asset_owners_lineage_and_ai_context(workspace):
    client, left, right, _ = workspace
    totals = client.get("/api/stats/").json()
    assert (totals["runs"], totals["artifacts"], totals["total_models"], totals["total_experiments"]) == (4, 4, 2, 2)
    assert client.get("/api/assets/loose", params={"project": ""}).json()["name"] == "unassigned"
    assert client.get("/api/assets/loose").status_code == 409
    assert {row["name"] for row in client.get("/api/assets/", params={"project": ""}).json()["assets"]} == {
        "unassigned",
    }
    graph = client.get("/api/assets/lineage").json()
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert len(nodes) == len(graph["nodes"]) == 8
    for edge in graph["edges"]:
        assert nodes[edge["source"]]["project"] == nodes[edge["target"]]["project"]
    assert client.get("/api/assets/lineage", params={"asset_id": "model"}).status_code == 409
    for project, score in ((left, 1), (right, 2)):
        scope = {"project": project.name}
        asset = client.get("/api/assets/model", params=scope).json()
        assert asset["project"] == asset["run_project"] == asset["value"] == project.name
        assert client.get("/api/assets/model/download", params=scope).text == project.name
        assert client.get("/api/assets/model/content", params=scope).text == project.name
        entry = client.get("/api/experiments/eval", params=scope).json()
        (run,) = entry["runs"]
        assert (
            entry["description"] == run["project"] == project.name
            and run["duration"] == run["metrics"]["quality"] == score
        )
        metrics = client.get("/api/projects/" + quote(project.name, safe="") + "/metrics").json()["metrics"]
        assert any(row["metric_value"] == score for row in metrics)
        assert not any(row["metric_value"] == 3 - score for row in metrics)
        context = client.get("/api/ai/context/run/training", params=scope).json()
        assert context["summary"]["project"] == project.name
        assert context["summary"]["steps"][0]["status"] == "running"
        assert context["details"]["metrics"][0]["value"] == score
        assert context["details"]["logs"]["fit"][0]["message"] == project.name + " line"
        runs = client.get("/api/pipelines/training/runs", params=scope).json()["runs"]
        assert runs[0]["project"] == project.name and not any(k.startswith("_") for k in runs[0])
    for url in (
        "/api/assets/model",
        "/api/assets/model/download",
        "/api/experiments/eval",
        "/api/ai/context/run/training",
        "/api/traces/trace",
    ):
        assert client.get(url).status_code == 409
        assert client.get(url, params={"project": "missing"}).status_code == 404


def test_project_mutations_leave_other_records_and_files_in_place(workspace):
    client, left, right, shared = workspace
    left_scope, right_scope = {"project": LEFT}, {"project": RIGHT}
    assert client.put("/api/assets/model/project", json={"project_name": RIGHT}, params=left_scope).status_code == 409
    assert client.delete("/api/assets/model").status_code == 409
    assert (
        client.post(
            "/api/assets/model/upload",
            params=left_scope,
            files={"file": ("result.txt", b"new left")},
        ).status_code
        == 200
    )
    assert client.get("/api/assets/model/download", params=left_scope).content == b"new left"
    assert client.get("/api/assets/model/download", params=right_scope).text == RIGHT
    assert client.put("/api/assets/model/project", json={"project_name": "Moved"}, params=left_scope).status_code == 200
    assert client.get("/api/assets/model", params=left_scope).status_code == 404
    moved = client.get("/api/assets/model", params={"project": "Moved"}).json()
    assert (moved["project"], moved["run_project"]) == ("Moved", LEFT)
    assert moved["value"] == LEFT
    graph = client.get("/api/assets/lineage", params={"asset_id": "model", "project": "Moved"}).json()
    assert {(node["type"], node["project"]) for node in graph["nodes"]} == {("artifact", "Moved"), ("run", LEFT)}
    assert shared.load_artifact("model")["project"] == "Moved"
    assert client.delete("/api/assets/model", params={"project": "Moved"}).status_code == 200
    assert right.metadata_store.load_artifact("model") and (right.artifacts_dir / "result.txt").is_file()
    assert left.metadata_store.load_artifact("model") is None and shared.load_artifact("model") is None
    assert (
        client.put("/api/experiments/eval/project", params=left_scope, json={"project_name": RIGHT}).status_code == 409
    )
    assert client.put("/api/experiments/eval/project", params=left_scope, json={"project_name": "Moved"}).is_success
    assert client.get("/api/experiments/eval", params=left_scope).status_code == 404
    moved = client.get("/api/experiments/eval", params={"project": "Moved"}).json()
    assert moved["description"] == moved["runs"][0]["project"] == LEFT
    assert moved["runs"][0]["metrics"]["quality"] == 1
    assert client.get("/api/experiments/eval", params=right_scope).json()["description"] == RIGHT
    assert client.post("/api/experiments/eval/runs", json={"run_id": "next"}).status_code == 409
    assert client.post("/api/experiments/eval/runs", params=right_scope, json={"run_id": "next"}).is_success
    assert [r["run_id"] for r in left.metadata_store.list_experiment_runs("eval")] == ["training"]


def test_missing_project_payload_does_not_read_or_overwrite_another_projects_legacy_file(workspace):
    from flowyml.utils.config import get_config

    client, left, right, _ = workspace
    (right.artifacts_dir / "result.txt").unlink()
    legacy = get_config().artifacts_dir / "result.txt"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("shared mirror of the left file")
    for action in ("/download", "/content"):
        assert client.get("/api/assets/model" + action, params={"project": RIGHT}).status_code == 404
        assert client.get("/api/assets/model" + action, params={"project": LEFT}).text == LEFT
    assert (
        client.post("/api/assets/model/upload", params={"project": RIGHT}, files={"file": ("x", b"new")}).status_code
        == 404
    )
    assert legacy.read_text() == "shared mirror of the left file"
    assert (left.artifacts_dir / "result.txt").read_text() == LEFT
    for selected in (left, right):
        stored = selected.metadata_store.load_artifact("model")
        selected.metadata_store.save_artifact("model", {**stored, "path": str(legacy)})
    assert client.post(
        "/api/assets/model/upload",
        params={"project": RIGHT},
        files={"file": ("keep.txt", b"private")},
    ).is_success
    assert client.get("/api/assets/model/content", params={"project": RIGHT}).content == b"private"
    assert (
        client.get("/api/assets/model/content", params={"project": LEFT}).text
        == legacy.read_text()
        == "shared mirror of the left file"
    )


def test_explicitly_unassigned_records_remain_unassigned_in_a_project_store(workspace):
    client, left, _, _ = workspace
    unassigned = {"project": ""}
    for path in ("/api/assets/model", "/api/experiments/eval", "/api/pipelines/training"):
        assert client.put(path + "/project", params={"project": RIGHT}, json={"project_name": ""}).is_success
        assert client.put(path + "/project", params=unassigned, json={"project_name": ""}).is_success
    moved = client.get("/api/assets/model", params=unassigned).json()
    assert moved["project"] is None and moved["run_project"] is None
    assert client.get("/api/experiments/eval", params=unassigned).json()["runs"][0]["project"] is None
    assert client.get("/api/pipelines/training/stats", params=unassigned).json()["last_run"]["project"] is None
    assert client.get("/api/assets/model", params={"project": RIGHT}).status_code == 404
    left.metadata_store.save_trace_event({"trace_id": "explicit", "event_id": "parent", "project": LEFT})
    left.metadata_store.save_trace_event(
        {"trace_id": "explicit", "event_id": "child", "parent_id": "parent", "project": ""},
    )
    assert client.get("/api/traces/explicit", params=unassigned).json()[0]["event_id"] == "child"
    assert client.get("/api/traces/explicit", params={"project": LEFT}).json()[0]["children"] == []


def test_gcs_discovery_uses_the_selected_runs_recorded_bucket_and_preserves_nested_outputs(workspace, monkeypatch):
    import sys
    from unittest.mock import Mock

    client, left, right, _ = workspace
    path = "/api/assets/discover-gcs"
    assert client.post(path, params={"run_id": "training"}).status_code == 409
    assert client.post(path, params={"run_id": "training", "project": RIGHT}).status_code == 422
    run = left.metadata_store.load_run("training")
    run.update(staging_bucket="gs://left-outputs/native/prefix", steps={"fit": {"outputs": ["model/v1.2"]}})
    left.metadata_store.save_run("training", run)
    prefix = "native/prefix/runs/training/artifacts/"
    fake_storage = Mock()
    bucket = fake_storage.Client.return_value.bucket.return_value
    bucket.list_blobs.return_value = [
        SimpleNamespace(
            name=prefix + "model/v1.2.meta.json",
            size=23,
            time_created=None,
            download_as_bytes=lambda: b'{"type":"Model","extension":".pkl"}',
        ),
        SimpleNamespace(name=prefix + "model/v1.2.pkl", size=42, time_created=None),
    ]
    monkeypatch.setitem(sys.modules, "google.cloud", SimpleNamespace(storage=fake_storage))
    result = client.post(path, params={"run_id": "training", "project": LEFT}).json()
    assert result["total_blobs"] == 2 and result["discovered"] == 1
    fake_storage.Client.return_value.bucket.assert_called_once_with("left-outputs")
    bucket.list_blobs.assert_called_once_with(prefix=prefix)
    (model,) = result["artifacts"]
    assert (model["name"], model["step"], model["project"], model["size_bytes"]) == ("model/v1.2", "fit", LEFT, 42)
    assert left.metadata_store.load_artifact(model["artifact_id"])
    assert right.metadata_store.load_artifact(model["artifact_id"]) is None
    assert client.post(path, params={"run_id": "training", "project": LEFT}).json()["discovered"] == 0


def test_trace_tree_totals_and_scoped_delete_include_tagged_and_inherited_events(workspace):
    client, _, _, shared = workspace
    total = client.get("/api/traces/stats").json()
    assert (total["total_traces"], total["total_events"], total["total_tokens"]) == (4, 7, 6)
    for project in (LEFT, RIGHT):
        (root,) = client.get("/api/traces/trace", params={"project": project}).json()
        assert root["project"] == project and root["children"][0]["name"] == project + " child"
    (left,) = client.get("/api/traces/shared-trace", params={"project": LEFT}).json()
    assert left["children"][0]["project"] == LEFT
    assert (
        client.post(
            "/api/traces/",
            json={
                "event_id": "root",
                "trace_id": "different",
                "name": "misplaced",
                "event_type": "llm",
                "project": LEFT,
            },
        ).status_code
        == 409
    )
    assert client.get("/api/traces/different", params={"project": LEFT}).status_code == 404
    assert client.delete("/api/traces/shared-trace").status_code == 409
    assert client.delete("/api/traces/shared-trace", params={"project": LEFT}).json()["events_deleted"] == 2
    assert [event["event_id"] for event in shared.get_trace("shared-trace")] == ["spare-b"]
    assert client.delete("/api/traces/trace", params={"project": RIGHT}).json()["events_deleted"] == 2
    assert client.get("/api/traces/trace").json()[0]["project"] == LEFT


def test_created_resources_are_isolated_and_bulk_pipeline_move_cannot_merge_independent_runs(workspace):
    client, left, right, _ = workspace
    for project in (LEFT, RIGHT):
        assert client.post(
            "/api/experiments/",
            json={"experiment_id": "new", "name": project, "project": project},
        ).is_success
        assert client.post(
            "/api/assets/",
            json={
                "artifact_id": "new",
                "name": project,
                "type": "Model",
                "run_id": "training",
                "step": "fit",
                "project": project,
            },
        ).is_success
        assert client.post(
            "/api/traces/",
            json={"event_id": "new", "trace_id": "new", "name": project, "event_type": "llm", "project": project},
        ).is_success
    for project in (left, right):
        scope = {"project": project.name}
        assert client.get("/api/experiments/new", params=scope).json()["name"] == project.name
        assert client.get("/api/assets/new", params=scope).json()["run_project"] == project.name
        assert client.get("/api/traces/new", params=scope).json()[0]["name"] == project.name
    assert client.put("/api/pipelines/training/project", json={"project_name": "merged"}).status_code == 409
    assert (
        client.put(
            "/api/pipelines/training/project",
            params={"project": LEFT},
            json={"project_name": RIGHT},
        ).status_code
        == 409
    )
    assert client.put(
        "/api/pipelines/training/project",
        params={"project": LEFT},
        json={"project_name": "Moved"},
    ).is_success
    assert client.get("/api/pipelines/training/runs", params={"project": LEFT}).json()["runs"] == []
    assert client.get("/api/pipelines/training/stats", params={"project": LEFT}).status_code == 404
    assert client.get("/api/pipelines/training/stats", params={"project": "Moved"}).json()["last_run"]["duration"] == 1
    assert len(client.get("/api/pipelines/training/runs", params={"project": RIGHT}).json()["runs"]) == 1


def test_worker_outputs_follow_the_owning_attempt_across_moves_and_races(workspace, monkeypatch):
    from uuid import uuid4

    client, left, right, shared = workspace
    left_run = left.metadata_store.load_run("training")
    left_run["run_file_id"] = uuid4().hex
    left.metadata_store.save_run("training", left_run)
    selectors = {"project": LEFT, "run_file_id": left_run["run_file_id"], "start_time": left_run["start_time"]}
    measurement = {"run_id": "training", "name": "live", "value": 7.5}
    assert client.post("/api/metrics/", json=measurement).status_code == 409
    assert client.post("/api/metrics/", params={"project": "absent"}, json=measurement).status_code == 404
    assert client.post("/api/metrics/", params=selectors, json=measurement).is_success
    assert [r["value"] for r in left.metadata_store.get_metrics("training", "live")] == [7.5]
    assert not right.metadata_store.get_metrics("training", "live")
    assert not shared.get_metrics("training", "live")
    artifact = {"artifact_id": "published", "type": "Text", "run_id": "training", "step": "fit", "name": "report"}
    assert client.post("/api/assets/", json=artifact).status_code == 409
    assert client.post("/api/assets/", params=selectors, json=artifact).is_success
    assert not right.metadata_store.load_artifact("published") and not shared.load_artifact("published")
    scope = {**selectors, "run_id": "training"}

    def publish(content):
        return client.post("/api/assets/published/upload", params=scope, files={"file": ("model.txt", content)})

    stale = {**selectors, "run_file_id": uuid4().hex}
    assert client.post("/api/metrics/", params=stale, json=measurement).status_code == 409
    assert client.post("/api/assets/", params=stale, json=artifact).status_code == 409
    old = Path(publish(b"original").json()["path"])
    newest = Path(publish(b"new").json()["path"])
    assert old != newest and old.parent.name == "published" and old.parents[2].name == "p-" + quote(LEFT, safe="")
    detail = "/api/assets/published/download"
    assert client.get(detail, params={"project": LEFT, "version": old.parents[3].name}).content == b"original"
    assert client.get(detail, params={"project": LEFT}).content == b"new"
    assert client.post(
        "/api/assets/published/upload",
        params={"project": LEFT},
        files={"file": ("x.txt", b"dashboard")},
    ).is_success
    assert client.get(detail, params={"project": LEFT, "version": newest.parents[3].name}).content == b"new"
    assert (
        client.delete("/api/assets/published", params={"project": LEFT, "version": old.parents[3].name}).status_code
        == 409
    )
    assert client.get(detail, params={"project": RIGHT, "version": old.parents[3].name}).status_code == 404
    assert client.get(detail, params={"project": LEFT, "version": uuid4().hex}).status_code == 404

    moved = "New owner"
    assert client.put(
        "/api/pipelines/training/project",
        params={"project": LEFT},
        json={"project_name": moved},
    ).is_success
    assert client.post("/api/metrics/", params=selectors, json=measurement).is_success
    assert client.post("/api/assets/", params=selectors, json=artifact).is_success
    assert publish(b"moved output").is_success
    assert client.get(detail, params={"project": LEFT}).status_code == 404
    assert client.get(detail, params={"project": moved}).content == b"moved output"

    original_write = assets._save_file_sync

    def replace_inflight_run(src, target):
        original_write(src, target)
        current = left.metadata_store.load_run("training")
        left.metadata_store.save_run(
            "training",
            {**current, "run_file_id": uuid4().hex, "start_time": "2026-02-01T10:00:00Z"},
        )

    monkeypatch.setattr(assets, "_save_file_sync", replace_inflight_run)
    upload_root = left.artifacts_dir / ".uploads"
    before = set(upload_root.iterdir())
    assert publish(b"superseded").status_code == 409
    assert set(upload_root.iterdir()) == before
    assert client.get(detail, params={"project": moved}).content == b"moved output"
    assert client.post("/api/metrics/", params=selectors, json=measurement).status_code == 409
    pointer = left.metadata_store.load_artifact("published")["path"]
    assert client.delete(
        "/api/assets/published",
        params={"project": moved, "version": Path(pointer).parents[3].name},
    ).is_success
    assert client.get(detail, params={"project": moved}).status_code == 404
