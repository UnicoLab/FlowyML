"""Remote SDK followers reconcile the last page before publishing a terminal event."""

import errno
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flowyml.ui.backend.cloud_providers import AzureProvider, CloudRunInfo, CloudStepInfo
from flowyml.ui.backend.log_events import LOG_SETTLE_SECONDS
from flowyml.ui.backend.provider_errors import MAX_PROVIDER_READ_ATTEMPTS, is_retryable_provider_error
from flowyml.ui.backend.run_logs import job_log_messages, read_log_snapshot
from flowyml.utils.config import get_config


@pytest.fixture
def clock(tmp_path, monkeypatch):
    from flowyml.utils.config import reset_config

    monkeypatch.chdir(tmp_path)
    reset_config()
    origin = time.time()
    now = [origin]
    waits = []

    def advance(seconds):
        waits.append(seconds)
        assert len(waits) < 70, "SDK did not resolve a stable terminal result"
        now[0] += seconds

    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(time, "sleep", advance)
    yield waits
    reset_config()


def terminal(steps=None):
    return CloudRunInfo(state="Done", status="completed", end_time="2020-01-01T00:00:00Z", steps=steps or {})


class HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = SimpleNamespace(status_code=status)


@pytest.mark.parametrize(
    ("platform", "job"),
    [
        ("aws_batch", "batch-1"),
        ("sagemaker", "arn:aws:sagemaker:us-west-2:123:training-job/train"),
        ("azure_ml", "azure-worker"),
        ("vertex_ai", "projects/p/locations/us/customJobs/12"),
        ("databricks", 83),
    ],
)
def test_sdk_follow_recovers_status_and_logs_preserving_crlf_and_late_content(clock, platform, job):
    provider = Mock()
    statuses = iter([TimeoutError("status endpoint"), CloudRunInfo(state="Active", status="running")])

    def status(_):
        value = next(statuses, terminal())
        if isinstance(value, Exception):
            raise value
        return value

    provider.get_run_status.side_effect = status
    calls = []
    final_attempts = []

    def logs(run, step, remote_job_id):
        assert step is None and remote_job_id == job
        calls.append(time.time())
        if len(calls) == 1:
            raise HttpError(503)
        if len(calls) == 2:
            return "first\r"
        if (
            run.get("cloud_terminal_observed_at")
            and time.time() >= run["cloud_terminal_observed_at"] + LOG_SETTLE_SECONDS
        ):
            final_attempts.append(time.time())
            if len(final_attempts) == 1:
                raise TimeoutError("last cloud page")
            return "first\r\nlate line\nfinal fragment"
        return "first\r\nlate li"

    provider.get_step_logs.side_effect = logs
    events = list(job_log_messages(provider, job, {"platform": platform}, interval=2))
    assert [event["message"] for event in events] == ["first", "late line", "final fragment", "Job completed"]
    assert [event["is_finished"] for event in events] == [False, False, False, True]
    assert len(final_attempts) == 2


def test_terminal_partial_line_waits_for_every_task_channel(clock):
    provider = Mock()
    provider.get_run_status.return_value = terminal(
        {"fit": CloudStepInfo("fit", cloud_job_name="41", status="completed")},
    )
    calls = {None: 0, "fit": 0}

    def logs(_, name, __):
        calls[name] += 1
        if name is None:
            return "root partial" if calls[name] == 1 else "root partial completed\n"
        if calls[name] == 1:
            raise HttpError(429)
        return "task done"

    provider.get_step_logs.side_effect = logs
    events = list(job_log_messages(provider, "40", {"platform": "databricks"}, interval=2))
    assert [(e.get("step"), e["message"]) for e in events] == [
        (None, "root partial completed"),
        ("fit", "task done"),
        (None, "Job completed"),
    ]
    assert len(clock) == 1


