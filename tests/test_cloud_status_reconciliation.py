"""The owning store accumulates precise cloud lifecycle observations across polls."""

import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from flowyml.cli.main import cli
from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend import cloud_sync
from flowyml.ui.backend.cloud_providers import AzureProvider, CloudOutputsPendingError, CloudRunInfo, CloudStepInfo
from tests.test_run_metric_history import db_url as db_url


@pytest.fixture
def cloud(tmp_path, monkeypatch, db_url):
    monkeypatch.chdir(tmp_path)
    store = SQLMetadataStore(db_url=db_url)
    provider = Mock()
    provider.discover_artifacts.return_value = []
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: provider)
    yield store, provider
    store.engine.dispose()


def register(store, platform="azure_ml", **kwargs):
    store.save_run("run", {"remote_job_id": "parent", "platform": platform, "status": "running", **kwargs})
    return store.load_run("run")


def sync(store, **kwargs):
    return cloud_sync.sync_cloud_run(store.load_run("run"), store, **kwargs)


def test_missing_completed_child_is_actionable_then_recovers(cloud, monkeypatch):
    store, provider = cloud
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    register(store, azureml_nodes={"train_node": ["train"]}, steps={"train": {"status": "submitted"}})
    info = CloudRunInfo("Completed", "completed")
    provider.get_run_status.return_value = info
    assert sync(store)["cloud_sync_pending"]
    clock[0] += 2
    assert sync(store)["cloud_sync_pending"]
    clock[0] += 3600
    missing = sync(store)
    assert missing["status"] == "completed" and not missing["cloud_sync_complete"]
    assert missing["cloud_sync_retryable"] and "train" in missing["cloud_sync_error"]
    assert not missing.get("cloud_children_pending") and "cloud_sync_pending" not in missing
    assert missing["steps"]["train"]["status"] == "unknown"
    assert not missing["steps"]["train"].get("success")

    info.steps["train_node"] = CloudStepInfo("train_node", "completed", True, cloud_job_name="late-child")
    recovered = sync(store)
    assert recovered["cloud_sync_complete"] and "cloud_sync_error" not in recovered
    assert "cloud_sync_retryable" not in recovered
    assert recovered["steps"]["train"]["status"] == "completed"
    assert recovered["steps"]["train"]["cloud_job_name"] == "late-child"


def test_sync_wait_exits_for_unpublished_azure_child_and_reconnects(cloud, monkeypatch):
    store, provider = cloud
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])

    def advance(seconds):
        clock[0] += seconds
        assert clock[0] - started < 300, "The CLI never finished waiting for the missing child"

    started = clock[0]
    monkeypatch.setattr(time, "sleep", advance)
    monkeypatch.setattr("flowyml.cli.monitoring._find_run", lambda monitor: (store.load_run(monitor.run_id), store))
    register(store, azureml_nodes={"train_node": ["train"]})
    info = CloudRunInfo("Completed", "completed")
    provider.get_run_status.return_value = info
    waiting = CliRunner().invoke(cli, ["sync", "run", "--wait"])
    assert waiting.exit_code == 1 and "train" in waiting.output and "Azure ML parent" in waiting.output
    assert not store.load_run("run")["cloud_sync_complete"]
    info.steps["train_node"] = CloudStepInfo("train_node", "completed", True, cloud_job_name="late-child")
    reconnected = CliRunner().invoke(cli, ["sync", "run", "--wait"])
    assert reconnected.exit_code == 0, reconnected.output
    assert store.load_run("run")["cloud_sync_complete"]


