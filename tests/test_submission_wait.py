"""Remote submission handles enforce local deadlines without starting duplicate waits."""

import math
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flowyml.core.execution_status import ExecutionStatus
from flowyml.core.submission_result import SubmissionResult
from flowyml.stacks.aws import AWSBatchOrchestrator


@pytest.mark.parametrize("polling", [False, True])
def test_timeout_detaches_from_one_blocked_read_and_reconnects(polling):
    entered, finish = Event(), Event()
    context = ContextVar("submission-context")
    context.set("project")

    def read():
        assert context.get() == "project"
        entered.set()
        assert finish.wait(3)
        return "Completed"

    callback = Mock(side_effect=read)
    handle = SubmissionResult("slow", poll_status=callback) if polling else SubmissionResult("slow", callback)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            start = time.monotonic()
            with pytest.raises(TimeoutError, match="slow"):
                handle.wait(timeout=0.08)
            assert time.monotonic() - start < 1 and entered.is_set()
            waiting = pool.submit(handle.wait)
            with pytest.raises(TimeoutError, match="slow"):
                handle.wait(timeout=0.02)
        finally:
            finish.set()
        assert waiting.result(timeout=2) is None
    handle.wait(timeout=0)
    assert callback.call_count == 1


def test_polling_stops_at_deadline_then_resumes_after_detach():
    status = Mock(return_value=ExecutionStatus.RUNNING)
    native_wait = Mock(side_effect=AssertionError("bounded waits should make individual reads"))
    handle = SubmissionResult("remote", native_wait, poll_status=status, poll_interval=30)
    with pytest.raises(TimeoutError):
        handle.wait(timeout=0.05)
    assert status.call_count == 1
    status.return_value = ExecutionStatus.COMPLETED
    handle.wait(timeout=1)
    handle.wait()
    assert status.call_count == 2
    native_wait.assert_not_called()


def test_zero_and_invalid_timeouts_do_not_start_work():
    callback = Mock()
    handle = SubmissionResult("queued", callback)
    with pytest.raises(TimeoutError, match="queued"):
        handle.wait(timeout=0)
    for invalid in (-1, math.nan, math.inf):
        with pytest.raises(ValueError):
            handle.wait(timeout=invalid)
    callback.assert_not_called()
    handle.wait()
    handle.wait(timeout=0)
    callback.assert_called_once_with()


@pytest.mark.parametrize("state", ["Failed", "Canceled", "cancelled", ExecutionStatus.STOPPED])
def test_terminal_failure_is_observed_by_every_waiter(state):
    poll = Mock(side_effect=["CancelRequested", state])
    handle = SubmissionResult("training", poll_status=poll, poll_interval=0.002)
    for timeout in (2, 0, None):
        with pytest.raises(RuntimeError, match="training.*status"):
            handle.wait(timeout=timeout)
    assert poll.call_count == 2


def test_transient_reads_recover_but_permissions_fail_immediately():
    poll = Mock(side_effect=[TimeoutError("read timed out"), "NotResponding", ConnectionError(), "Completed"])
    SubmissionResult("recovering", poll_status=poll, poll_interval=0.001).wait(timeout=2)
    assert poll.call_count == 4
    for error, expected in [(PermissionError("denied"), 1), (TimeoutError("transport timeout"), 4)]:
        poll = Mock(side_effect=error)
        with pytest.raises(type(error), match=str(error)):
            SubmissionResult("job", poll_status=poll, poll_interval=0.001).wait(timeout=2)
        assert poll.call_count == expected


def test_bounded_batch_wait_reads_the_submitted_job_once(monkeypatch):
    orchestrator = AWSBatchOrchestrator(job_definition="definition", job_queue="queue")
    client = Mock()
    client.submit_job.return_value = {"jobId": "cloud-id"}
    client.describe_jobs.return_value = {"jobs": [{"status": "FAILED"}]}
    monkeypatch.setattr(orchestrator, "_client", lambda: client)
    result = orchestrator.run_pipeline(SimpleNamespace(name="train"), "local-id")
    with pytest.raises(RuntimeError, match="cloud-id.*status"):
        result.wait(timeout=1)
    client.describe_jobs.assert_called_once_with(jobs=["cloud-id"])
    assert client.submit_job.call_count == 1
    with pytest.raises(RuntimeError, match="cloud-id.*status"):
        result.wait_for_completion()
    assert client.describe_jobs.call_count == 1


def test_batch_status_read_can_reconnect_after_missing_job(monkeypatch):
    orchestrator = AWSBatchOrchestrator(job_definition="definition", job_queue="queue")
    client = Mock()
    client.submit_job.return_value = {"jobId": "cloud-id"}
    client.describe_jobs.side_effect = [{"jobs": []}, {"jobs": [{"status": "FAILED", "isTerminated": True}]}]
    monkeypatch.setattr(orchestrator, "_client", lambda: client)
    result = orchestrator.run_pipeline(SimpleNamespace(name="train"), "local-id")
    with pytest.raises(RuntimeError, match="was not found"):
        result.wait(timeout=1)
    with pytest.raises(RuntimeError, match="cancelled|CANCELLED"):
        result.wait(timeout=1)
    assert client.describe_jobs.call_count == 2