@pytest.mark.parametrize(
    ("phase", "error", "retryable"),
    [
        ("status", HttpError(403), False),
        ("status", TimeoutError("offline"), True),
        ("logs", ValueError("invalid workspace"), False),
        ("logs", HttpError(500), True),
    ],
)
@pytest.mark.parametrize("follow", [False, True])
def test_one_shot_errors_and_bounded_follow_failures(clock, phase, error, retryable, follow):
    provider = Mock()
    provider.get_run_status.return_value = terminal()
    operation = provider.get_run_status if phase == "status" else provider.get_step_logs
    operation.side_effect = error
    events = []
    with pytest.raises(Exception, match=str(error)):
        for event in job_log_messages(provider, "failure", {"platform": "aws_batch"}, interval=2 if follow else None):
            events.append(event)
    attempts = MAX_PROVIDER_READ_ATTEMPTS if retryable and follow else 1
    assert operation.call_count == attempts and len(clock) == attempts - 1
    assert not events


def test_missing_status_is_bounded_and_one_shot_fails_immediately(clock):
    provider = Mock()
    provider.get_run_status.return_value = None
    with pytest.raises(RuntimeError, match="No status"):
        list(job_log_messages(provider, "missing", {"platform": "aws_batch"}))
    assert not clock
    with pytest.raises(RuntimeError, match="No status"):
        list(job_log_messages(provider, "missing", {"platform": "aws_batch"}, interval=1))
    assert len(clock) == MAX_PROVIDER_READ_ATTEMPTS - 1


def test_cached_terminal_read_has_an_honest_diagnostic_and_is_retried(clock):
    provider = Mock()
    provider.get_step_logs.side_effect = ["cached\n", TimeoutError(), PermissionError("forbidden"), "cached\nlast\n"]
    run = {"run_id": "job", "remote_job_id": "cloud-id", "platform": "azure_ml", "status": "running"}
    assert read_log_snapshot(run, None, provider).text == "cached\n"
    run["status"] = "completed"
    transient = read_log_snapshot(run, None, provider)
    assert (transient.text, transient.error, transient.finished, transient.retryable) == (
        "cached\n",
        "TimeoutError",
        False,
        True,
    )
    denied = read_log_snapshot(run, None, provider)
    assert denied.error == "forbidden" and not denied.finished and not denied.retryable
    final = read_log_snapshot(run, None, provider)
    assert final.text == "cached\nlast\n" and final.finished and final.error is None


def test_azure_archive_without_a_verified_final_read_cannot_hide_a_refresh_failure(clock, monkeypatch):
    provider = AzureProvider()
    run = {"run_id": "local", "remote_job_id": "child", "platform": "azure_ml", "status": "completed"}
    archive = get_config().runs_dir / "local/azureml/child/artifacts/user_logs/std_log.txt"
    archive.parent.mkdir(parents=True)
    archive.write_text("archived\n")
    refresh = Mock(side_effect=TimeoutError("azure offline"))
    monkeypatch.setattr(provider, "_refresh_logs", refresh)
    stale = read_log_snapshot(run, None, provider)
    assert stale.text == "archived\n" and stale.retryable and not stale.finished and stale.error == "azure offline"
    refresh.side_effect = lambda *args, **kwargs: archive.write_text("archived\nlast\n")
    final = read_log_snapshot(run, None, provider)
    assert final.text == "archived\nlast\n" and final.finished and not final.error


def test_offline_one_shot_uses_only_a_synchronized_archive_and_leaves_the_follow_unverified(clock, monkeypatch):
    provider = AzureProvider()
    run = {
        "run_id": "job",
        "remote_job_id": "parent",
        "platform": "azure_ml",
        "status": "completed",
        "cloud_sync_complete": True,
        "steps": {"train": {"cloud_job_name": "worker"}},
    }
    root = get_config().runs_dir / "job"
    archive = root / "azureml/worker/artifacts/user_logs/std_log.txt"
    live = root / "azureml-live/worker/user_logs/std_log.txt"
    live.parent.mkdir(parents=True)
    live.write_text("partial")
    refresh = Mock(side_effect=TimeoutError("azure offline"))
    monkeypatch.setattr(provider, "_refresh_logs", refresh)
    partial = read_log_snapshot(run, "train", provider, prefer_archive=True)
    assert partial.error == "azure offline" and partial.retryable and not partial.finished
    archive.parent.mkdir(parents=True)
    archive.write_text("partial done\n")
    offline = read_log_snapshot(run, "train", provider, prefer_archive=True)
    assert offline.text == "partial done\n" and offline.finished and not offline.error
    assert refresh.call_count == 1
    strict = read_log_snapshot(run, "train", provider)
    assert strict.error == "azure offline" and strict.retryable and not strict.finished
    assert refresh.call_count == 2


