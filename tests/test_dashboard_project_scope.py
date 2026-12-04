"""Project-scoped dashboard queries across shared and project-owned metadata."""

from types import SimpleNamespace
from urllib.parse import quote

import pytest
from flowyml.core.project import ProjectManager
from flowyml.utils.config import FlowymlConfig
from flowyml.storage.run_stores import remember_run_store
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend import dependencies
from flowyml.ui.backend.routers import assets, experiments, pipelines, projects, runs, stats

ALPHA = "Alpha #1? & β"
BETA = "Beta +?"
SHARED_PIPELINE = "Training #1?"


def populate(shared, alpha, beta):
    for store, run_id, project, day, status, duration in [
        (alpha, "alpha-local", None, 1, "completed", 2),
        (shared, "alpha-shared", ALPHA, 2, "failed", 8),
        (beta, "beta-local", None, 3, "completed", 4),
        (shared, "beta-shared", BETA, 4, "completed", 6),
        (alpha, "moved-to-beta", BETA, 5, "completed", 10),
    ]:
        store.save_run(
            run_id,
            {
                "project": project,
                "pipeline_name": SHARED_PIPELINE,
                "status": status,
                "duration": duration,
                "start_time": f"2026-01-0{day}T08:00:00Z",
            },
        )
    for store, asset_id, run_id, project, day in [
        (alpha, "alpha-model", "alpha-local", None, 1),
        (shared, "alpha-dataset", "alpha-shared", None, 3),
        (beta, "beta-local-model", "beta-local", None, 2),
        (shared, "beta-explicit", "alpha-shared", BETA, 4),
        (alpha, "moved-asset", "moved-to-beta", None, 5),
    ]:
        store.save_artifact(
            asset_id,
            {
                "artifact_id": asset_id,
                "name": asset_id,
                "run_id": run_id,
                "project": project,
                "type": "Model",
                "size_bytes": day,
                "created_at": f"2026-01-0{day}T08:00:00Z",
            },
        )
    for store, name, rid in [(alpha, "Alpha experiment", "alpha-local"), (beta, "Beta experiment", "beta-local")]:
        eid = name + " #?"
        store.save_experiment(eid, name)
        store.log_experiment_run(eid, rid, metrics={"score": 7})


@pytest.fixture
def api(tmp_path, monkeypatch):
    config = FlowymlConfig(
        flowyml_home=tmp_path,
        metadata_db=tmp_path / "global.db",
        projects_dir=tmp_path / "projects",
        runs_dir=tmp_path / "runs",
    )
    monkeypatch.setattr("flowyml.utils.config._global_config", config)
    monkeypatch.setattr(
        "flowyml.plugins.stack_config.get_stack_manager",
        lambda: SimpleNamespace(list_stacks=lambda: []),
    )
    monkeypatch.delenv("FLOWYML_DATABASE_URL", raising=False)
    monkeypatch.setattr(dependencies, "_store", None)
    manager = ProjectManager()
    alpha = manager.create_project(ALPHA)
    beta = manager.create_project(BETA)
    populate(dependencies.get_store(), alpha.metadata_store, beta.metadata_store)
    assert (config.projects_dir / ALPHA / "metadata.db").is_file()
    assert (config.projects_dir / BETA / "metadata.db").is_file()
    app = FastAPI()
    for name in [assets, experiments, pipelines, projects, runs, stats]:
        app.include_router(name.router, prefix="/api/" + name.__name__.rsplit(".", 1)[-1])
    return TestClient(app)


