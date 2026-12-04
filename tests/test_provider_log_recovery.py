"""Regression cases for native provider retries, late publication and log recovery."""

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flowyml.ui.backend.cloud_providers import (
    AWSBatchProvider,
    AWSProvider,
    AzureProvider,
    DatabricksProvider,
    cloud_platform,
)
from flowyml.ui.backend.log_events import read_events
from flowyml.utils.config import get_config


def test_late_tasks_and_retried_workers_keep_accurate_local_steps():
    from flowyml.ui.backend.cloud_sync import _merge_steps

    run = {"steps": None, "status": "running"}
    failed = {"name": "fit", "status": "failed", "error": "lost worker", "end_time": "12:02", "cloud_job_name": "1"}
    _merge_steps(run, {"fit": failed}, "databricks")
    current = {"name": "fit", "status": "running", "cloud_job_name": "2"}
    pending = {"name": "publish", "status": "submitted"}
    _merge_steps(run, {"fit": current, "publish": pending}, "databricks")
    assert run["steps"]["publish"]["status"] == "submitted"
    assert run["steps"]["fit"] == {"status": "running", "cloud_job_name": "2", "cloud_group": "fit"}


def _azure_run():
    return {
        "run_id": "flowy-id",
        "remote_job_id": "azure-parent",
        "status": "completed",
        "azureml_worker_manifest": 1,
        "azureml_nodes": {"unit_0": ["prepare", "condition"]},
        "cloud_groups": {"unit_0": {"cloud_job_name": "azure-child", "status": "completed"}},
        "steps": {
            "prepare": {"status": "completed", "outputs": ["raw"], "cloud_job_name": "azure-child"},
            "condition": {"status": "completed", "outputs": ["never-created"], "cloud_job_name": "azure-child"},
        },
    }


def _azure_output(snapshot, *, finished):
    root = snapshot / "named-outputs/artifacts/flowy-id"
    assets = root / "artifacts"
    assets.mkdir(parents=True)
    steps = {"prepare": {"status": "completed", "outputs": ["raw"], "duration": 2.5, "error": None}}
    if finished:
        steps["condition"] = {"status": "skipped", "outputs": [], "duration": 0.1, "error": None}
        steps["dynamic"] = {"status": "cached", "outputs": ["metrics"], "duration": 0, "error": None}
    (root / "step-results.json").write_text(json.dumps({"steps": steps, "final": finished}))
    for out in ["raw", "metrics"]:
        (assets / f"{out}.json").write_text("{}")
        (assets / f"{out}.meta.json").write_text(
            json.dumps(
                {
                    "artifact_type": "dict",
                    "extension": ".json",
                    "materializer": "json",
                    "files": [f"{out}.json"],
                    "total_size_bytes": 2,
                    "metrics": {"n": 2},
                },
            ),
        )


def test_azure_replaces_partial_cache_with_measured_outcomes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = _azure_run()
    cached = get_config().runs_dir / run["run_id"] / "azureml/azure-child"
    old = cached / "artifacts/user_logs/std_log.txt"
    old.parent.mkdir(parents=True)
    old.write_text("worker stdout\n")
    provider = AzureProvider()
    provider.client = Mock()
    attempts = []

    def download(*, name, download_path, all):
        assert all
        if name != "azure-child":
            return
        _azure_output(download_path, finished=bool(attempts))
        attempts.append(name)

    provider.client.jobs.download.side_effect = download

    with pytest.raises(FileNotFoundError, match="final Azure ML step results"):
        provider.discover_artifacts(run, run["run_id"])
    assert old.read_text() == "worker stdout\n"
    artifacts = provider.discover_artifacts(run, run["run_id"])
    assert {(a.name, a.step) for a in artifacts} == {("raw", "prepare"), ("metrics", "dynamic")}
    assert run["steps"]["condition"]["status"] == "skipped"
    assert run["steps"]["prepare"]["duration"] == 2.5
    assert run["steps"]["dynamic"]["status"] == "cached"
    assert all(Path(art.path).read_text() == "{}" for art in artifacts)
    assert provider.get_step_logs(run, "prepare", "azure-parent") == "worker stdout\n"