def test_native_azure_log_entrypoints_handle_sdk_client_bootstrap_failure(clock, monkeypatch):
    from flowyml.stacks.azure import AzureMLOrchestrator

    orchestrator = AzureMLOrchestrator(subscription_id="sub", resource_group="rg", workspace_name="ws")
    bootstrap = Mock(side_effect=[TimeoutError("first client"), TimeoutError("follow client"), object()])
    monkeypatch.setattr(orchestrator, "_client", bootstrap)
    monkeypatch.setattr(AzureProvider, "get_run_status", lambda self, job: terminal())
    monkeypatch.setattr(AzureProvider, "get_step_logs", lambda *args: "hello\n")
    with pytest.raises(TimeoutError, match="first client"):
        orchestrator.get_run_logs("azure-parent")
    assert not clock
    assert [event["message"] for event in orchestrator.stream_logs("azure-parent", poll_interval=1)] == [
        "hello",
        "Job completed",
    ]
    assert clock == [1] and bootstrap.call_count == 3


def test_sdk_terminal_snapshot_and_task_attempt_survive_stale_status(clock):
    provider = Mock()
    scope = {"platform": "databricks", "steps": {"train": {}}}
    finished = terminal({"train": CloudStepInfo("train", status="completed", cloud_job_name="200")})
    stale = CloudRunInfo(
        state="Active",
        status="running",
        steps={
            "train": CloudStepInfo("train", status="running", cloud_job_name="200"),
        },
    )
    provider.get_run_status.side_effect = [finished, stale]
    cloud_states = []

    def logs(run, name, job):
        cloud_states.append((run["status"], run["steps"]["train"]["status"]))
        if name is None and len(cloud_states) == 1:
            raise TimeoutError("final page")
        return "task\n" if name else ""

    provider.get_step_logs.side_effect = logs
    events = list(job_log_messages(provider, 101, scope, interval=1))
    assert cloud_states and all(state == ("completed", "completed") for state in cloud_states)
    assert [event["message"] for event in events] == ["task", "Job completed"]
    assert events[-1]["timestamp"] == finished.end_time
    assert scope["steps"] == {"train": {}}


def test_follow_flushes_unterminated_line_when_task_attempt_is_replaced(clock):
    provider = Mock()
    first = CloudStepInfo("task", status="running", cloud_job_name="1", start_time="2020-01-01T00:00:00Z")
    second = CloudStepInfo("task", status="completed", cloud_job_name="2", start_time="2020-01-01T00:01:00Z")
    states = iter([CloudRunInfo(state="Active", status="running", steps={"task": first})])
    provider.get_run_status.side_effect = lambda _: next(states, terminal({"task": second}))

    def logs(run, step, job):
        if not step:
            return ""
        return "interrupted" if run["steps"][step]["cloud_job_name"] == "1" else "new worker\n"

    provider.get_step_logs.side_effect = logs
    events = list(job_log_messages(provider, "100", {"platform": "databricks"}, interval=2))
    assert [event["message"] for event in events] == ["interrupted", "new worker", "Job completed"]


def test_follow_ends_with_an_error_when_a_terminal_job_never_publishes_final_task_state(clock):
    provider = Mock()
    provider.get_run_status.return_value = terminal(
        {"task": CloudStepInfo("task", status="running", cloud_job_name="2")},
    )
    provider.get_step_logs.return_value = "known output\n"
    events = []
    with pytest.raises(RuntimeError, match="Final task status unavailable"):
        for event in job_log_messages(provider, "100", {"platform": "databricks"}, interval=2):
            events.append(event)
    assert events and not any(event["is_finished"] for event in events)
    assert sum(clock) == LOG_SETTLE_SECONDS + 2 * (MAX_PROVIDER_READ_ATTEMPTS - 1)


