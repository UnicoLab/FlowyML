"""The same run ID in two projects must never redirect data or actions between them."""

import json
from urllib.parse import quote

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml import ProjectManager, RunSyncError, sync_run
from flowyml.cli.main import cli
from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend import cloud_sync, dependencies
from flowyml.ui.backend.cloud_providers import CloudRunInfo
from flowyml.ui.backend.routers import runs, websocket
from flowyml.utils import config
from tests.test_run_metric_history import db_url as db_url

RUN = "fit #? & 4"
ALPHA = "alpha ? #"
BETA = "beta β"
PATH = "/api/runs/" + quote(RUN, safe="")


@pytest.fixture
def projects(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FLOWYML_DATABASE_URL", raising=False)
    monkeypatch.setattr(config, "_global_config", config.FlowymlConfig(flowyml_home=tmp_path))
    monkeypatch.setattr(dependencies, "_store", None)
    pm = ProjectManager()
    owners = {}
    for i, project in enumerate([ALPHA, BETA], start=1):
        store = pm.create_project(project).metadata_store
        owners[project] = store
        store.save_run(
            RUN,
            {
                "status": "running",
                "pipeline_name": "fit",
                "start_time": f"2026-03-04T10:00:0{i}Z",
                "steps": {"train": {"status": "running"}},
                "parameters": {"model": project},
            },
        )
        store.save_metric(RUN, "accuracy", 0.1 * i, step=1)
        store.save_artifact("model-id", {"artifact_id": "model-id", "run_id": RUN, "name": project})
    app = FastAPI()
    app.include_router(runs.router, prefix="/api/runs")
    app.include_router(websocket.router)
    with TestClient(app) as client:
        yield client, owners


def test_scoped_run_detail_controls_and_history(projects):
    client, owners = projects
    rows = client.get("/api/runs/").json()["runs"]
    assert [(row["run_id"], row["project"]) for row in rows] == [(RUN, BETA), (RUN, ALPHA)]
    assert all(not any(key.startswith("_") for key in row) for row in rows)
    for project, accuracy in ((ALPHA, 0.1), (BETA, 0.2)):
        scope = {"project": project}
        detail = client.get(PATH, params=scope).json()
        assert detail["parameters"]["model"] == project and detail["project"] == project
        assert client.get(PATH + "/metrics", params=scope).json()["metrics"][0]["value"] == accuracy
        assert client.get(PATH + "/training-history", params=scope).json()["training_history"]["train_accuracy"] == [
            accuracy,
        ]
        assert client.get(PATH + "/artifacts", params=scope).json()["artifacts"][0]["run_project"] == project
        assert client.get(PATH + "/status", params=scope).json()["status"] == "running"
    for suffix in (
        "",
        "/artifacts",
        "/metrics",
        "/training-history",
        "/cloud-status",
        "/dead-steps",
        "/status",
        "/logs",
        "/logs/tail",
        "/logs/stream",
    ):
        ambiguous = client.get(PATH + suffix)
        assert ambiguous.status_code == 409 and ambiguous.json()["detail"]["projects"] == [ALPHA, BETA]
        assert client.get(PATH + suffix, params={"project": "absent"}).status_code == 404
    assert client.post(PATH + "/stop").status_code == 409
    assert client.put(PATH + "/project", params={"project": ALPHA}, json={"project_name": BETA}).status_code == 409
    assert client.post(PATH + "/stop", params={"project": BETA}).status_code == 200
    assert [s.get_run_status(RUN) for s in owners.values()] == ["running", "stopping"]


def test_worker_identity_and_websocket_delivery(projects):
    client, owners = projects
    log = PATH + "/steps/train/logs"
    beat = PATH + "/steps/train/heartbeat"
    assert client.post(log, json={"content": "ambiguous"}).status_code == 409
    assert client.post(beat, json={"step_name": "train"}).status_code == 409
    times = {p: s.load_run(RUN)["start_time"] for p, s in owners.items()}
    for project, store in owners.items():
        assert client.post(
            beat,
            json={"step_name": "train", "run_start_time": times[project], "metrics": {"model": project}},
        ).json() == {"action": "continue"}
        assert store.get_step_heartbeats(RUN, times[project])["train"][1] == {"model": project}
    wrong = {"content": "stale", "run_start_time": times[ALPHA]}
    assert client.post(log, params={"project": BETA}, json=wrong).json()["status"] == "superseded"
    ws_url = "/ws/runs/" + quote(RUN, safe="") + "/logs?project="
    with client.websocket_connect(ws_url + quote(ALPHA)) as a, client.websocket_connect(ws_url + quote(BETA)) as b:
        for project in owners:
            assert (
                client.post(log, params={"project": project}, json={"content": project}).json()["status"] == "success"
            )
        assert a.receive_json()["content"] == ALPHA
        assert b.receive_json()["content"] == BETA
        for connection in (a, b):
            connection.send_text("ping")
            assert connection.receive_text() == "pong"
    for project in owners:
        other = BETA if project == ALPHA else ALPHA
        output = client.get(PATH + "/logs/tail", params={"project": project, "step": "train"}).json()["logs"]
        assert project in output and other not in output and "stale" not in output


def test_cli_selects_the_same_project_for_list_inspect_export_logs_and_stop(projects, tmp_path):
    client, owners = projects
    cli_run = CliRunner()

    def invoke(*args):
        return cli_run.invoke(cli, args)

    rows = json.loads(invoke("runs", "list", "--format", "json").stdout)
    assert {row["project"] for row in rows if row["run_id"] == RUN} == {ALPHA, BETA}
    export = tmp_path / "report.json"
    export.write_text("existing report")
    for args in (
        ("runs", "inspect", RUN),
        ("runs", "export", RUN, "-o", str(export)),
        ("runs", "stop", RUN),
        ("logs", RUN),
        ("sync", RUN),
    ):
        result = invoke(*args)
        assert result.exit_code == 1 and "--project" in result.stderr
    assert export.read_text() == "existing report"
    inspect = invoke("runs", "inspect", RUN, "--format", "json", "--project", BETA)
    assert json.loads(inspect.stdout)["artifacts"][0]["name"] == BETA
    assert invoke("runs", "export", RUN, "-o", str(export), "--project", ALPHA).exit_code == 0
    assert json.loads(export.read_text())["metric_history"][0]["value"] == 0.1
    for project in owners:
        client.post(PATH + "/steps/train/logs", params={"project": project}, json={"content": project})
    logs = invoke("logs", RUN, "--step", "train", "--project", ALPHA)
    assert logs.exit_code == 0 and ALPHA in logs.stdout and BETA not in logs.stdout
    assert invoke("runs", "stop", RUN, "--project", BETA).exit_code == 0
    assert owners[ALPHA].get_run_status(RUN) == "running"


def test_sdk_and_cli_only_contact_selected_remote_job(projects, monkeypatch):
    _, owners = projects
    for name, store in owners.items():
        store.save_run(RUN, {**store.load_run(RUN), "platform": "azure_ml", "remote_job_id": name})
    called = []

    class Provider:
        def get_run_status(self, job):
            called.append(job)
            return CloudRunInfo("Completed", "completed")

        def discover_artifacts(self, *args):
            return []

    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: Provider())
    with pytest.raises(RunSyncError, match="multiple projects"):
        sync_run(RUN)
    assert not called
    result = sync_run(RUN, project=ALPHA, wait=True)
    assert result["project"] == ALPHA and result["cloud_sync_complete"]
    assert not any(key.startswith("_") for key in result)
    assert owners[BETA].get_run_status(RUN) == "running"
    response = CliRunner().invoke(cli, ["sync", RUN, "--project", BETA, "--wait"])
    assert response.exit_code == 0 and called == [ALPHA, BETA]