@pytest.mark.parametrize(
    "project,run_ids,asset_ids,completed,avg",
    [
        (ALPHA, {"alpha-local", "alpha-shared"}, {"alpha-model", "alpha-dataset"}, 1, 2),
        (
            BETA,
            {"beta-local", "beta-shared", "moved-to-beta"},
            {"beta-local-model", "beta-explicit", "moved-asset"},
            3,
            20 / 3,
        ),
        (
            None,
            {"alpha-local", "alpha-shared", "beta-local", "beta-shared", "moved-to-beta"},
            {"alpha-model", "alpha-dataset", "beta-local-model", "beta-explicit", "moved-asset"},
            4,
            5.5,
        ),
    ],
)
def test_scoped_counts_and_ownership(api, project, run_ids, asset_ids, completed, avg):
    params = {"project": project} if project else {}

    def get(path, **filters):
        response = api.get("/api/" + path, params={**params, **filters})
        response.raise_for_status()
        return response.json()

    totals = get("stats/")
    assert (totals["runs"], totals["artifacts"], totals["completed_runs"]) == (len(run_ids), len(asset_ids), completed)
    assert totals["avg_duration"] == pytest.approx(avg)
    assert totals["total_experiments"] == (1 if project else 2)
    assert {r["run_id"] for r in get("runs/")["runs"]} == run_ids
    assert {a["artifact_id"] for a in get("assets/")["assets"]} == asset_ids
    assert get("assets/stats")["total_assets"] == len(asset_ids)
    assert get("assets/search", q="Model")["total"] == len(asset_ids)
    assert get("assets/", limit=1)["assets"][0]["artifact_id"] == (
        "alpha-dataset" if project == ALPHA else "moved-asset"
    )
    groups = get("pipelines/")["pipelines"]
    assert totals["pipelines"] == len(groups) == (1 if project else 2)
    assert sum(group["run_count"] for group in groups) == len(run_ids)
    assert {r["run_id"] for r in get("runs/", pipeline_name=SHARED_PIPELINE)["runs"]} == run_ids


def test_named_project_and_experiment_detail(api):
    for project, prefix, ids in (
        (ALPHA, "Alpha", {"alpha-local", "alpha-shared"}),
        (BETA, "Beta", {"beta-local", "beta-shared", "moved-to-beta"}),
    ):
        path = "/api/projects/" + quote(project, safe="")
        assert api.get(path).json()["stats"]["runs"] == len(ids)
        assert {r["run_id"] for r in api.get(path + "/runs").json()} == ids
        eid = prefix + " experiment #?"
        detail_path = "/api/experiments/" + quote(eid, safe="")
        detail = api.get(detail_path, params={"project": project}).json()
        assert detail["project"] == project
        assert [(r["run_id"], r["status"], r["metrics"]["score"]) for r in detail["runs"]] == [
            (prefix.lower() + "-local", "completed", 7),
        ]
        assert api.get(detail_path, params={"project": BETA if project == ALPHA else ALPHA}).status_code == 404


def test_reassignments_apply_only_to_the_chosen_records(api):
    for eid, project in (("x #?", ALPHA), ("y", BETA)):
        assert api.post(
            "/api/experiments/",
            json={"experiment_id": eid, "name": "same label", "project": project},
        ).is_success
    assert api.get("/api/experiments/x%20%23%3F").json()["project"] == ALPHA
    assert api.get("/api/experiments/y").json()["project"] == BETA
    assert api.put("/api/assets/alpha-model/project", json={"project_name": BETA}).is_success
    assert api.get("/api/assets/alpha-model").json()["project"] == BETA
    assert api.get("/api/assets/stats", params={"project": ALPHA}).json()["total_assets"] == 1
    path = "/api/pipelines/" + quote(SHARED_PIPELINE, safe="") + "/project"
    assert api.put(path, json={"project_name": "Only Alpha moved", "source_project": ALPHA}).is_success
    assert api.get("/api/stats/", params={"project": BETA}).json()["runs"] == 3
    assert api.get("/api/stats/", params={"project": "Only Alpha moved"}).json()["runs"] == 2


def test_discover_custom_store_and_limit_after_ownership(api, tmp_path):
    store = SQLMetadataStore(db_path=tmp_path / "custom store ? &.db")
    remember_run_store(store)
    owner = "SDK #? &"
    store.save_run("custom", {"project": owner, "pipeline_name": "one", "status": "completed"})
    # Older metadata may omit the ID from the JSON body.
    store.save_artifact("target", {"name": "older", "run_id": "custom", "created_at": "2020-01-01"})
    for n in range(24):
        store.save_artifact(f"other-{n}", {"name": "newer", "project": BETA, "created_at": "2022-01-01"})
    assert owner in {p["name"] for p in api.get("/api/projects/").json()["projects"]}
    detail = api.get("/api/projects/" + quote(owner, safe="")).json()
    assert detail["discovered"] and detail["stats"]["artifacts"] == 1
    selected = api.get("/api/assets/", params={"project": owner, "limit": 1}).json()["assets"]
    assert [(a["artifact_id"], a["project"]) for a in selected] == [("target", owner)]


