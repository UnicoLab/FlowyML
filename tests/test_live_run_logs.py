"""Log delivery across local workers, native cloud resources and reconnecting clients."""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flowyml.cli.main import cli
from flowyml.core.executor import LogCapture, _capture_streams
from flowyml.ui.backend import cloud_providers as cloud
from flowyml.ui.backend.routers import runs
from flowyml.ui.backend.run_logs import log_channels, log_delta, read_log
from flowyml.utils.config import get_config
from flowyml.utils.run_logs import step_log_path


def test_sagemaker_reads_each_pipeline_page_and_all_matching_workers(tmp_path, monkeypatch):
    boto3 = pytest.importorskip("boto3")
    monkeypatch.chdir(tmp_path)
    arn = "arn:aws:sagemaker:eu-west-2:123456789012:pipeline/train/execution/abc"
    job = "arn:aws:sagemaker:eu-west-2:123456789012:processing-job/abc-2"
    sm, logs = Mock(), Mock()
    monkeypatch.setattr(
        boto3,
        "client",
        lambda service, region_name: (
            {"sagemaker": sm, "logs": logs}[service] if region_name == "eu-west-2" else pytest.fail("unexpected region")
        ),
    )
    sm.describe_pipeline_execution.return_value = {"PipelineExecutionStatus": "Executing"}
    sm.get_paginator.return_value.paginate.return_value = [
        {"PipelineExecutionSteps": []},
        {
            "PipelineExecutionSteps": [
                {"StepName": "prep", "StepStatus": "Executing", "Metadata": {"ProcessingJob": {"Arn": job}}},
            ],
        },
    ]
    provider = cloud.detect_provider({"remote_job_id": arn})
    info = provider.get_run_status(arn)
    assert info.steps["prep"].cloud_job_name == job
    sm.get_paginator.assert_called_with("list_pipeline_execution_steps")
    logs.get_paginator.return_value.paginate.return_value = [
        {"events": [{"timestamp": 1, "message": "worker A", "eventId": "a"}]},
        {"events": []},
        {
            "events": [
                {"timestamp": 1, "message": "worker A", "eventId": "a"},
                {"timestamp": 2, "message": "worker B", "eventId": "b"},
            ],
        },
    ]
    run = {"run_id": "local", "remote_job_id": arn, "status": "running", "steps": {"prep": {"cloud_job_name": job}}}
    output, source, error = read_log(run, "prep", provider)
    assert source == "cloud_logging" and not error
    assert output.count("worker A") == output.count("worker B") == 1
    query = logs.get_paginator.return_value.paginate.call_args.kwargs
    assert (query["logGroupName"], query["logStreamNamePrefix"]) == ("/aws/sagemaker/ProcessingJobs", "abc-2/")
    run.update(status="completed")
    logs.get_paginator.return_value.paginate.side_effect = RuntimeError("CloudWatch unavailable")
    saved, _, error = read_log(run, "prep", provider)
    assert saved == output and error == "CloudWatch unavailable"


def test_sagemaker_training_and_batch_retry_streams(tmp_path, monkeypatch):
    boto3 = pytest.importorskip("boto3")
    monkeypatch.chdir(tmp_path)
    clients = {key: Mock() for key in ("sagemaker", "logs", "batch")}

    def client(service, *, region_name):
        assert region_name == "eu-central-1"
        return clients[service]

    monkeypatch.setattr(boto3, "client", client)
    clients["sagemaker"].describe_training_job.return_value = {"TrainingJobStatus": "InProgress"}
    clients["logs"].get_paginator.return_value.paginate.return_value = [{"events": []}]
    run = {
        "run_id": "abc",
        "remote_job_id": "train-42",
        "platform": "sagemaker",
        "region": "eu-central-1",
        "steps": {"one": {}, "two": {}},
    }
    provider = cloud.detect_provider(run)
    assert provider.get_run_status("train-42").status == "running"
    provider.get_step_logs(run, None, "train-42")
    query = clients["logs"].get_paginator.return_value.paginate.call_args.kwargs
    assert (query["logGroupName"], query["logStreamNamePrefix"]) == ("/aws/sagemaker/TrainingJobs", "train-42/")
    assert log_channels(run) == [None]

    run.update(platform="aws_batch", remote_job_id="batch-42")
    batch = cloud.detect_provider(run)
    clients["batch"].describe_jobs.return_value = {
        "jobs": [
            {
                "status": "SUCCEEDED",
                "startedAt": 1000,
                "stoppedAt": 3000,
                "attempts": [{"container": {"logStreamName": "first"}}],
                "container": {
                    "logStreamName": "second",
                    "logConfiguration": {"options": {"awslogs-group": "configured-group"}},
                },
            },
        ],
    }
    assert batch.get_run_status("batch-42").duration == 2
    batch.get_step_logs(run, "one", "batch-42")
    query = clients["logs"].get_paginator.return_value.paginate.call_args.kwargs
    assert (query["logGroupName"], query["logStreamNames"]) == ("configured-group", ["first", "second"])
    assert log_channels(run) == [None]