def test_empty_project_is_an_explicit_unassigned_selection(projects):
    client, _ = projects
    dependencies.get_store().save_run(RUN, {"status": "completed", "pipeline_name": "unassigned"})
    detail = client.get(PATH, params={"project": ""})
    assert detail.status_code == 200 and detail.json()["pipeline_name"] == "unassigned"
    assert client.get(PATH).json()["detail"]["projects"] == [None, ALPHA, BETA]
    result = CliRunner().invoke(cli, ["runs", "list", "--project", "", "--format", "json"])
    assert [run["pipeline_name"] for run in json.loads(result.stdout)] == ["unassigned"]


def test_http_progress_routes_to_its_project_and_cannot_retag_a_shared_row(projects):
    client, owners = projects
    row = owners[BETA].load_run(RUN)
    body = {
        "run_id": RUN,
        "pipeline_name": "fit",
        "status": "completed",
        "project": BETA,
        "start_time": row["start_time"],
        "match_attempt": True,
    }
    assert client.post("/api/runs/", json=body).json()["saved"]
    assert owners[ALPHA].get_run_status(RUN) == "running" and owners[BETA].get_run_status(RUN) == "completed"
    assert not client.post("/api/runs/", json={**body, "project": ALPHA}).json()["saved"]
    assert client.post("/api/runs/", params={"project": ALPHA}, json=body).status_code == 422
    shared = {"run_id": "server-only", "pipeline_name": "fit", "project": "team-one"}
    assert client.post("/api/runs/", json=shared).status_code == 200
    assert client.post("/api/runs/", json={**shared, "project": "team-two"}).status_code == 409
    assert dependencies.get_store().load_run("server-only")["project"] == "team-one"