def test_reused_cloud_snapshot_preserves_a_split_crlf(clock):
    provider = Mock()
    provider.get_step_logs.return_value = "fragment\r"
    run = {"run_id": "crlf", "remote_job_id": "job", "platform": "aws_batch", "status": "running"}
    assert read_log_snapshot(run, None, provider).text == "fragment\r"
    assert read_log_snapshot(run, None, provider).text == "fragment\r"
    assert provider.get_step_logs.call_count == 1


def test_vertex_custom_follower_reconciles_final_page_and_keeps_native_event_fields(clock, monkeypatch):
    logging = pytest.importorskip("google.cloud.logging")
    from flowyml.core.execution_status import ExecutionStatus
    from flowyml.stacks.gcp import VertexAIOrchestrator

    orchestrator = VertexAIOrchestrator(project_id="p")
    states = iter([TimeoutError("brief outage")])

    def status(_):
        value = next(states, ExecutionStatus.COMPLETED)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(orchestrator, "get_run_status", status)
    client = Mock()
    monkeypatch.setattr(logging, "Client", lambda **options: client)
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    first = SimpleNamespace(timestamp=stamp, severity="INFO", payload="begin", log_name="job", insert_id="first")
    late = SimpleNamespace(timestamp=stamp, severity="WARNING", payload="late", log_name="job", insert_id="last")
    full_scans = []

    def entries(**options):
        yield first
        if "receiveTimestamp" not in options["filter_"]:
            full_scans.append(time.time())
            if len(full_scans) == 2:
                raise TimeoutError("interrupted final page")
            if len(full_scans) == 3:
                yield late

    client.list_entries.side_effect = entries
    events = list(orchestrator.stream_logs("projects/p/locations/us/customJobs/42", poll_interval=2))
    assert [event["message"] for event in events] == ["begin", "late", "Job completed with status: COMPLETED"]
    assert len(full_scans) == 3 and sum(event["is_finished"] for event in events) == 1
    assert events[1]["timestamp"] == stamp.isoformat() and events[1]["severity"] == "WARNING"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (HttpError(408), True),
        (HttpError(429), True),
        (HttpError(502), True),
        (HttpError(404), False),
        (HttpError(401), False),
        (ConnectionResetError(), True),
        (OSError(errno.ENETUNREACH, "no route"), True),
        (OSError(errno.ENOSPC, "disk full"), False),
        (FileNotFoundError("missing config"), False),
        (ValueError("invalid scope"), False),
        (RuntimeError("unsupported operation"), False),
    ],
)
def test_provider_error_classification_survives_sanitized_wrappers(error, expected):
    try:
        try:
            raise error
        except Exception:
            raise RuntimeError("provider request failed") from None
    except RuntimeError as outer:
        assert is_retryable_provider_error(outer) is expected


def test_structured_sdk_throttling_auth_and_transport_signals():
    boto = pytest.importorskip("botocore.exceptions")
    azure = pytest.importorskip("azure.core.exceptions")
    google = pytest.importorskip("google.api_core.exceptions")
    for code, expected in [("ThrottlingException", True), ("ValidationException", False)]:
        err = boto.ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": 400}}, "List")
        assert is_retryable_provider_error(err) is expected
    assert is_retryable_provider_error(azure.ServiceRequestError("connection"))
    assert not is_retryable_provider_error(azure.ClientAuthenticationError("credentials"))
    assert is_retryable_provider_error(google.ServiceUnavailable("unavailable"))
    assert not is_retryable_provider_error(google.Forbidden("denied"))


def test_sdk_errors_with_only_a_grpc_status_or_databricks_http_subclass():
    grpc = pytest.importorskip("grpc")
    db = pytest.importorskip("databricks.sdk.errors")
    for code, retryable in [(grpc.StatusCode.UNAVAILABLE, True), (grpc.StatusCode.UNAUTHENTICATED, False)]:
        error = grpc.RpcError()
        error.code = lambda: code
        assert is_retryable_provider_error(error) is retryable
    assert is_retryable_provider_error(db.TooManyRequests("wait"))
    assert is_retryable_provider_error(db.TemporarilyUnavailable("unavailable"))
    assert not is_retryable_provider_error(db.PermissionDenied("denied"))
    assert not is_retryable_provider_error(db.InvalidParameterValue("bad workspace"))