def test_recently_failed_parent_keeps_polling_for_unpublished_children(cloud, monkeypatch):
    store, provider = cloud
    ended = datetime.now(timezone.utc)
    clock = [ended.timestamp()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    register(store, azureml_nodes={"work": ["train"], "downstream": ["publish"]})
    info = CloudRunInfo("Failed", "failed", end_time=ended.isoformat())
    provider.get_run_status.return_value = info
    assert not sync(store)["cloud_sync_complete"]
    clock[0] += 2
    assert not sync(store)["cloud_sync_complete"]
    info.steps["work"] = CloudStepInfo("work", "failed", error="worker out of memory", cloud_job_name="late")
    assert sync(store)["steps"]["train"]["error"] == "worker out of memory"
    clock[0] += 3600
    final = sync(store)
    assert final["cloud_sync_complete"] and final["steps"]["publish"]["status"] == "skipped"
    assert not final["steps"]["publish"]["success"]


def test_stale_states_preserve_terminal_job_and_child_observations(cloud):
    store, provider = cloud
    register(store, platform="vertex_ai", vertex_nodes={"work": ["train"]})
    child = CloudStepInfo("work", "failed", error="invalid input", duration=3, cloud_job_name="worker")
    prior = CloudRunInfo(
        "PIPELINE_STATE_FAILED",
        "failed",
        dashboard_url="https://example.test/run",
        duration=5,
        end_time="2026-01-01T10:00:05Z",
        steps={"work": child},
        error="training failed",
    )
    provider.get_run_status.return_value = prior
    finished = sync(store)
    assert finished["cloud_sync_complete"]

    provider.get_run_status.return_value = CloudRunInfo(
        "PIPELINE_STATE_RUNNING",
        "running",
        steps={"work": CloudStepInfo("work", "running", cloud_job_name="worker")},
    )
    stale = sync(store, include_outputs=False, refresh=True)
    assert stale["status"] == "failed" and stale["cloud_state"] == prior.state
    assert stale["end_time"] == prior.end_time and stale["duration"] == 5
    assert stale["dashboard_url"] == prior.dashboard_url and stale["error"] == prior.error
    assert stale["cloud_terminal_observed_at"] == finished["cloud_terminal_observed_at"]
    assert stale["cloud_sync_complete"]
    assert stale["cloud_groups"]["work"]["status"] == "failed"
    assert stale["steps"]["train"]["error"] == "invalid input"
    assert stale["steps"]["train"]["duration"] == 3 and not stale["steps"]["train"]["success"]


def test_retry_selects_current_physical_worker_even_after_stale_list(cloud):
    store, provider = cloud
    register(store, platform="databricks", steps={"fit": {}})
    first = CloudStepInfo(
        "fit",
        "failed",
        error="old error",
        start_time="2026-01-01T12:50:00+02:00",
        cloud_job_name="101",
    )
    retry = CloudStepInfo("fit", "running", start_time="2026-01-01T11:00:00Z", cloud_job_name="102")
    info = CloudRunInfo("RUNNING", "running", steps={"fit": first})
    provider.get_run_status.return_value = info
    assert sync(store)["steps"]["fit"]["error"] == "old error"
    info.steps["fit"] = retry
    assert "error" not in sync(store)["steps"]["fit"]
    info.steps["fit"] = first
    stale = sync(store)
    assert stale["steps"]["fit"]["cloud_job_name"] == "102" and stale["steps"]["fit"]["status"] == "running"
    assert "error" not in stale["steps"]["fit"]


def test_databricks_repair_reopens_same_run_without_replaying_old_terminal_snapshot(cloud):
    store, provider = cloud
    register(store, platform="databricks", steps={"fit": {}})
    first = CloudStepInfo("fit", "failed", error="interrupted", start_time="2026-01-01T10:00:00Z", cloud_job_name="101")
    failed = CloudRunInfo(
        "TERMINATED",
        "failed",
        steps={"fit": first},
        error="old failure",
        end_time="2026-01-01T10:01:00Z",
    )
    provider.get_run_status.return_value = failed
    assert sync(store)["cloud_sync_complete"]
    retry = CloudStepInfo("fit", "running", start_time="2026-01-01T10:05:00Z", cloud_job_name="102")
    provider.get_run_status.return_value = CloudRunInfo("RUNNING", "running", steps={"fit": retry})
    repaired = sync(store, include_outputs=False, refresh=True)
    assert repaired["status"] == "running" and not repaired["cloud_sync_complete"]
    assert repaired["steps"]["fit"]["cloud_job_name"] == "102" and not repaired.get("error")
    provider.get_run_status.return_value = failed
    stale = sync(store)
    assert stale["status"] == "running" and not stale.get("end_time")
    retry.status, retry.success = "completed", True
    provider.get_run_status.return_value = CloudRunInfo(
        "TERMINATED",
        "completed",
        steps={"fit": retry},
        end_time="2026-01-01T10:06:00Z",
    )
    assert sync(store)["status"] == "completed"


def test_terminal_sagemaker_task_can_acquire_cache_hit(cloud):
    store, provider = cloud
    register(store, platform="sagemaker", steps={"fit": {}})
    step = CloudStepInfo("fit", "completed", True)
    info = CloudRunInfo("Executing", "running", steps={"fit": step})
    provider.get_run_status.return_value = info
    assert sync(store)["steps"]["fit"]["status"] == "completed"
    step.status = "cached"
    assert sync(store)["steps"]["fit"]["status"] == "cached"
    step.status = "completed"
    assert sync(store)["steps"]["fit"]["status"] == "cached"


def test_group_status_only_refresh_preserves_worker_manifest(cloud, tmp_path, monkeypatch):
    store, _ = cloud
    register(store, azureml_nodes={"group": ["build", "conditional"]})
    azure = AzureProvider()
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: azure)
    info = CloudRunInfo(
        "Completed",
        "completed",
        steps={
            "group": CloudStepInfo(
                "group",
                "completed",
                True,
                duration=20,
                cloud_job_name="child",
            ),
        },
    )
    monkeypatch.setattr(azure, "get_run_status", lambda _: info)
    cache = tmp_path / "snapshot"
    root = cache / "named-outputs/artifacts/run"
    root.mkdir(parents=True)
    (root / "step-results.json").write_text(
        json.dumps(
            {
                "final": True,
                "steps": {
                    "build": {"status": "cached", "duration": 0.1, "outputs": []},
                    "conditional": {"status": "skipped", "duration": 0, "outputs": []},
                },
            },
        ),
    )
    monkeypatch.setattr(azure, "_download", lambda *args, **kwargs: cache if args[2] == "child" else None)
    first = sync(store)
    assert first["cloud_sync_complete"]
    assert first["steps"]["conditional"]["status"] == "skipped" and first["steps"]["build"]["cached"]
    refreshed = sync(store, include_outputs=False, refresh=True)
    assert refreshed["cloud_sync_complete"]
    assert refreshed["steps"]["conditional"] == first["steps"]["conditional"]
    assert refreshed["steps"]["build"] == first["steps"]["build"]