def test_moved_worker_follows_its_attempt_and_preserves_a_new_unassigned_owner(projects):
    client, owners = projects
    original = {**owners[ALPHA].load_run(RUN), "run_file_id": "alpha-execution", "project": ALPHA}
    owners[ALPHA].save_run(RUN, original)
    shared = dependencies.get_store()
    shared.save_run(RUN, original)
    scope = {"project": ALPHA}
    identity = {"run_start_time": original["start_time"], "run_file_id": original["run_file_id"]}
    assert client.put(PATH + "/project", params=scope, json={"project_name": ""}).status_code == 200
    assert client.get(PATH, params=scope).status_code == 404
    assert client.get(PATH, params={"project": ""}).json()["project"] is None
    assert [s.load_run(RUN)["project"] for s in (owners[ALPHA], shared)] == ["", ""]
    assert {row["project"] for row in client.get("/api/runs/").json()["runs"]} == {None, BETA}

    for project, expected_action in ((ALPHA, "continue"), (BETA, "stop")):
        beat = client.post(
            PATH + "/steps/train/heartbeat",
            params={"project": project},
            json={"step_name": "train", **identity},
        )
        assert beat.json() == {"action": expected_action}
    assert (
        client.get(
            PATH + "/status",
            params={**scope, "start_time": original["start_time"], "run_file_id": original["run_file_id"]},
        ).json()["status"]
        == "running"
    )
    assert (
        client.post(PATH + "/steps/train/logs", params=scope, json={"content": "after move", **identity}).json()[
            "status"
        ]
        == "success"
    )
    assert "after move" in client.get(PATH + "/logs/tail", params={"project": "", "step": "train"}).json()["logs"]
    assert "after move" not in client.get(PATH + "/logs/tail", params={"project": BETA, "step": "train"}).json()["logs"]
    body = {
        **original,
        "run_id": RUN,
        "metadata": {"run_file_id": original["run_file_id"]},
        "status": "completed",
        "match_attempt": True,
    }
    assert client.post("/api/runs/", params=scope, json=body).json()["saved"]
    detail = client.get(PATH, params={"project": ""}).json()
    assert detail["status"] == "completed" and detail["project"] is None
    assert not any(key.startswith("_") for key in detail)
    # A local worker has no HTTP resolver. It must preserve the dashboard assignment as well.
    assert owners[ALPHA].save_run_for_attempt(RUN, {**original, "status": "completed"})
    assert owners[ALPHA].load_run(RUN)["project"] == ""