@pytest.mark.parametrize("custom", [False, True])
def test_vertex_log_queries_use_job_scope_and_cross_the_first_500_entries(tmp_path, monkeypatch, custom):
    aiplatform = pytest.importorskip("google.cloud.aiplatform")
    gcp_logging = pytest.importorskip("google.cloud.logging")
    from google.cloud.aiplatform_v1.types import PipelineTaskDetail, PipelineTaskExecutorDetail

    monkeypatch.chdir(tmp_path)
    root = "projects/123/locations/europe-west4/"
    parent, child = root + "pipelineJobs/pipe-2", root + "customJobs/1234"
    api = aiplatform.CustomJob if custom else aiplatform.PipelineJob
    task = PipelineTaskDetail(
        task_id=17,
        task_name="flowyml-step-group",
        state="RUNNING",
        executor_detail=PipelineTaskExecutorDetail(container_detail={"main_job": child}),
    )
    monkeypatch.setattr(
        api,
        "get",
        Mock(
            return_value=SimpleNamespace(
                state=SimpleNamespace(name="JOB_STATE_RUNNING" if custom else "PIPELINE_STATE_RUNNING"),
                task_details=[] if custom else [task],
            ),
        ),
    )
    job = child if custom else parent
    provider = cloud.detect_provider({"remote_job_id": job})
    info = provider.get_run_status(job)
    assert info.status == "running"
    if not custom:
        assert info.steps["flowyml-step-group"].cloud_job_name == child
    client = Mock()
    monkeypatch.setattr(gcp_logging, "Client", Mock(return_value=client))
    now = datetime.now(timezone.utc)
    client.list_entries.return_value = [
        SimpleNamespace(timestamp=now, log_name="worker", insert_id=str(i), payload=f"output {i}") for i in range(510)
    ]
    run = {
        "run_id": "local",
        "status": "running",
        "steps": {"train": {"cloud_group": "flowyml-step-group", "cloud_task_id": "17", "cloud_job_name": child}},
    }
    output = provider.get_step_logs(run, "train", job)
    assert len(output.splitlines()) == 510 and "output 509" in output
    query = client.list_entries.call_args.kwargs
    assert 'resource.labels.job_id="1234"' in query["filter_"]
    assert (
        'resource.labels.pipeline_job_id="pipe-2"' in query["filter_"]
        if not custom
        else "pipeline_job_id" not in query["filter_"]
    )
    assert "max_results" not in query
    gcp_logging.Client.assert_called_with(project="123")