def test_retried_azure_worker_can_replace_its_dynamic_steps(cloud, tmp_path, monkeypatch):
    store, _ = cloud
    register(store, azureml_nodes={"group": ["build"]}, azureml_worker_manifest=1)
    azure = AzureProvider()
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: azure)
    child = CloudStepInfo("group", "completed", True, start_time="2026-01-01T10:00:00Z", cloud_job_name="first")
    info = CloudRunInfo("Completed", "completed", steps={"group": child})
    monkeypatch.setattr(azure, "get_run_status", lambda _: info)

    def snapshot(*args, **kwargs):
        name = args[2]
        if name == "parent":
            return None
        cache = tmp_path / name
        root = cache / "named-outputs/artifacts/run"
        root.mkdir(parents=True, exist_ok=True)
        dynamic = {"expanded", "first_only"} if name == "first" else {"expanded"}
        (root / "step-results.json").write_text(
            json.dumps(
                {
                    "final": True,
                    "steps": {n: {"status": "completed", "outputs": []} for n in {"build"} | dynamic},
                },
            ),
        )
        return cache

    monkeypatch.setattr(azure, "_download", snapshot)
    first = sync(store)
    assert first["cloud_sync_complete"] and "first_only" in first["steps"]
    child.cloud_job_name, child.start_time = "second", "2026-01-01T10:05:00Z"
    second = sync(store, refresh=True)
    assert second["cloud_sync_complete"] and "first_only" not in second["steps"]
    assert second["steps"]["expanded"]["cloud_job_name"] == "second" and "cloud_sync_error" not in second


