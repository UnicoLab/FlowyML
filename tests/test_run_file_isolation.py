"""Filesystem isolation across real SDK workers and independent project metadata stores."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from filelock import FileLock

from flowyml import Pipeline, step
from flowyml.storage.sql import SQLMetadataStore
from flowyml.tracking.runs import Run, snapshot_path
from flowyml.ui.backend import cloud_sync, dependencies
from flowyml.ui.backend.cloud_providers import AzureProvider, CloudRunInfo
from flowyml.ui.backend.log_events import read_events
from flowyml.ui.backend.run_logs import local_log_files, read_log_snapshot
from flowyml.utils.config import get_config, reset_config
from flowyml.utils.run_logs import public_run_record, run_files_directory, scope_run_files, step_log_path


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dependencies, "_store", None)
    monkeypatch.delenv("FLOWYML_DATABASE_URL", raising=False)
    reset_config()
    yield
    reset_config()


def pipeline(project, text, *, checkpoint=False, tracking=False):
    @step(outputs=["value"], register=False)
    def work():
        print(text)
        return text

    return Pipeline.from_steps(
        work,
        name="same-pipeline",
        project_name=project,
        stack="local",
        enable_cache=False,
        enable_checkpointing=checkpoint,
        enable_experiment_tracking=tracking,
    )


def test_local_workers_and_tracking_snapshots_follow_project_and_attempt(monkeypatch):
    calls = []

    def post(url, *, json, timeout):
        calls.append((urlsplit(url), json))
        raise requests.ConnectionError("dashboard is offline")

    monkeypatch.setattr(requests, "post", post)
    first, second = pipeline("red", "red-first", tracking=True), pipeline("blue", "blue-first", tracking=True)
    records = []
    for owner in (first, second, pipeline("red", "red-again", tracking=True)):
        result = owner.run(run_id="same#id", auto_start_ui=False)
        row = owner.metadata_store.load_run(result.run_id)
        assert not row.keys() & {"_run_file_scope", "_run_file_owner", "_allow_legacy_run_files"}
        records.append(scope_run_files(row, owner.metadata_store, allow_legacy=False))
    assert len({record["run_file_id"] for record in records}) == 3
    assert len({snapshot_path(record) for record in records}) == 3
    for run, text in zip(records, ("red-first", "blue-first", "red-again")):
        assert read_log_snapshot(run, "work").text.strip() == text
        assert local_log_files(run)["work"].read_text().strip() == text
        assert Run.load(run["run_id"], file_record=run).metadata.status in {"success", "completed"}
        snapshot = json.loads(snapshot_path(run).read_text())
        assert snapshot["project"] == run["project"] and snapshot["run_file_id"] == run["run_file_id"]
        messages = [(url, msg) for url, msg in calls if msg.get("run_file_id") == run["run_file_id"]]
        assert {url.path.rsplit("/", 1)[-1] for url, _ in messages} >= {"heartbeat", "logs"}
        assert all(
            "/same%23id/" in url.path
            and parse_qs(url.query)["project"] == [run["project"]]
            and msg["run_start_time"] == run["start_time"]
            for url, msg in messages
        )
    for project, latest in ((first, records[-1]), (second, records[1])):
        alias = json.loads((project.runs_dir / "same#id.json").read_text())
        assert alias["run_file_id"] == latest["run_file_id"]
    from flowyml.storage.run_stores import AmbiguousRunError

    with pytest.raises(AmbiguousRunError):
        Run.load("same#id")
    assert Run.load("same#id", project="red").file_record["run_file_id"] == records[-1]["run_file_id"]
    assert not (get_config().runs_dir / "same#id.json").exists()


def test_checkpoint_only_restores_its_own_project(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock())
    a, b = pipeline("red", "from red", checkpoint=True), pipeline("blue", "from blue", checkpoint=True)
    for owner, value in ((a, "from red"), (b, "from blue")):
        assert owner.run(run_id="shared", auto_start_ui=False).outputs["value"] == value
    for owner, value in ((a, "from red"), (b, "from blue")):
        restored = owner.rerun(run_id="shared", auto_start_ui=False)
        assert restored.outputs["value"] == value


def test_legacy_observations_require_unique_ownership_and_matching_attempt():
    root = get_config().runs_dir
    store_a, store_b = SQLMetadataStore("a.db"), SQLMetadataStore("b.db")
    row = {"run_id": "shared", "pipeline_name": "p", "start_time": "2026-03-01T10:00:00", "status": "running"}
    store_a.save_run("shared", row)
    legacy = step_log_path(root, "shared", "work", worker=True)
    legacy.parent.mkdir(parents=True)
    legacy.write_text("original\n")
    first = scope_run_files(store_a.load_run("shared"), store_a, allow_legacy=True)
    assert read_log_snapshot(first, "work").text == "original\n"
    store_b.save_run("shared", row)
    second = scope_run_files(store_b.load_run("shared"), store_b, allow_legacy=False)
    assert read_log_snapshot(second, "work").text == ""
    registered_first = scope_run_files(store_a.load_run("shared"), store_a, allow_legacy=False)
    assert read_log_snapshot(registered_first, "work").text == "original\n"
    newer = scope_run_files({**row, "start_time": "2026-03-02T10:00:00"}, store_a, allow_legacy=True)
    assert read_log_snapshot(newer, "work").text == ""
    assert public_run_record(first) == store_a.load_run("shared")


def test_azure_cache_event_history_and_sync_lock_are_scoped(monkeypatch):
    stores = [SQLMetadataStore("red.db"), SQLMetadataStore("blue.db")]
    runs = []
    for index, project in enumerate(("red", "blue")):
        store = stores[index]
        row = {
            "run_id": "same",
            "project": project,
            "pipeline_name": "train",
            "remote_job_id": "same-job",
            "remote_platform": "azure",
            "status": "running",
            "start_time": "2026-03-01T10:00:00",
        }
        store.save_run("same", row)
        run = scope_run_files(store.load_run("same"), store, allow_legacy=False)
        runs.append(run)
        provider = AzureProvider(run)

        def download(*, name, download_path, all, owner=project):
            (download_path / "manifest.json").write_text(json.dumps({"project": owner}))

        monkeypatch.setattr(provider, "_client", lambda job: SimpleNamespace(jobs=SimpleNamespace(download=download)))
        cached = provider._download(run, "same-job", "same-child")
        assert json.loads((cached / "manifest.json").read_text())["project"] == project
        assert read_events(run, "stdout", lambda *_args, name=project: [("event", 1, name)]) == project + "\n"

    assert run_files_directory(get_config().runs_dir, runs[0]) != run_files_directory(get_config().runs_dir, runs[1])
    provider = Mock()
    provider.get_run_status.return_value = CloudRunInfo("Running", "running")
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: provider)
    with FileLock(run_files_directory(get_config().runs_dir, runs[0]) / "cloud-sync.lock"):
        assert cloud_sync.sync_cloud_run(runs[0], stores[0])["cloud_sync_pending"] == "Sync in progress"
        assert "cloud_sync_pending" not in cloud_sync.sync_cloud_run(runs[1], stores[1], refresh=True)
    provider.get_run_status.assert_called_once_with("same-job")
    assert public_run_record(stores[1].load_run("same")) == stores[1].load_run("same")


def test_unassigned_custom_stores_keep_independent_current_snapshots(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock())
    a, b = pipeline(None, "A"), pipeline(None, "B")
    a.metadata_store = a.stack.metadata_store = SQLMetadataStore("a.db")
    b.metadata_store = b.stack.metadata_store = SQLMetadataStore("b.db")
    records = []
    for owner in (a, b):
        result = owner.run(run_id="same", auto_start_ui=False)
        row = scope_run_files(owner.metadata_store.load_run("same"), owner.metadata_store, allow_legacy=False)
        assert Run.load("same", file_record=row).file_record["run_file_id"] == result.run_file_id
        records.append(row)
    alias = get_config().runs_dir / "same.json"
    assert json.loads(alias.read_text())["run_file_id"] == records[0]["run_file_id"]
    for row, text in zip(records, ("A", "B")):
        assert read_log_snapshot(row, "work").text.strip() == text


def test_verified_pre_upgrade_snapshot_alias_advances_on_new_sdk_execution(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock())
    owner = pipeline("blue", "ready")
    old = {
        "run_id": "reused",
        "pipeline_name": "same-pipeline",
        "project": "blue",
        "status": "completed",
        "start_time": "2020-01-01T10:00:00",
    }
    owner.metadata_store.save_run("reused", old)
    alias = owner.runs_dir / "reused.json"
    alias.write_text(json.dumps({**old, "state": "completed"}))
    result = owner.run(run_id="reused", auto_start_ui=False)
    assert json.loads(alias.read_text())["run_file_id"] == result.run_file_id


def test_remote_worker_routes_run_metrics_and_artifacts_with_immutable_identity():
    from flowyml.core.executor import local_stop_scope
    from flowyml.storage.remote import RemoteArtifactStore, RemoteMetadataStore

    owner = RemoteMetadataStore("http://dashboard/api", project="fallback")
    owner._session = Mock()
    artifacts = RemoteArtifactStore("http://dashboard/api")
    artifacts._session = Mock()
    files = {"run_id": "shared#?", "run_file_id": "worker-attempt", "project": "team #?"}
    params = {"project": "team #?", "run_file_id": "worker-attempt", "start_time": "2026-03-01T10:00:00"}
    with local_stop_scope(owner, files["run_id"], params["start_time"], files=files):
        owner.save_metric(files["run_id"], "accuracy", 0.5)
        assert owner._session.post.call_args.kwargs["params"] == params
        owner.save_artifact("out#?", {"run_id": files["run_id"]})
        call = owner._session.post.call_args
        assert call.kwargs["params"] == params and call.kwargs["json"]["project"] == "team #?"
        owner.load_run(files["run_id"])
        assert owner._session.get.call_args.kwargs["params"] == {"project": "team #?"}
        artifacts.materialize(42, "out?", files["run_id"], "work")
        create, upload = artifacts._session.post.call_args_list
        assert create.kwargs["params"] == params and create.kwargs["json"]["project"] == params["project"]
        assert upload.kwargs["params"] == {**params, "run_id": files["run_id"]}
        assert "%23%3F" in upload.args[0]
    owner.save_run("unassigned", {"project": "", "status": "running"})
    call = owner._session.post.call_args
    assert call.kwargs["params"] == {"project": ""} and call.kwargs["json"]["project"] == ""


def test_new_http_asset_client_reloads_the_scoped_upload_uri(tmp_path):
    import pickle
    from urllib.parse import quote

    from flowyml.storage.remote import RemoteArtifactStore

    client = RemoteArtifactStore("http://dashboard/api", local_cache_dir=tmp_path / "cache")
    uploads = [(f"{index:032x}", name) for index, name in enumerate(("red space#?", "red space#?", "", "blue"), 1)]

    def get(url, *, params, stream=False):
        response = Mock(status_code=200)
        if stream:
            assert url.endswith("same%23asset/download")
            stored = (params["version"], params["project"])
            assert stored in uploads
            response.headers = {"content-disposition": 'attachment; filename="value.pkl"'}
            response.iter_content.return_value = [pickle.dumps(stored)]
        else:
            assert url.endswith("same%23asset")
            response.json.return_value = {"artifact_id": "same#asset"}
        return response

    client._session.get = get
    for version, project in uploads:
        label = "p-" + quote(project, safe="") if project else "u"
        uri = f"data/.uploads/{version}/{label}/same-run/same#asset/value.pkl"
        assert client.load(uri) == (version, project)
    assert len(list(client.local_cache.rglob("value.pkl"))) == len(uploads)
    with pytest.raises(ValueError, match="different project"):
        client.load(uri, project="red")


def test_relative_default_sqlite_url_follows_the_sdk_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWYML_DATABASE_URL", "sqlite:///local.db")
    for project in ("red", "blue"):
        directory = tmp_path / project
        directory.mkdir()
        monkeypatch.chdir(directory)
        store = dependencies.get_store()
        assert store.load_run("same") is None
        store.save_run("same", {"pipeline_name": project, "status": "running"})
    monkeypatch.chdir(tmp_path / "red")
    assert dependencies.get_store().load_run("same")["pipeline_name"] == "red"


def test_restoring_a_previous_managed_store_still_resolves_the_current_workspace(tmp_path, monkeypatch):
    previous = dependencies.get_store()
    with monkeypatch.context() as override:
        another = tmp_path / "another"
        another.mkdir()
        override.chdir(another)
        override.setattr(dependencies, "_store", None)
        assert dependencies.get_store() is not previous
    third = tmp_path / "third"
    third.mkdir()
    monkeypatch.chdir(third)
    current = dependencies.get_store()
    assert current.db_path.resolve() == (third / ".flowyml/metadata.db").resolve()


def test_pinned_remote_project_owns_the_same_checkpoints_as_an_explicit_project():
    from flowyml.core.checkpoint import PipelineCheckpoint
    from flowyml.storage.remote import RemoteMetadataStore
    from flowyml.utils.run_logs import checkpoint_root

    config = get_config()
    stores = [RemoteMetadataStore("http://dashboard/api", project=name) for name in ("red", "blue")]
    for store in stores:
        implicit = checkpoint_root(config, "same", store, None)
        explicit = checkpoint_root(config, "same", store, store.project)
        assert implicit == explicit
        check = PipelineCheckpoint("same", str(implicit))
        assert not check.exists()
        check.save_step_state("work", store.project)
    for store in stores:
        check = PipelineCheckpoint("same", str(checkpoint_root(config, "same", store, None)))
        assert check.load_step_state("work") == store.project


def test_http_workers_reload_both_projects_and_a_previous_upload_version():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from flowyml.core.executor import local_stop_scope
    from flowyml.core.project import ProjectManager
    from flowyml.storage.remote import RemoteArtifactStore, RemoteMetadataStore
    from flowyml.ui.backend.routers import assets, metrics

    app = FastAPI()
    app.include_router(assets.router, prefix="/api/assets")
    app.include_router(metrics.router, prefix="/api/metrics")
    manager = ProjectManager()
    owners = {name: manager.create_project(name).metadata_store for name in ("red", "blue")}
    attempts = [("red", 1), ("blue", 2), ("red", 3)]
    with TestClient(app) as http:

        class Transport:
            post = http.post

            @staticmethod
            def get(url, stream=False, **kwargs):
                response = http.get(url, **kwargs)
                response.iter_content = response.iter_bytes
                return response

        uploaded = RemoteArtifactStore("http://testserver/api")
        uploaded._session = Transport()
        remote = RemoteMetadataStore("http://testserver/api")
        remote._session = Transport()
        locations = []
        for project, value in attempts:
            row = {
                "run_id": "shared#?",
                "run_file_id": f"worker-{value}",
                "project": project,
                "pipeline_name": "train",
                "status": "running",
                "start_time": f"2026-03-0{value}T10:00:00",
            }
            store = owners[project]
            store.save_run(row["run_id"], row)
            with local_stop_scope(store, row["run_id"], row["start_time"], files=scope_run_files(row, store)):
                remote.save_metric(row["run_id"], "score", value, step=value)
                locations.append(uploaded.materialize(value, "result", row["run_id"], "work"))
        assert len(set(locations)) == 3
        fresh = RemoteArtifactStore("http://testserver/api")
        fresh._session = Transport()
        assert [fresh.load(location) for location in locations] == [1, 2, 3]
        assert [m["value"] for m in owners["blue"].get_metrics("shared#?", "score")] == [2]