def test_competing_project_moves_cannot_hide_a_distinct_run(projects):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, owners = projects
    ready = Barrier(2)

    def move(owner):
        ready.wait(timeout=10)
        return owner, client.put(
            PATH + "/project",
            params={"project": owner},
            json={"project_name": "destination"},
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        result = dict(pool.map(move, owners))
    assert sorted(result.values()) == [200, 409]
    winner = next(owner for owner, code in result.items() if code == 200)
    loser = next(owner for owner, code in result.items() if code == 409)
    assert client.get(PATH, params={"project": "destination"}).json()["parameters"]["model"] == winner
    assert client.get(PATH, params={"project": loser}).json()["parameters"]["model"] == loser


def test_experiment_cli_compares_scoped_observations_and_lists_sql_experiments(projects):
    _, owners = projects
    runner = CliRunner()
    for owner, store in owners.items():
        store.save_experiment("exp", f"experiment {owner}")
        store.log_experiment_run("exp", RUN)
    command = ["experiment", "compare", RUN, RUN]
    assert "--project" in runner.invoke(cli, command).stderr
    result = runner.invoke(cli, [*command, "--project", ALPHA, "--project", BETA])
    assert result.exit_code == 0 and "0.1000" in result.stdout and "0.2000" in result.stdout
    assert "Run Comparison" in result.stdout and "Duration" in result.stdout
    assert runner.invoke(cli, ["experiment", "compare", "missing"]).exit_code == 1
    listing = runner.invoke(cli, ["experiment", "list", "--project", BETA, "--pipeline", "fit"])
    assert listing.exit_code == 0 and f"experiment {BETA}" in listing.stdout and ALPHA not in listing.stdout


def test_atomic_owner_and_attempt_guards(db_url):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from flowyml.storage.sql import RunProjectConflictError

    store = SQLMetadataStore(db_url=db_url)
    ready = Barrier(2)

    def claim(owner):
        ready.wait(timeout=10)
        metadata = {"start_time": "same-instant", "run_file_id": owner, "project": owner, "status": "running"}
        try:
            return store.save_project_run("same", metadata, project=owner, store_project=None)
        except RunProjectConflictError:
            return False

    try:
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(claim, ("one", "two"))) == [False, True]
        actual = store.load_run("same")
        store.update_run_project("same", "moved")
        assert store.save_run_for_attempt("same", actual)
        updated = store.load_run("same")
        assert updated["project"] == "moved"
        store.save_run("same", {**updated, "run_file_id": "retry"})
        assert store.get_run_status("same", start_time="same-instant", run_file_id=actual["run_file_id"]) is None
        assert store.get_run_status("same", start_time="same-instant", run_file_id="retry") == "running"
        assert not store.save_run_for_attempt("same", actual)
        assert (
            store.record_step_heartbeat("same", "fit", {}, "same-instant", run_file_id=actual["run_file_id"]) == "stop"
        )
        assert not store.get_step_heartbeats("same", "same-instant")
        assert "_previous_run_projects" not in store.load_run("same")
    finally:
        store.engine.dispose()


def test_replaced_worker_cannot_write_into_an_older_shared_mirror(projects):
    client, owners = projects
    original = {**owners[ALPHA].load_run(RUN), "run_file_id": "old-token", "project": ALPHA}
    mirror = dependencies.get_store()
    mirror.save_run(RUN, original)
    owners[ALPHA].save_run(RUN, {**original, "run_file_id": "replacement"})
    identity = {"run_start_time": original["start_time"], "run_file_id": original["run_file_id"]}
    scope = {"project": ALPHA}
    result = client.post(PATH + "/steps/train/logs", params=scope, json={"content": "stale", **identity})
    assert result.json()["status"] == "superseded"
    result = client.post(PATH + "/steps/train/heartbeat", params=scope, json={"step_name": "train", **identity})
    assert result.json()["action"] == "stop"
    assert not mirror.get_step_heartbeats(RUN, original["start_time"])