def azure_job(name, state, *, group=None, start=None):
    return SimpleNamespace(
        name=name,
        display_name=group or name,
        status=state,
        type="command" if group else "pipeline",
        tags={"flowyml_node": group},
        properties={},
        studio_url="",
        start_time=datetime.fromisoformat(start) if start else None,
    )


def test_azure_selects_latest_attempt_by_instant_in_both_list_orders():
    parent = azure_job("parent", "Running")
    older = azure_job("old", "Failed", group="node", start="2026-01-01T12:50:00+02:00")
    newer = azure_job("new", "Running", group="node", start="2026-01-01T11:00:00+00:00")
    azure = AzureProvider()
    azure.client = Mock()
    azure.client.jobs.get.return_value = parent
    for children in ([newer, older], [older, newer]):
        azure.client.jobs.list.return_value = children
        assert azure.get_run_status("parent").steps["node"].cloud_job_name == "new"


def test_explicitly_skipped_azure_node_needs_no_worker_download(cloud, monkeypatch):
    store, _ = cloud
    register(store, azureml_nodes={"branch": ["unused"]})
    azure = AzureProvider()
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: azure)
    info = CloudRunInfo("Completed", "completed", steps={"branch": CloudStepInfo("branch", "skipped")})
    monkeypatch.setattr(azure, "get_run_status", lambda _: info)
    download = Mock(return_value=None)
    monkeypatch.setattr(azure, "_download", download)
    result = sync(store)
    assert result["steps"]["unused"]["status"] == "skipped" and result["cloud_sync_complete"]
    assert [call.args[2] for call in download.call_args_list] == ["parent"]


def test_terminal_azure_parent_reads_known_child_omitted_from_listing(cloud, monkeypatch):
    store, _ = cloud
    register(store, azureml_nodes={"node": ["step"]})
    sdk = Mock()
    parent = azure_job("parent", "Running")
    child = azure_job("worker", "Running", group="node")
    sdk.jobs.get.side_effect = lambda name: {"parent": parent, "worker": child}[name]
    sdk.jobs.list.side_effect = [[child], []]
    monkeypatch.setattr(cloud_sync, "get_provider", lambda _, run: AzureProvider(run))
    monkeypatch.setattr(AzureProvider, "_client", lambda *_: sdk)
    monkeypatch.setattr(AzureProvider, "discover_artifacts", lambda *_: [])
    assert sync(store)["steps"]["step"]["status"] == "running"
    parent.status = child.status = "Completed"
    final = sync(store)
    assert final["cloud_sync_complete"] and final["steps"]["step"]["status"] == "completed"
    assert [call.args[0] for call in sdk.jobs.get.call_args_list] == ["parent", "parent", "worker"]


def test_deleted_azure_child_can_reappear_after_its_retryable_diagnostic(cloud, monkeypatch):
    store, _ = cloud
    register(store, azureml_nodes={"node": ["step"]})
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    sdk = Mock()
    parent = azure_job("parent", "Running")
    child = azure_job("worker", "Running", group="node")
    missing = RuntimeError("child not found")
    missing.status_code = 404

    def get(name):
        if name == "parent":
            return parent
        if child.status == "Completed":
            return child
        raise missing

    sdk.jobs.get.side_effect = get
    sdk.jobs.list.side_effect = [[child], [], [], []]
    monkeypatch.setattr(cloud_sync, "get_provider", lambda _, run: AzureProvider(run))
    monkeypatch.setattr(AzureProvider, "_client", lambda *_: sdk)
    monkeypatch.setattr(AzureProvider, "discover_artifacts", lambda *_: [])
    assert sync(store)["steps"]["step"]["status"] == "running"
    parent.status = "Completed"
    assert sync(store)["cloud_sync_pending"]
    clock[0] += 3600
    result = sync(store)
    assert "worker" in result["cloud_sync_error"] and result["cloud_sync_retryable"]
    assert result["steps"]["step"]["status"] == "running" and not result["cloud_sync_complete"]
    child.status = "Completed"
    assert sync(store)["cloud_sync_complete"]