def test_preexisting_truncated_database_keeps_its_runs(api):
    manager = ProjectManager()
    legacy = SQLMetadataStore(db_path=manager.projects_dir / ALPHA.partition("?")[0])
    legacy.save_run("older-run", {"pipeline_name": "legacy", "status": "completed"})
    assert "older-run" in {r["run_id"] for r in api.get("/api/runs/", params={"project": ALPHA}).json()["runs"]}
    # Two legacy names can share the same truncated file. Unlabelled history
    # remains accessible from All Projects without assigning it to either one.
    manager.create_project(ALPHA.partition("?")[0] + "?different")
    assert "older-run" not in {r["run_id"] for r in api.get("/api/runs/", params={"project": ALPHA}).json()["runs"]}
    assert "older-run" in {r["run_id"] for r in api.get("/api/runs/").json()["runs"]}


def test_project_metric_history_preserves_independent_observations(api, tmp_path):
    import json
    from sqlalchemy import insert

    primary = dependencies.get_store()
    local = ProjectManager().get_project(ALPHA).metadata_store
    custom = SQLMetadataStore(db_path=tmp_path / "custom-metrics.db")
    remember_run_store(custom)
    fields = {"project": ALPHA, "model_name": "same values", "metrics": {"accuracy": 0.75}, "tags": {"region": "eu"}}
    # Two distinct mirrored observations plus an independent SDK write in each store.
    for event_id in ("first-sample", "next-sample"):
        for store in (primary, local):
            store.log_model_metrics(**fields, observation_id=event_id)
    for store in (primary, local, custom):
        store.log_model_metrics(**fields)
    path = "/api/projects/" + quote(ALPHA, safe="") + "/metrics"
    values = api.get(path, params={"model_name": "same values"}).json()["metrics"]
    assert len(values) == 5
    assert all(v["metric_value"] == 0.75 and "observation_id" not in v for v in values)

    # Legacy rows have only a second-resolution timestamp and no observation ID.
    # Pair two mirrored rows without discarding the additional local or custom sample.
    old = {
        "project": ALPHA,
        "model_name": "legacy",
        "metric_name": "accuracy",
        "metric_value": 0.75,
        "tags": json.dumps({"region": "eu"}),
        "created_at": "2020-01-01 00:01:02",
    }
    for store, count in ((primary, 2), (local, 3), (custom, 1)):
        with store.engine.begin() as conn:
            conn.execute(insert(store.model_metrics), [old] * count)
    assert len(api.get(path, params={"model_name": "legacy"}).json()["metrics"]) == 4


def test_pipeline_history_and_asset_lineage_respect_project(api):
    pipeline = "/api/pipelines/" + quote(SHARED_PIPELINE, safe="")
    assert len(api.get(pipeline + "/runs", params={"project": ALPHA}).json()["runs"]) == 2
    assert api.get(pipeline + "/stats", params={"project": BETA}).json()["total_runs"] == 3
    assert api.get("/api/pipelines/stats", params={"project": BETA}).json()["total_runs"] == 3
    graph = api.get("/api/assets/lineage", params={"project": BETA}).json()
    assert {node["id"] for node in graph["nodes"] if node["type"] == "artifact"} == {
        "moved-asset",
        "beta-local-model",
        "beta-explicit",
    }
    assert {node["id"] for node in graph["nodes"] if node["type"] == "run"} == {"moved-to-beta", "beta-local"}
    assert api.get("/api/assets/lineage", params={"asset_id": "alpha-model", "project": BETA}).status_code == 404
    assert api.get("/api/assets/lineage", params={"asset_id": "alpha-model"}).json()["metadata"]["total_runs"] == 1