def test_sdk_dashboard_links_keep_run_and_project_escaped(monkeypatch):
    from urllib.parse import parse_qs, unquote, urlsplit

    from flowyml.ui import utils

    monkeypatch.setattr(utils, "get_ui_url", lambda *args: "http://localhost:8080")
    for owner in (None, "", ALPHA):
        parts = urlsplit(utils.get_run_url(RUN, project=owner))
        assert unquote(parts.path) == "/runs/" + RUN and not parts.fragment
        assert parse_qs(parts.query, keep_blank_values=True) == ({} if owner is None else {"project": [owner]})


def test_bulk_move_checks_all_destinations_and_transfers_physical_mirrors(db_url, tmp_path):
    from uuid import uuid4

    from sqlalchemy.engine import make_url

    from flowyml.storage.run_stores import move_project_runs
    from flowyml.storage.sql import RunProjectConflictError

    primary = SQLMetadataStore(db_url=db_url)
    schema = None
    if primary.engine.dialect.name == "postgresql":
        schema = "project_mirror_" + uuid4().hex
        with primary.engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
        mirror = SQLMetadataStore(db_url=make_url(db_url).update_query_dict({"options": f"-csearch_path={schema}"}))
    else:
        mirror = SQLMetadataStore(db_path=tmp_path / "mirror.db")
    stores = [(None, primary), ("source", mirror)]
    try:
        row = {"project": "source", "status": "running", "run_file_id": "original", "start_time": "start"}
        primary.save_run("one", row)
        mirror.save_run("one", row)
        with pytest.raises(RunProjectConflictError):
            move_project_runs(stores, [("one", "source", "other"), ("one", "independent", "other")])
        assert all(store.load_run("one")["project"] == "source" for _, store in stores)
        move_project_runs(stores, [("one", "source", "other")])
        assert all(store.load_run("one")["project"] == "other" for _, store in stores)
    finally:
        mirror.engine.dispose()
        if schema:
            with primary.engine.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        primary.engine.dispose()


def test_bound_remote_sdk_keeps_experiment_links_and_reads_in_its_project(projects):
    from flowyml.storage.remote import RemoteMetadataStore
    from flowyml.ui.backend.routers import experiments, pipelines, stats

    client, stores = projects
    for module in (experiments, pipelines, stats):
        client.app.include_router(module.router, prefix="/api/" + module.__name__.rsplit(".", 1)[1])
    eid = "experiment #? β"
    for project in stores:
        sdk = RemoteMetadataStore("http://testserver/api", project=project)
        sdk._session = client
        sdk.save_experiment(eid, "training " + project)
        sdk.log_experiment_run(eid, RUN, parameters={"model": project})
    for project in stores:
        sdk = RemoteMetadataStore("http://testserver/api", project=project)
        sdk._session = client
        assert [e["name"] for e in sdk.list_experiments()] == ["training " + project]
        experiment = sdk.get_experiment(eid)
        assert experiment["runs"][0]["parameters"] == {"model": project}
        assert sdk.get_statistics()["total_runs"] == 1
        assert sdk.list_pipelines() == ["fit"]


def test_native_submission_cannot_reclaim_a_moved_run_id(projects):
    from unittest.mock import Mock
    from flowyml import Pipeline
    from flowyml.storage.sql import RunProjectConflictError

    client, stores = projects
    sdk = Pipeline("fit", project_name=ALPHA, stack="local", enable_experiment_tracking=False)
    assert (
        client.put(PATH + "/project", params={"project": ALPHA}, json={"project_name": "destination"}).status_code
        == 200
    )
    orchestrator = Mock()
    with pytest.raises(RunProjectConflictError, match="another project"):
        sdk.run(run_id=RUN, orchestrator=orchestrator, auto_start_ui=False)
    orchestrator.run_pipeline.assert_not_called()
    original = stores[ALPHA].load_run(RUN)
    with pytest.raises(RunProjectConflictError):
        stores[ALPHA].save_run(RUN, {**original, "run_file_id": "late-registration", "project": ALPHA})
    assert stores[ALPHA].load_run(RUN) == original