def test_legacy_not_responding_job_reopens_and_recovers(cloud, monkeypatch):
    store, _ = cloud
    register(
        store,
        cloud_state="NotResponding",
        status="failed",
        cloud_sync_complete=True,
        end_time="2026-01-01T11:00:00Z",
        duration=3,
        success=False,
    )
    job = azure_job("parent", "NotResponding")
    azure = AzureProvider()
    azure.client = Mock()
    azure.client.jobs.get.return_value = job
    azure.client.jobs.list.return_value = []
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: azure)
    monkeypatch.setattr(azure, "discover_artifacts", lambda *_: [])
    assert cloud_sync.needs_cloud_sync(store.load_run("run"))
    live = sync(store)
    assert live["status"] == "running" and live["cloud_state"] == "NotResponding"
    assert not live.get("cloud_sync_complete") and not live.get("end_time")
    assert live.get("duration") is None
    job.status = "Completed"
    azure.client.jobs.list.return_value = [azure_job("worker", "Completed", group="train")]
    assert sync(store)["cloud_sync_complete"]


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (TimeoutError("timeout"), True),
        (TimeoutError(), True),
        (ValueError("bad workspace"), False),
        (FileNotFoundError("missing local file"), False),
    ],
)
@pytest.mark.parametrize("stage", ["status", "outputs"])
def test_status_and_output_errors_are_classified_then_cleared(cloud, stage, error, retryable):
    store, provider = cloud
    register(store)
    provider.get_run_status.return_value = CloudRunInfo("Completed", "completed")
    method = provider.get_run_status if stage == "status" else provider.discover_artifacts
    method.side_effect = error
    result = sync(store)
    assert (
        result["cloud_sync_error"] == (str(error) or type(error).__name__)
        and result["cloud_sync_retryable"] is retryable
    )
    method.side_effect = None
    assert "cloud_sync_error" not in sync(store)
    assert "cloud_sync_retryable" not in store.load_run("run")


def test_unavailable_status_reports_provider_and_workspace(cloud):
    store, provider = cloud
    register(store)
    provider.get_run_status.return_value = None
    result = sync(store)
    assert not result["cloud_sync_retryable"]
    assert "azure_ml" in result["cloud_sync_error"] and "workspace" in result["cloud_sync_error"]


def test_missing_worker_outputs_eventually_report_a_recoverable_error(cloud, monkeypatch):
    store, provider = cloud
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    register(store)
    provider.get_run_status.return_value = CloudRunInfo("Completed", "completed")
    provider.discover_artifacts.side_effect = CloudOutputsPendingError("Waiting for model from worker")
    pending = sync(store)
    assert "model" in pending["cloud_sync_pending"] and not pending["cloud_sync_complete"]
    clock[0] += 3600
    expired = sync(store)
    assert "model" in expired["cloud_sync_error"] and expired["cloud_sync_retryable"]
    assert not expired["cloud_sync_complete"] and "cloud_sync_pending" not in expired
    provider.discover_artifacts.side_effect = None
    recovered = sync(store)
    assert recovered["cloud_sync_complete"] and "cloud_outputs_pending_since" not in recovered
    assert "cloud_sync_error" not in recovered and "cloud_sync_retryable" not in recovered