def test_azure_uses_latest_child_attempt_and_skips_unscheduled_downloads(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    start = datetime.now(timezone.utc)

    def job(name, state, time, node):
        return SimpleNamespace(
            name=name,
            display_name=node,
            type="command",
            status=state,
            tags={"flowyml_node": node},
            properties={},
            creation_context=SimpleNamespace(created_at=time, last_modified_at=time),
            error=None,
            studio_url=None,
        )

    provider = AzureProvider()
    provider.client = Mock()
    parent = job("parent", "Completed", start, "parent")
    parent.type = "pipeline"
    parent.studio_url = "https://ml.azure.com/runs/parent"
    provider.client.jobs.get.return_value = parent
    skipped = job("never-launched", "Skipped", start, "unit_1")
    older = job("first", "Failed", start, "unit_0")
    newer = job("retry", "Completed", start + timedelta(seconds=4), "unit_0")
    for children in ([newer, skipped, older], [older, skipped, newer]):
        provider.client.jobs.list.return_value = children
        info = provider.get_run_status("parent")
        assert info.steps["unit_0"].cloud_job_name == "retry"
    run = {
        "run_id": "local",
        "remote_job_id": "parent",
        "status": "completed",
        "azureml_nodes": {"unit_1": ["skip"]},
        "cloud_groups": {"unit_1": {"cloud_job_name": "never-launched", "status": "skipped"}},
    }
    assert provider.discover_artifacts(run, "local") == []
    assert [c.kwargs["name"] for c in provider.client.jobs.download.call_args_list] == ["parent"]


def test_legacy_workspace_links_and_current_saved_job_coordinates():
    workspace = "/subscriptions/sub/resourceGroups/group/providers/Microsoft.MachineLearningServices/workspaces/work"
    url = f"https://ml.azure.com/runs/id?wsid={workspace}"
    legacy = AzureProvider({"dashboard_url": url})
    assert legacy._workspace("id") == ("sub", "group", "work")
    saved = AzureProvider({"dashboard_url": url, "subscription_id": "s", "resource_group": "g", "workspace_name": "w"})
    assert saved._workspace("id") == ("s", "g", "w")
    arm = workspace + "/jobs/id/"
    assert saved._workspace(arm) == ("sub", "group", "work")
    saved.client = Mock()
    saved.cancel(arm)
    saved.client.jobs.begin_cancel.assert_called_once_with("id")
    assert cloud_platform({"remote_job_id": 378}) is None


def test_azure_log_ranges_refresh_expired_links_and_recover_rotation(tmp_path, monkeypatch):
    pytest.importorskip("azure.core")
    import requests

    monkeypatch.chdir(tmp_path)
    provider = AzureProvider()
    provider.client = Mock()
    name = "user_logs/std_log.txt"
    job = SimpleNamespace(status="Completed", log_files={name: "https://old.invalid/secret"})
    provider.client.jobs.get.return_value = job
    provider.client.jobs._runs_operations.get_run_details.return_value.log_files = {name: "https://fresh.invalid/log"}
    data = ["first😀\n".encode() * 2000]
    offsets = []

    def download(url, timeout, headers=None):
        response = requests.Response()
        if "old" in url:
            response.status_code = 403
            return response
        offset = int(headers["Range"].split("=")[1].rstrip("-")) if headers else 0
        offsets.append(offset)
        response.status_code = 416 if offset > len(data[0]) else 206 if offset else 200
        response._content = data[0][offset:]
        return response

    monkeypatch.setattr(requests, "get", download)
    run = _azure_run()
    assert provider.get_step_logs(run, "prepare", "azure-parent") == data[0].decode()
    data[0] += b"appended\n"
    assert provider.get_step_logs(run, "prepare", "azure-parent") == data[0].decode()
    assert offsets[1] > 0
    data[0] = b"new worker\n"
    assert provider.get_step_logs(run, "prepare", "azure-parent") == "new worker\n"
    assert offsets[-2] > 0 and offsets[-1] == 0
    provider.client.jobs.download.assert_not_called()


def test_interrupted_event_pages_retry_without_advancing_or_duplication(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = {"run_id": "run", "status": "running"}
    count = 0
    since_values = []

    def pages(since, until):
        nonlocal count
        since_values.append(since)
        count += 1
        for seq in range(600):
            yield str(seq), seq, str(seq)
        if count == 1:
            raise ConnectionError("page unavailable")

    with pytest.raises(ConnectionError):
        read_events(run, "stream", pages)
    assert read_events(run, "stream", pages).splitlines() == [str(seq) for seq in range(600)]
    assert since_values == [None, None]


def test_batch_ecs_attempts_read_each_configured_cloudwatch_destination_and_region(tmp_path, monkeypatch):
    pytest.importorskip("boto3")
    monkeypatch.chdir(tmp_path)
    batch = AWSBatchProvider({"region": "eu-central-1"})
    clients = {s: Mock() for s in ("batch", "worker-region", "aux-region")}

    def service(name, job, region=None):
        return clients[name if name == "batch" else region]

    monkeypatch.setattr(batch, "_client", service)

    def container(name, region, stream):
        return {
            "name": name,
            "logStreamName": stream,
            "logConfiguration": {"logDriver": "awslogs", "options": {"awslogs-region": region, "awslogs-group": name}},
        }

    clients["batch"].describe_jobs.return_value = {
        "jobs": [
            {
                "ecsProperties": {
                    "taskProperties": [
                        {
                            "containers": [
                                container("trainer", "worker-region", "worker-2"),
                                container("aux", "aux-region", "aux-1"),
                            ],
                        },
                    ],
                },
                "attempts": [{"taskProperties": [{"containers": [{"name": "trainer", "logStreamName": "worker-1"}]}]}],
            },
        ],
    }
    for region, stamp in (("worker-region", 1), ("aux-region", 2)):
        clients[region].get_paginator.return_value.paginate.return_value = [
            {"events": [{"eventId": "id", "timestamp": stamp, "message": region}]},
        ]
    text = batch.get_step_logs({"run_id": "run"}, None, "job")
    assert [line.split()[-1] for line in text.splitlines()] == ["worker-region", "aux-region"]
    args = clients["worker-region"].get_paginator.return_value.paginate.call_args.kwargs
    assert (args["logGroupName"], args["logStreamNames"]) == ("trainer", ["worker-1", "worker-2"])


def test_scoped_s3_artifacts_use_all_pages_and_preserve_logical_names(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = {
        "run_id": "local",
        "remote_job_id": "remote",
        "artifact_root": "s3://bucket/project",
        "steps": {"fit": {"outputs": ["left/model"]}},
    }
    provider = AWSProvider()
    s3, sm = Mock(), Mock()
    monkeypatch.setattr(provider, "_client", lambda service, job: {"s3": s3, "sagemaker": sm}[service])
    prefix = "project/runs/local/artifacts/"
    objects = [
        "left/model.meta.json",
        "left/model.artifact.json",
        "left/model.data.pkl",
        "right/model.pkl",
        "right/model.meta.json",
    ]
    s3.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": prefix + key, "Size": 3}]} for key in objects
    ]
    manifests = {
        prefix + "left/model.meta.json": {
            "extension": ".artifact.json",
            "files": ["model.artifact.json", "model.data.pkl"],
            "artifact_type": "Model",
            "total_size_bytes": 6,
        },
        prefix + "right/model.meta.json": {"materializer": "legacy", "total_size_bytes": 3},
    }
    s3.get_object.side_effect = lambda Bucket, Key: {"Body": io.BytesIO(json.dumps(manifests[Key]).encode())}
    sm.describe_training_job.return_value = {
        "ModelArtifacts": {"S3ModelArtifacts": "s3://bucket/remote/output/model.tar.gz"},
    }
    assets = provider.discover_artifacts(run, "local")
    assert {a.name for a in assets} == {"left/model", "right/model", "remote"}
    assert next(a for a in assets if a.step == "fit").size_bytes == 6
    assert next(a for a in assets if a.name == "right/model").materializer == "legacy"
    s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket="bucket", Prefix=prefix)


def test_databricks_pagination_and_pending_terminal_result():
    jobs = pytest.importorskip("databricks.sdk.service.jobs")
    provider = DatabricksProvider()
    provider.client = Mock()
    current = jobs.RunStatus(
        state=jobs.RunLifecycleStateV2State.TERMINATED,
        termination_details=jobs.TerminationDetails(code=jobs.TerminationCodeCode.USER_CANCELED),
    )
    task = jobs.RunTask(task_key="last", run_id=6, state=jobs.RunState(life_cycle_state=jobs.RunLifeCycleState.RUNNING))
    first = jobs.Run(run_id=5, status=current, state=None, tasks=[], next_page_token="next")
    provider.client.jobs.get_run.side_effect = [first, jobs.Run(run_id=5, tasks=[task])]
    info = provider.get_run_status("5")
    assert info.status == "cancelled" and info.steps["last"].cloud_job_name == "6"
    provider.client.jobs.get_run.assert_called_with(5, page_token="next")
    provider.client.jobs.get_run.side_effect = [first, jobs.Run(run_id=5, tasks=[task])]
    assert provider.get_step_logs({}, None, "5") == "last: RUNNING\n"
    assert (
        provider._state(jobs.Run(state=jobs.RunState(life_cycle_state=jobs.RunLifeCycleState.TERMINATED)))[1]
        == "unknown"
    )
