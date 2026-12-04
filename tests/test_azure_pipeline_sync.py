"""Remote submission and observation use the same local run across processes."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.cli.main import cli
from flowyml.cli.run import run_pipeline
from flowyml.stacks.azure import AzureMLOrchestrator
from flowyml.storage.sql import SQLMetadataStore
from flowyml.ui.backend import dependencies
from flowyml.ui.backend.cloud_providers import cloud_platform
from flowyml.ui.backend.routers import assets, runs

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
ARM = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.MachineLearningServices/workspaces/ws/jobs/job-42"


def job(name, state, *, node=None, kind="command"):
    return SimpleNamespace(
        name=name,
        display_name=node or name,
        type=kind,
        status=state,
        studio_url="https://ml.azure.com/runs/" + name,
        tags={"flowyml_node": node},
        properties={},
        log_files={},
        creation_context=SimpleNamespace(created_at=START, last_modified_at=START + timedelta(seconds=10)),
    )


@pytest.fixture
def local_ui(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dependencies, "_store", None)
    (tmp_path / "flowyml.yaml").write_text("stacks:\n  custom:\n    metadata_store:\n      path: project.db\n")
    project = SQLMetadataStore(str(tmp_path / "project.db"))
    global_store = dependencies.get_store()
    app = FastAPI()
    app.include_router(runs.router, prefix="/api/runs")
    app.include_router(assets.router, prefix="/api/assets")
    with TestClient(app) as client:
        yield client, project, global_store


def test_native_submission_workers_and_offline_sync(local_ui, tmp_path, monkeypatch, source_pythonpath):
    """Use actual SDK entities, worker subprocesses, SQLite and UI routes; replace only Azure I/O."""
    pytest.importorskip("azure.ai.ml")
    client, store, global_store = local_ui
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "pipelines" / "train.py").write_text(
        "from flowyml import Pipeline, step\n"
        "@step(outputs=['data/raw.v1'])\n"
        "def prepare(seed, multiplier=1):\n"
        "    print('preparing data')\n"
        "    return [seed * multiplier]\n"
        "@step(inputs=['data/raw.v1'], outputs=['metrics'])\n"
        "def train(values):\n"
        "    print('training model')\n"
        "    return {'score': values[0]}\n"
        "def create_pipeline():\n"
        "    return Pipeline.from_steps(prepare, train, name='model-training', enable_experiment_tracking=False)\n",
    )
    (tmp_path / "flowyml.yaml").write_text(
        "stacks:\n  azure-training:\n    orchestrator:\n      type: azure_ml\n"
        "      subscription_id: sub\n      resource_group: rg\n      workspace_name: ws\n"
        "      compute: cpu\n      environment: azureml:worker:1\n"
        "    metadata_store:\n      path: project.db\n",
    )
    parent = job("job-42", "Queued", kind="pipeline")
    clients = []
    jobs = Mock()

    def get_client(orch):
        clients.append((orch.subscription_id, orch.resource_group, orch.workspace_name))
        return SimpleNamespace(jobs=jobs)

    monkeypatch.setattr(AzureMLOrchestrator, "_client", get_client)

    def submit(pipeline):
        from azure.ai.ml.entities import PipelineJob

        assert isinstance(pipeline, PipelineJob)
        assert not pipeline._validate().error_messages
        assert pipeline.settings.default_compute.endswith("cpu")
        mounted = {"initial": str(pipeline.inputs["initial"].path)}
        for key, node in pipeline.jobs.items():
            assert node.tags["flowyml_node"] == key
            assert node.environment_variables["FLOWYML_RUN_ID"] == "local-id"
            cmd = node.command
            output = tmp_path / "service" / key / "named-outputs" / "artifacts"
            cmd = cmd.replace("${{outputs.artifacts}}", str(output))
            for port in node.inputs:
                binding = node._to_rest_object()["inputs"][port]
                expected = "parent.inputs.initial" if port == "initial" else f"parent.jobs.{port}.outputs.artifacts"
                assert expected in str(binding)
                cmd = cmd.replace("${{inputs." + port + "}}", mounted[port])
            argv = shlex.split(cmd)
            assert argv[:4] == ["python", "-m", "flowyml.cli.main", "step-runner"]
            result = subprocess.run(
                [sys.executable, *argv[1:]],
                cwd=tmp_path,
                env={**os.environ, **node.environment_variables, "PYTHONPATH": source_pythonpath},
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            log = output.parent.parent / "artifacts" / "user_logs" / "std_log.txt"
            log.parent.mkdir(parents=True)
            log.write_text(result.stdout + result.stderr)
            mounted[key] = str(output)
        return parent

    jobs.create_or_update.side_effect = submit
    result = run_pipeline(
        "train",
        stack="azure-training",
        inputs={"seed": 3},
        context_params={"multiplier": 2},
        run_id="local-id",
        auto_start_ui=False,
    )
    assert result["status"] == "submitted"
    saved = store.load_run("local-id")
    assert saved["remote_job_id"] == "job-42"
    assert saved["azureml_nodes"] == {"unit_0": ["prepare"], "unit_1": ["train"]}
    assert "workspace_name" in json.loads(Path(".flowyml/runs/local-id.json").read_text())["metadata"]
    assert not global_store.load_run("local-id")

    parent.status = "Running"
    first = job("child-guid-A", "Completed", node="unit_0")
    second = job("child-guid-B", "Running", node="unit_1")
    service = {j.name: j for j in (parent, first, second)}
    jobs.get.side_effect = service.__getitem__
    jobs.list.return_value = [second, first]  # service order differs from DAG order
    overview = client.get("/api/runs/").json()["runs"][0]
    assert overview["status"] == "running"
    assert overview["steps"]["train"]["cloud_job_name"] == second.name
    assert overview["steps"]["prepare"]["duration"] == 10
    assert not overview["end_time"]
    assert store.load_run("local-id")["status"] == "running"
    assert global_store.load_run("local-id") is None
    jobs.list.assert_called_with(parent_job_name=parent.name)
    second.log_files = {"user_logs/std_log.txt": "https://example.invalid/signed"}
    monkeypatch.setattr(
        "requests.get",
        lambda *a, **k: SimpleNamespace(content=b"training model\n", raise_for_status=lambda: None),
    )
    route = "/api/runs/local-id/steps/train/logs"
    assert client.get(route).json()["logs"] == "training model\n"
    assert client.get(route, params={"offset": 15}).json()["logs"] == ""
    assert client.get(route, params={"offset": 9}).json()["logs"] == "model\n"

    def download(*, name, download_path, all):
        assert all
        if name == parent.name:
            path = download_path / "artifacts/logs/azureml/executionlogs.txt"
            path.parent.mkdir(parents=True)
            path.write_text("pipeline finished")
        else:
            source = tmp_path / "service" / service[name].tags["flowyml_node"]
            shutil.copytree(source, download_path, dirs_exist_ok=True)

    jobs.download.side_effect = download
    parent.status = second.status = "Completed"
    result = CliRunner().invoke(cli, ["sync", "local-id", "--wait"])
    assert result.exit_code == 0, result.output
    assert store.load_run("local-id")["cloud_sync_complete"]
    assert json.loads(Path(".flowyml/runs/local-id.json").read_text())["state"] == "completed"
    assert set(clients) == {("sub", "rg", "ws")}
    assert jobs.download.call_count == 3
    jobs.get.side_effect = AssertionError("offline")
    assert client.get("/api/runs/local-id/cloud-status").json()["cloud_status"]["is_successful"]
    assert client.get("/api/runs/local-id").json()["steps"]["train"]["status"] == "completed"
    logs = client.get("/api/runs/local-id/logs").json()
    assert "pipeline finished" in logs["job_logs"]
    assert "preparing data" in logs["logs"]["prepare"]
    assert "training model" in logs["logs"]["train"]
    output = CliRunner().invoke(cli, ["logs", "local-id", "--step", "train"])
    assert output.exit_code == 0 and "training model" in output.output
    assert len(client.get("/api/runs/local-id/artifacts").json()["artifacts"]) == 2
    files = client.get("/api/runs/local-id/artifacts").json()["artifacts"]
    for asset in files:
        download = client.get(f"/api/assets/{asset['artifact_id']}/download")
        assert download.status_code == 200 and download.content == Path(asset["path"]).read_bytes()
    assert [m["value"] for m in client.get("/api/runs/local-id/metrics").json()["metrics"]] == [6]
    assert jobs.download.call_count == 3

    # A new CLI process still finds the producing store after the user switches stacks.
    (tmp_path / "flowyml.yaml").write_text("stacks: {}\n")
    offline = subprocess.run(
        [sys.executable, "-m", "flowyml.cli.main", "logs", "local-id", "--step", "train"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": source_pythonpath},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert offline.returncode == 0 and "training model" in offline.stdout, offline.stderr


def test_legacy_arm_status_cancel_and_retry(local_ui, monkeypatch):
    client, store, _ = local_ui
    store.save_run("old", {"status": "submitted", "metadata": json.dumps({"remote_job_id": ARM}), "steps": {}})
    jobs = Mock()
    monkeypatch.setattr(AzureMLOrchestrator, "_client", lambda self: SimpleNamespace(jobs=jobs))
    jobs.get.side_effect = OSError("temporarily offline")
    status = client.get("/api/runs/old/cloud-status").json()
    assert status["is_remote"] and "temporarily offline" in status["cloud_error"]
    assert store.load_run("old")["status"] == "submitted"
    jobs.get.side_effect = None
    jobs.get.return_value = job("job-42", "CancelRequested")
    assert client.post("/api/runs/old/stop").status_code == 200
    jobs.begin_cancel.assert_called_once_with("job-42")
    assert client.get("/api/runs/old").json()["status"] == "stopping"
    jobs.get.return_value.status = "Canceled"
    assert client.get("/api/runs/old").json()["status"] == "cancelled"
    jobs.get.assert_called_with("job-42")


def test_sync_updates_the_sdk_snapshot_in_its_project(local_ui, monkeypatch):
    from flowyml.core.project import ProjectManager
    from flowyml.ui.backend.cloud_providers import AzureProvider, CloudRunInfo

    project = ProjectManager().create_project("training")
    project.metadata_store.save_run("in-project", {"remote_job_id": ARM, "status": "submitted"})
    snapshot = project.runs_dir / "in-project.json"
    snapshot.write_text(json.dumps({"state": "submitted", "metadata": {}}))
    monkeypatch.setattr(AzureProvider, "get_run_status", lambda *_: CloudRunInfo(state="Completed", status="completed"))
    monkeypatch.setattr(AzureProvider, "discover_artifacts", lambda *_: [])
    result = CliRunner().invoke(cli, ["sync", "in-project", "--wait"])
    assert result.exit_code == 0, result.output
    assert json.loads(snapshot.read_text())["state"] == "completed"
    assert project.metadata_store.load_run("in-project")["cloud_sync_complete"]


def test_cli_does_not_run_on_a_different_stack_when_a_name_is_misspelled(local_ui, monkeypatch, tmp_path):
    from flowyml import Pipeline

    (tmp_path / "train.py").write_text(
        "from flowyml import Pipeline, step\n"
        "from pathlib import Path\n"
        "@step\n"
        "def train():\n"
        "    Path('executed').touch()\n"
        "def create_pipeline():\n"
        "    return Pipeline.from_steps(train, name='train', enable_experiment_tracking=False)\n",
    )
    monkeypatch.setattr(Pipeline, "_ensure_ui_server", lambda *args: (None, None, False))
    result = CliRunner().invoke(cli, ["run", "train", "--stack", "azure-trianing"])
    assert result.exit_code != 0 and "Unknown execution stack" in result.output
    assert not (tmp_path / "executed").exists()
    result = CliRunner().invoke(cli, ["run", "train", "--stack", "local"])
    assert result.exit_code == 0 and (tmp_path / "executed").is_file(), result.output


@pytest.mark.parametrize("spec", [{"type": "azur_ml"}, {"type": "azure_ml", "workspace_nam": "ws"}])
def test_misconfigured_orchestrator_is_reported(spec):
    from flowyml.plugins.stack_config import StackConfig

    with pytest.raises(ValueError, match="orchestrator"):
        StackConfig(name="training", orchestrator=spec).to_stack()


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"remote_job_id": ARM}, "azure_ml"),
        ({"metadata": json.dumps({"orchestrator_type": "azureml", "remote_job_id": "opaque"})}, "azure_ml"),
        ({"remote_job_id": "projects/123/locations/us-central1/pipelineJobs/1"}, "vertex_ai"),
        ({"remote_job_id": "arn:aws:sagemaker:us-west-1:123:pipeline/p/execution/id"}, "sagemaker"),
        ({"remote_job_id": "opaque"}, None),
    ],
)
def test_provider_detection(metadata, expected):
    assert cloud_platform(metadata) == expected


def test_datastore_live_logs_without_run_history_urls(monkeypatch, tmp_path):
    pytest.importorskip("azure.ai.ml")
    from unittest.mock import MagicMock
    from flowyml.ui.backend.cloud_providers import AzureProvider

    monkeypatch.chdir(tmp_path)
    provider = AzureProvider()
    provider.client = Mock()
    provider.client.jobs.get.return_value = SimpleNamespace(
        status="Running",
        log_files={},
        outputs={"default": SimpleNamespace(path="azureml://datastores/joblogs/paths/azureml/child")},
    )
    provider.client.jobs._runs_operations.get_run_details.return_value.log_files = {}
    monkeypatch.setattr(
        "azure.ai.ml._artifacts._artifact_utilities.get_datastore_info",
        lambda ops, name: {"account_url": "https://account.invalid", "container_name": name, "credential": None},
    )
    container = MagicMock()
    monkeypatch.setattr("azure.storage.blob.ContainerClient", lambda **kwargs: container)
    blobs = container.__enter__.return_value
    blobs.list_blobs.return_value = [SimpleNamespace(name="azureml/child/user_logs/std_log.txt")]
    blobs.download_blob.return_value.readall.return_value = b"line from worker\n"
    assert provider.get_step_logs({"run_id": "local"}, None, "child") == "line from worker\n"
    blobs.list_blobs.assert_called_once_with(name_starts_with="azureml/child/user_logs/")
    blobs.download_blob.assert_called_once_with("azureml/child/user_logs/std_log.txt")


def test_wait_recovers_when_azure_publishes_files_after_completion(local_ui, monkeypatch):
    from flowyml.core.artifact_store import LocalArtifactStore

    _, store, _ = local_ui
    store.save_run(
        "late",
        {
            "run_id": "late",
            "remote_job_id": ARM,
            "status": "running",
            "azureml_nodes": {"unit_0": ["train"]},
            "steps": {"train": {"outputs": ["model"]}},
        },
    )
    sdk = Mock()
    parent = job("job-42", "Completed", kind="pipeline")
    sdk.jobs.get.return_value = parent
    sdk.jobs.list.return_value = [job("child", "Completed", node="unit_0")]
    monkeypatch.setattr(AzureMLOrchestrator, "_client", lambda *_: sdk)
    available = []

    def download(*, name, download_path, all):
        stdout = download_path / "artifacts/user_logs/std_log.txt"
        stdout.parent.mkdir(parents=True)
        stdout.write_text("finished")
        if name == "child" and available:
            LocalArtifactStore(download_path / "named-outputs/artifacts", "late").save("model", [1])

    sdk.jobs.download.side_effect = download
    monkeypatch.setattr("time.sleep", lambda _: available.append(True))
    result = CliRunner().invoke(cli, ["sync", "late", "--wait"])
    assert result.exit_code == 0, result.output
    assert len(available) == 1
    assert store.load_run("late")["cloud_sync_complete"]
    assert store.list_assets(run_id="late")[0]["name"] == "model"


def test_enterprise_adapter_submits_native_graph_and_records_run(local_ui, monkeypatch):
    pytest.importorskip("azure.ai.ml")
    from flowyml import Pipeline, step
    from azure.ai.ml.entities import PipelineJob
    from flowyml.stacks.enterprise.adapters.azureml import AzureMLBackendAdapter

    _, store, _ = local_ui

    @step(outputs=["value"])
    def get_value():
        return 1

    graph = Pipeline.from_steps(get_value, name="enterprise-training")
    config = SimpleNamespace(
        name="stack",
        version="1",
        spec=SimpleNamespace(
            compute=SimpleNamespace(target="registered-cluster"),
            runtime=SimpleNamespace(base_image="flowyml-worker"),
        ),
    )
    context = SimpleNamespace(
        stack=config,
        project_name="training",
        pipeline_name=graph.name,
        run_id="enterprise-local",
        config={"pipeline_module": "pipelines.train:create_pipeline"},
    )
    adapter = AzureMLBackendAdapter(subscription_id="sub", resource_group="rg", workspace_name="ws")
    client = Mock()
    client.jobs.create_or_update.return_value = job("cloud-42", "Queued", kind="pipeline")
    monkeypatch.setattr(adapter, "_get_client", lambda: client)
    monkeypatch.setattr(
        "flowyml.core.project.ProjectManager.get_project",
        lambda *args: SimpleNamespace(metadata_store=store),
    )
    handle = adapter.submit(context, graph)
    native = client.jobs.create_or_update.call_args.args[0]
    assert isinstance(native, PipelineJob)
    assert native.settings.default_compute.endswith("registered-cluster")
    assert handle.run_id == "cloud-42"
    record = store.load_run(context.run_id)
    assert record["remote_job_id"] == handle.run_id and record["steps"]["get_value"]["status"] == "submitted"


def test_failed_parent_waits_for_child_diagnostics(local_ui, monkeypatch):
    client, store, _ = local_ui
    store.save_run(
        "failed-run",
        {
            "run_id": "failed-run",
            "remote_job_id": ARM,
            "status": "running",
            "azureml_nodes": {"unit_0": ["train"], "unit_1": ["publish"]},
            "steps": {"train": {}, "publish": {}},
        },
    )
    parent = job("job-42", "Failed", kind="pipeline")
    parent.error = {"message": "Training failed"}
    child = job("child", "Failed", node="unit_0")
    child.error = {"message": "Invalid input data"}
    sdk = Mock()
    sdk.jobs.get.side_effect = lambda name: parent if name == "job-42" else child
    sdk.jobs.list.side_effect = [[], [child], [child]]
    monkeypatch.setattr(AzureMLOrchestrator, "_client", lambda *_: sdk)
    monkeypatch.setattr("flowyml.ui.backend.cloud_providers.AzureProvider.discover_artifacts", lambda *args: [])
    initial = client.get("/api/runs/failed-run").json()
    assert initial["status"] == "failed" and not initial["cloud_sync_complete"]
    second = client.get("/api/runs/failed-run").json()
    assert not second["cloud_sync_complete"] and second["steps"]["train"]["error"] == "Invalid input data"
    final = client.get("/api/runs/failed-run").json()
    assert final["cloud_sync_complete"] and final["steps"]["publish"]["status"] == "skipped"


@pytest.mark.parametrize("final_state", ["completed", "failed"])
def test_run_follow_streams_through_completion_and_syncs_outputs(local_ui, monkeypatch, final_state):
    from flowyml.ui.backend.cloud_providers import AzureProvider, CloudArtifact, CloudRunInfo, CloudStepInfo

    _, store, _ = local_ui
    store.save_run(
        "attached",
        {
            "run_id": "attached",
            "remote_job_id": ARM,
            "status": "submitted",
            "azureml_nodes": {"unit_0": ["train"]},
            "steps": {"train": {}},
        },
    )
    submit = Mock(return_value={"run_id": "attached", "status": "submitted"})
    monkeypatch.setattr("flowyml.cli.run.run_pipeline", submit)
    import time

    start = time.time()
    elapsed = [0]
    monkeypatch.setattr(time, "time", lambda: start + elapsed[0])

    def status(provider, job_id):
        state = final_state if elapsed[0] else "running"
        child = CloudStepInfo(name="train", cloud_job_name="worker", status=state, success=state == "completed")
        return CloudRunInfo(
            state=state,
            status=state,
            steps={"unit_0": child},
            error="Training data unavailable" if state == "failed" else None,
        )

    def output(provider, run, step, job_id):
        if not step:
            return ""
        return "started worker\n" + ("final worker line\n" if elapsed[0] >= 8 else "")

    artifacts = Mock(return_value=[CloudArtifact(artifact_id="report", name="diagnostics")])
    monkeypatch.setattr(AzureProvider, "get_run_status", status)
    monkeypatch.setattr(AzureProvider, "get_step_logs", output)
    monkeypatch.setattr(AzureProvider, "discover_artifacts", artifacts)
    monkeypatch.setattr(time, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    result = CliRunner().invoke(cli, ["run", "train", "--stack", "azure-training", "--follow"])
    assert result.exit_code == (0 if final_state == "completed" else 1), result.output
    assert result.output.count("started worker") == result.output.count("final worker line") == 1
    if final_state == "failed":
        assert "Training data unavailable" in result.output
    assert submit.call_args.kwargs["stack"] == "azure-training"
    assert store.load_run("attached")["cloud_sync_complete"]
    assert store.list_assets(run_id="attached")[0]["name"] == "diagnostics"
    artifacts.assert_called_once()


def test_previously_synced_command_output_opens_offline(local_ui, monkeypatch):
    from dataclasses import asdict
    from flowyml.ui.backend.cloud_providers import AzureProvider, _job_cache
    from flowyml.utils.run_logs import scope_run_files

    client, store, _ = local_ui
    run = {"run_id": "archived", "remote_job_id": ARM, "status": "completed", "cloud_sync_complete": True}
    store.save_run(run["run_id"], run)
    owned = scope_run_files(run, store)
    payload = _job_cache(owned, "job-42") / "named-outputs" / "report" / "metrics.json"
    payload.parent.mkdir(parents=True)
    payload.write_text('{"accuracy":0.95}')
    monkeypatch.setattr(AzureProvider, "_client", lambda *args: pytest.fail("A cached artifact contacted Azure"))
    (artifact,) = AzureProvider().discover_artifacts(owned, run["run_id"])
    row = {**asdict(artifact), "type": artifact.artifact_type, "run_id": run["run_id"]}
    store.save_artifact(artifact.artifact_id, row)
    endpoint = f"/api/assets/{artifact.artifact_id}"
    assert client.get(endpoint + "/content").json() == {"accuracy": 0.95}
    assert client.get(endpoint + "/download").content == payload.read_bytes()
    # A new attempt with the same run ID must use its own recorded outputs.
    store.save_run(run["run_id"], {**run, "run_file_id": "second-attempt"})
    assert client.get(endpoint + "/download").status_code == 404