@pytest.mark.parametrize(
    ("resource", "kind", "value"),
    [
        ("customJobs", "CustomJob", "JOB_STATE_RUNNING"),
        ("pipelineJobs", "PipelineJob", "PIPELINE_STATE_RUNNING"),
    ],
)
def test_vertex_reconnect_for_status_details_and_stop(monkeypatch, resource, kind, value):
    aiplatform = pytest.importorskip("google.cloud.aiplatform")
    from flowyml.stacks.gcp import VertexAIOrchestrator

    job_id = f"projects/recorded/locations/europe-west4/{resource}/123"
    job = SimpleNamespace(
        resource_name=job_id,
        state=SimpleNamespace(name=value),
        error=None,
        labels={},
        display_name="training",
        create_time=None,
        start_time=None,
        end_time=None,
        cancel=Mock(),
    )
    lookup = Mock(return_value=job)
    monkeypatch.setattr(getattr(aiplatform, kind), "get", lookup)
    orchestrator = VertexAIOrchestrator(project_id="default-project", region="us-central1")
    assert orchestrator.get_run_status(job_id) is ExecutionStatus.RUNNING
    details = orchestrator.get_run_details(job_id)
    assert (details["state"], details["project"], details["region"]) == (value, "recorded", "europe-west4")
    orchestrator.stop_run(job_id)
    job.cancel.assert_called_once_with()
    assert lookup.call_count == 3
    lookup.assert_called_with(job_id, project="recorded", location="europe-west4")


def test_vertex_native_wait_prints_stream_and_surfaces_failure_reason(monkeypatch, capsys):
    from flowyml.stacks.gcp import VertexAIOrchestrator

    orchestrator = VertexAIOrchestrator(project_id="project")
    job = SimpleNamespace(resource_name="projects/p/locations/us/customJobs/42")
    monkeypatch.setattr(
        orchestrator,
        "stream_logs",
        lambda *_: iter(
            [
                {"message": "last worker message", "is_finished": False},
                {"status": "failed", "is_finished": True},
            ],
        ),
    )
    monkeypatch.setattr(orchestrator, "get_run_details", lambda _: {"error": "worker exited with code 7"})
    with pytest.raises(RuntimeError, match="worker exited with code 7"):
        orchestrator._wait_for_job(job)
    assert "last worker message" in capsys.readouterr().out


def test_vertex_wait_can_finish_when_logging_access_is_unavailable(monkeypatch):
    from flowyml.stacks.gcp import VertexAIOrchestrator

    orchestrator = VertexAIOrchestrator(project_id="project")
    job = SimpleNamespace(resource_name="projects/p/locations/us/customJobs/42")
    monkeypatch.setattr(orchestrator, "stream_logs", Mock(side_effect=PermissionError("logging access denied")))
    poll = Mock(return_value=ExecutionStatus.COMPLETED)
    monkeypatch.setattr(orchestrator, "get_run_status", poll)
    orchestrator._wait_for_job(job)
    poll.assert_called_once_with(job.resource_name)


def test_sagemaker_uses_full_run_identity_and_requested_number_of_instances(monkeypatch):
    from flowyml.stacks.aws import SageMakerOrchestrator
    from flowyml.stacks.components import ResourceConfig

    orchestrator = SageMakerOrchestrator(role_arn="role", output_path="s3://example/result")
    client = Mock()
    monkeypatch.setattr(orchestrator, "_client", lambda: client)
    pipeline = SimpleNamespace(name="training / large model" * 6)
    options = dict(training_image="worker", resources=ResourceConfig(machine_type="ml.p3.8xlarge", gpu_count=4))
    first = orchestrator.run_pipeline(pipeline, "experiment-alpha", **options)
    assert client.create_training_job.call_args.kwargs["ResourceConfig"]["InstanceCount"] == 1
    second = orchestrator.run_pipeline(pipeline, "experiment-beta", instance_count=2, **options)
    assert client.create_training_job.call_args.kwargs["ResourceConfig"]["InstanceCount"] == 2
    assert len(first.job_id) <= 63 and len(second.job_id) <= 63 and first.job_id != second.job_id
    client.describe_training_job.return_value = {"TrainingJobStatus": "Completed"}
    second.wait(timeout=1)
    client.describe_training_job.assert_called_once_with(TrainingJobName=second.job_id)
    assert (
        orchestrator.run_pipeline(pipeline, "experiment-beta", job_name="custom-name", **options).job_id
        == "custom-name"
    )
    with pytest.raises(ValueError, match="instance_count"):
        orchestrator.run_pipeline(pipeline, "experiment-zero", instance_count=0, **options)
    assert client.create_training_job.call_count == 3