@pytest.mark.anyio
async def test_live_feed_resume_rotation_and_final_delivery(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = {"run_id": "run", "status": "running", "steps": {"work": {}}}
    monkeypatch.setattr(runs, "_find_run", lambda *args: (state, None))
    path = step_log_path(get_config().runs_dir, "run", "work")
    path.parent.mkdir(parents=True)
    path.write_text("first 🌍\n")
    from starlette.requests import Request

    request = Request({"type": "http", "headers": []})

    async def connected():
        return False

    monkeypatch.setattr(request, "is_disconnected", connected)
    response = await runs.stream_run_logs("run", request, step="work")
    reader = response.body_iterator
    first = await anext(reader)
    assert json.loads(first.split("data: ")[1])["logs"] == "first 🌍\n"
    position = first.splitlines()[0].removeprefix("id: ")
    await reader.aclose()

    with path.open("a") as f:
        f.write("second\n")
    state["status"] = "completed"
    app = FastAPI()
    app.include_router(runs.router, prefix="/api/runs")
    with TestClient(app) as client:
        route = "/api/runs/run/logs/stream?step=work"
        resumed = client.get(route, headers={"Last-Event-ID": position})
        assert resumed.headers["content-type"].startswith("text/event-stream")
        update = json.loads(resumed.text.split("data: ")[1])
        assert (update["logs"], update["finished"], update["reset"]) == ("second\n", True, False)
        path.write_text("replacement log\n")
        rotated = client.get(route, headers={"Last-Event-ID": position})
        update = json.loads(rotated.text.split("data: ")[1])
        assert update["reset"] and update["logs"] == "replacement log\n"


def test_cli_follow_displays_only_appended_lines(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = {"run_id": "run", "status": "running", "steps": {"work": {}}}
    monkeypatch.setattr("flowyml.cli.monitoring._find_run", lambda _: (state, None))
    path = step_log_path(get_config().runs_dir, "run", "work")
    path.parent.mkdir(parents=True)
    path.write_text("earlier\nfirst 🌍\n")

    def finish(_):
        with path.open("a") as f:
            f.write("second\n")
        state["status"] = "completed"

    with patch("time.sleep", finish):
        result = CliRunner().invoke(cli, ["logs", "run", "--step", "work", "--tail", "1", "--follow"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "first 🌍\nsecond\n"
    assert log_delta("rewritten", 200)["reset"]


def test_concurrent_local_steps_keep_independent_stdout_and_stderr():
    before = sys.stdout, sys.stderr
    barrier = threading.Barrier(2)

    def write(label):
        capture = LogCapture()
        with _capture_streams(capture):
            print(label, end=" ")
            barrier.wait(timeout=3)
            print("error", file=sys.stderr)
        return "".join(capture.get_and_clear())

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(write, ("first", "second"))) == ["first error\n", "second error\n"]
    assert (sys.stdout, sys.stderr) == before


def test_databricks_adapter_follows_task_run_ids(monkeypatch, tmp_path):
    pytest.importorskip("databricks.sdk")
    from databricks.sdk.service.jobs import Run, RunTask, RunState, RunLifeCycleState, RunResultState, RunOutput
    from flowyml.stacks.enterprise.adapters.databricks import DatabricksBackendAdapter

    monkeypatch.chdir(tmp_path)
    active = RunState(life_cycle_state=RunLifeCycleState.RUNNING)
    done = RunState(life_cycle_state=RunLifeCycleState.TERMINATED, result_state=RunResultState.SUCCESS)
    job = Run(
        run_id=10,
        run_page_url="https://example.invalid/job",
        state=active,
        tasks=[RunTask(task_key="train", run_id=11, state=active)],
    )
    client = Mock()
    client.config.host = "https://example.invalid"
    client.jobs.get_run.return_value = job
    import time

    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    client.jobs.get_run_output.side_effect = lambda _: RunOutput(logs="one\ntwo\n" if job.state == done else "one\n")
    adapter = DatabricksBackendAdapter()
    monkeypatch.setattr(adapter, "_get_client", lambda: client)

    def finish(seconds):
        now[0] += seconds
        job.state = done
        job.tasks[0].state = done

    with patch("time.sleep", finish):
        output = list(adapter.logs("10"))
    assert [line for line in output if line.startswith("[train]")] == ["[train] one", "[train] two"]
    assert {call.args for call in client.jobs.get_run_output.call_args_list} == {(11,)}


def test_local_log_survives_closed_dashboard(monkeypatch, tmp_path):
    from flowyml import Pipeline, step
    import requests

    monkeypatch.chdir(tmp_path)

    def offline(*args, **kwargs):
        raise requests.ConnectionError("dashboard is closed")

    monkeypatch.setattr(requests, "post", offline)

    @step
    def write():
        print("first line")
        print("diagnostic", file=sys.stderr)
        raise ValueError("worker failed")

    pipeline = Pipeline.from_steps(write, name="local-logs", enable_cache=False, enable_experiment_tracking=False)
    result = pipeline.run()
    output, source, error = read_log({"run_id": result.run_id}, "write")
    assert result.state == "failed"
    assert source == "local" and error is None
    assert "first line\ndiagnostic\n" in output and "ValueError: worker failed" in output


def test_terminal_output_preserves_new_lines_after_late_events():
    from flowyml.ui.backend.run_logs import appended_text

    assert appended_text("one\nthree\n", "one\ntwo\nthree\nfour\n") == "two\nfour\n"
    assert appended_text("abc", "abcdef") == "def"


def test_batch_submit_preserves_definition_command_and_converts_memory():
    from flowyml.stacks.aws import AWSBatchOrchestrator
    from flowyml.stacks.components import DockerConfig, ResourceConfig

    batch = AWSBatchOrchestrator(job_definition="definition", job_queue="queue")
    client = Mock()
    client.submit_job.return_value = {"jobId": "cloud-42"}
    pipe = SimpleNamespace(name="train", _source_module="pipelines.train:create_pipeline")
    with patch.object(batch, "_client", return_value=client):
        result = batch.run_pipeline(
            pipe,
            "local-42",
            resources=ResourceConfig(cpu="2", memory="1.5Gi"),
            docker_config=DockerConfig(image="worker"),
        )
        sent = client.submit_job.call_args.kwargs["containerOverrides"]
        assert "command" not in sent
        assert sent["resourceRequirements"] == [{"type": "VCPU", "value": "2"}, {"type": "MEMORY", "value": "1536"}]
        assert dict((v["name"], v["value"]) for v in sent["environment"])["FLOWYML_RUN_ID"] == "local-42"
        assert result.job_id == "cloud-42"
        batch.run_pipeline(
            pipe,
            "local-42",
            docker_config=DockerConfig(image="worker", command=["trainer"], args=["--verbose"]),
        )
        assert client.submit_job.call_args.kwargs["containerOverrides"]["command"] == ["trainer", "--verbose"]


def test_running_local_step_is_selectable_before_finishing(monkeypatch, tmp_path):
    from flowyml import Pipeline, step
    from flowyml.core.executor import MonitorThread

    monkeypatch.chdir(tmp_path)
    entered, finish = threading.Event(), threading.Event()

    @step
    def working():
        print("worker is live")
        entered.set()
        assert finish.wait(timeout=10)

    pipeline = Pipeline.from_steps(working, name="live-local", enable_cache=False, enable_experiment_tracking=False)
    monkeypatch.setattr(runs, "_iter_metadata_stores", lambda: [(None, pipeline.metadata_store)])
    original_init = MonitorThread.__init__

    def start_fast(self, *args, **kwargs):
        original_init(self, *args, **kwargs, interval=0.03)

    monkeypatch.setattr(MonitorThread, "__init__", start_fast)
    monkeypatch.setattr("requests.post", Mock(side_effect=ConnectionError("offline")))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(pipeline.run, run_id="live", auto_start_ui=False)
        try:
            assert entered.wait(timeout=7)
            state = pipeline.metadata_store.load_run("live")
            assert state["steps"]["working"]["status"] == "running"
            app = FastAPI()
            app.include_router(runs.router, prefix="/api/runs")
            with TestClient(app) as client:
                from time import monotonic, sleep

                deadline = monotonic() + 4
                while monotonic() < deadline:
                    payload = client.get("/api/runs/live/logs/tail", params={"step": "working"}).json()
                    # print writes its text and trailing newline separately. A live
                    # reader can see either prefix between the worker's flushes.
                    assert "worker is live\n".startswith(payload["logs"])
                    if payload["logs"].endswith("\n"):
                        break
                    sleep(0.03)
                assert payload["logs"] == "worker is live\n" and not payload["finished"]
                assert client.get("/api/runs/absent/logs/stream").status_code == 404
        finally:
            finish.set()
        assert future.result(timeout=10).success


def test_local_log_includes_preconfigured_console_logger():
    import logging

    logger = logging.getLogger("test-console")
    handler = logging.StreamHandler(sys.stderr)
    original = handler.stream
    with patch.object(logger, "handlers", [handler]), patch.object(logger, "propagate", False):
        capture = LogCapture()
        with _capture_streams(capture):
            logger.warning("diagnostic from a library")
    assert "".join(capture.get_and_clear()) == "diagnostic from a library\n"
    assert handler.stream is original