def test_sdk_snapshot_records_and_clears_cloud_diagnostics_for_its_attempt(cloud, tmp_path):
    store, provider = cloud
    start = "2026-01-01T10:00:00"
    register(store, start_time=start)
    path = tmp_path / ".flowyml/runs/run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"state": "submitted", "start_time": start, "metadata": json.dumps({"remote_job_id": "parent"})}),
    )
    provider.get_run_status.return_value = CloudRunInfo("Failed", "failed", error="worker failed")
    provider.discover_artifacts.side_effect = TimeoutError("output service unavailable")
    assert sync(store)["cloud_sync_error"]
    snapshot = json.loads(path.read_text())
    assert snapshot["state"] == "failed" and snapshot["metadata"]["error"] == "worker failed"
    assert (
        snapshot["metadata"]["cloud_sync_error"] == "output service unavailable"
        and snapshot["metadata"]["cloud_sync_retryable"]
    )
    provider.discover_artifacts.side_effect = None
    assert sync(store)["cloud_sync_complete"]
    metadata = json.loads(path.read_text())["metadata"]
    assert (
        metadata["cloud_sync_complete"]
        and "cloud_sync_error" not in metadata
        and "cloud_sync_retryable" not in metadata
    )

    next_attempt = {"state": "submitted", "start_time": "2026-01-02T10:00:00", "metadata": {"remote_job_id": "parent"}}
    path.write_text(json.dumps(next_attempt))
    sync(store, refresh=True)
    assert json.loads(path.read_text()) == next_attempt


@pytest.mark.parametrize("declared", [True, False])
def test_external_historical_pipeline_waits_for_child_index(cloud, monkeypatch, declared):
    store, _ = cloud
    register(store)
    provider = AzureProvider()
    provider.client = Mock()
    parent = azure_job("parent", "Completed")
    parent.end_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
    parent.studio_url = "https://ml.azure.com/runs/parent"
    if declared:
        parent.jobs = {"train": object()}
    worker = azure_job("child", "Completed", group="train")
    provider.client.jobs.get.return_value = parent
    provider.client.jobs.list.side_effect = [[], [], [worker]]
    monkeypatch.setattr(cloud_sync, "get_provider", lambda *_: provider)
    monkeypatch.setattr(provider, "discover_artifacts", lambda *_: [])
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])

    first = sync(store)
    assert not first["cloud_sync_complete"] and first["cloud_children_pending"]
    if declared:
        assert first["azureml_nodes"] == {"train": ["train"]}
    clock[0] += cloud_sync.AZURE_CHILD_WAIT_SECONDS + 1
    unavailable = sync(store)
    assert unavailable["cloud_sync_retryable"] and not unavailable["cloud_sync_complete"]
    expected = "train" if declared else "child"
    assert expected in unavailable["cloud_sync_error"]
    final = sync(store)
    assert final["cloud_sync_complete"] and "cloud_sync_error" not in final
    assert final["steps"]["train"]["cloud_job_name"] == "child" and final["steps"]["train"]["status"] == "completed"


def test_sdk_external_historical_pipeline_streams_a_late_child(tmp_path, monkeypatch):
    from flowyml.ui.backend.run_logs import job_log_messages

    monkeypatch.chdir(tmp_path)
    start = time.time()
    now = [start]

    def advance(seconds):
        now[0] += seconds
        assert now[0] - start < 100

    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(time, "sleep", advance)
    provider = AzureProvider()
    provider.client = Mock()
    parent = azure_job("parent", "Completed")
    parent.end_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
    parent.studio_url = "https://ml.azure.com/runs/parent"
    worker = azure_job("physical-train", "Completed", group="train")
    provider.client.jobs.get.return_value = parent
    listings = iter([[], [worker]])
    provider.client.jobs.list.side_effect = lambda **_: next(listings, [worker])
    monkeypatch.setattr(
        provider,
        "get_step_logs",
        lambda run, step, job: "last worker output\n" if step else "parent\n",
    )
    events = list(job_log_messages(provider, "parent", {"platform": "azure_ml"}, interval=2))
    assert [event["message"] for event in events] == ["parent", "last worker output", "Job completed"]
    assert [event.get("step") for event in events if event["message"] == "last worker output"] == ["train"]
