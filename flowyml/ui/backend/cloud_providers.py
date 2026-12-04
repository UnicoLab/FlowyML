"""Multi-cloud observability providers for FlowyML.

Abstracts cloud-specific APIs (status sync, logs, artifacts) behind a
unified interface so the UI backend works identically for GCP, AWS, and Azure.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from uuid import NAMESPACE_URL, uuid5
from urllib.parse import parse_qs, urlsplit
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from flowyml.core.execution_status import TERMINAL_RUN_STATES as TERMINAL

logger = logging.getLogger("flowyml.ui.cloud_providers")


@dataclass
class CloudStepInfo:
    """Normalized step info from any cloud provider."""

    name: str
    status: str  # completed | failed | running | pending
    success: bool = False
    error: str | None = None
    duration: float | None = None
    start_time: str | None = None
    end_time: str | None = None
    cloud_job_name: str | None = None
    cloud_task_id: str | None = None


@dataclass
class CloudRunInfo:
    """Normalized run info from any cloud provider."""

    state: str  # running | completed | failed | cancelled
    status: str  # mapped to flowyml status
    dashboard_url: str = ""
    duration: float | None = None
    end_time: str | None = None
    steps: dict[str, CloudStepInfo] = field(default_factory=dict)
    error: str | None = None
    # None for single jobs. An empty tuple identifies a pipeline whose graph is unavailable.
    pipeline_nodes: tuple[str, ...] | None = None


@dataclass
class CloudArtifact:
    """Normalized artifact from any cloud provider."""

    artifact_id: str
    name: str
    artifact_type: str = "Unknown"
    step: str = "unknown"
    path: str = ""
    size_bytes: int = 0
    materializer: str = "unknown"
    storage: str = "cloud"
    created_at: str | None = None
    properties: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)


class CloudOutputsPendingError(FileNotFoundError):
    """A provider confirmed a worker but has not published its expected outputs yet."""


class CloudProvider(ABC):
    """Abstract base for cloud observability providers."""

    @abstractmethod
    def get_run_status(self, remote_job_id: str) -> CloudRunInfo | None:
        """Fetch current run status from the cloud provider."""

    @abstractmethod
    def get_step_logs(self, run: dict, step_name: str, remote_job_id: str) -> str:
        """Fetch logs for a specific step from the cloud provider."""

    def cancel(self, remote_job_id: str):
        raise NotImplementedError("This provider does not implement cancellation")

    @abstractmethod
    def discover_artifacts(self, run: dict, run_id: str) -> list[CloudArtifact]:
        """Discover artifacts produced by the run."""

    @abstractmethod
    def get_dashboard_url(self, remote_job_id: str) -> str:
        """Build the console/dashboard URL for this run."""


def _bucket_artifacts(run, run_id, uri, objects, read_sidecar):
    """Match materializer sidecars by full logical name, including compound extensions."""
    owners = {asset: name for name, step in (run.get("steps") or {}).items() for asset in step.get("outputs", [])}
    storage = urlsplit(uri).scheme
    storage = "gcs" if storage == "gs" else storage
    consumed = set()
    results = []
    legacy_stems = None

    def record(name, key, meta):
        size, created = objects[key]
        path = f"{uri}/{key}"
        results.append(
            CloudArtifact(
                artifact_id=uuid5(NAMESPACE_URL, f"{run_id}/{path}").hex,
                name=name,
                artifact_type=meta.get("artifact_type", meta.get("type", "Unknown")),
                step=owners.get(name, "unknown"),
                path=path,
                size_bytes=meta.get("total_size_bytes", size),
                materializer=meta.get("materializer", "unknown"),
                storage=storage,
                created_at=created.isoformat() if created else None,
                properties=meta.get("properties", {}),
                metrics=meta.get("metrics", {}),
            ),
        )

    for key in objects:
        if not key.endswith(".meta.json"):
            continue
        consumed.add(key)
        name = key.removesuffix(".meta.json")
        meta = json.loads(read_sidecar(key))
        primary = name + meta.get("extension", "")
        if "extension" not in meta and primary not in objects:
            # Older sidecars only identify the payload by its stem.
            if legacy_stems is None:
                legacy_stems = {}
                for path in objects:
                    if not path.endswith(".meta.json"):
                        legacy_stems.setdefault(path.rpartition(".")[0], []).append(path)
            matches = legacy_stems.get(name, [])
            if len(matches) == 1:
                primary = matches[0]
        if primary in objects:
            record(name, primary, meta)
            consumed.add(primary)
            for filename in meta.get("files", []):
                # Legacy sidecars record names beside the manifest. Current GCS
                # manifests can record object paths relative to the run's artifact root.
                adjacent = str(PurePosixPath(key).parent / filename)
                consumed.add(adjacent if adjacent in objects else filename)
    for key in sorted(objects.keys() - consumed):
        record(key.rsplit(".", 1)[0], key, {})
    return results


# ─── GCP / Vertex AI ────────────────────────────────────────────────


class GCPProvider(CloudProvider):
    """Google Cloud Platform — Vertex AI Pipelines."""

    @staticmethod
    def _parse_job_id(remote_job_id: str) -> tuple[str, str, str]:
        """Parse projects/{p}/locations/{l}/pipelineJobs/{j}."""
        parts = remote_job_id.split("/")
        project = parts[1] if len(parts) > 1 else ""
        location = parts[3] if len(parts) > 3 else ""
        job_short = parts[-1] if parts else ""
        return project, location, job_short

    @staticmethod
    def log_message(payload) -> str:
        if isinstance(payload, dict):
            return str(
                payload.get("message") or payload.get("text") or json.dumps(payload, sort_keys=True, default=str),
            )
        return str(payload)

    def get_dashboard_url(self, remote_job_id: str) -> str:
        project, location, name = self._parse_job_id(remote_job_id)
        if "/customJobs/" in remote_job_id:
            return f"https://console.cloud.google.com/vertex-ai/locations/{location}/training/{name}?project={project}"
        return (
            f"https://console.cloud.google.com/vertex-ai/locations/{location}/pipelines/runs/{name}?project={project}"
        )

    def get_run_status(self, remote_job_id: str) -> CloudRunInfo:
        from google.cloud import aiplatform

        project, location, _ = self._parse_job_id(remote_job_id)
        if "/customJobs/" in remote_job_id:
            job = aiplatform.CustomJob.get(remote_job_id, project=project, location=location)
        else:
            job = aiplatform.PipelineJob.get(remote_job_id, project=project, location=location)
        state_map = {
            "PIPELINE_STATE_SUCCEEDED": "completed",
            "PIPELINE_STATE_FAILED": "failed",
            "PIPELINE_STATE_CANCELLED": "cancelled",
            "PIPELINE_STATE_RUNNING": "running",
            "PIPELINE_STATE_PENDING": "submitted",
            "PIPELINE_STATE_QUEUED": "submitted",
            "PIPELINE_STATE_CANCELLING": "stopping",
            "PIPELINE_STATE_PAUSED": "paused",
            "PIPELINE_STATE_EXPIRED": "failed",
            "PIPELINE_STATE_UPDATING": "running",
        }
        task_state_map = {
            "SUCCEEDED": "completed",
            "FAILED": "failed",
            "CANCELLED": "cancelled",
            "RUNNING": "running",
            "PENDING": "submitted",
            "QUEUED": "submitted",
            "CANCELLING": "stopping",
            "SKIPPED": "skipped",
            "NOT_TRIGGERED": "skipped",
        }

        gcp_state = job.state.name if job.state else "UNKNOWN"
        status = state_map.get(gcp_state.replace("JOB_STATE_", "PIPELINE_STATE_"), "unknown")

        info = CloudRunInfo(
            state=gcp_state,
            status=status,
            dashboard_url=self.get_dashboard_url(remote_job_id),
        )

        start = getattr(job, "start_time", None) or getattr(job, "create_time", None)
        if status in TERMINAL:
            end = getattr(job, "end_time", None) or getattr(job, "update_time", None)
            if end:
                info.end_time = end.isoformat()
                if start:
                    info.duration = (end - start).total_seconds()

        info.error = getattr(getattr(job, "error", None), "message", None)
        for task in getattr(job, "task_details", []) or []:
            ts = task.state.name if task.state else "UNKNOWN"
            task_status = task_state_map.get(ts, "unknown")
            begin, end = task.start_time, task.end_time
            error_msg = task.error.message if task.error and task.error.message else None
            executor = getattr(task, "executor_detail", None)
            child = getattr(getattr(executor, "container_detail", None), "main_job", None) or getattr(
                getattr(executor, "custom_job_detail", None),
                "job",
                None,
            )
            info.steps[task.task_name] = CloudStepInfo(
                name=task.task_name,
                cloud_job_name=child or None,
                cloud_task_id=str(task.task_id),
                status=task_status,
                success=task_status == "completed",
                error=error_msg,
                duration=(end - begin).total_seconds() if begin and end else None,
                start_time=begin.isoformat() if begin else None,
                end_time=end.isoformat() if end else None,
            )

        return info

    def cancel(self, remote_job_id: str):
        from google.cloud import aiplatform

        kind = aiplatform.CustomJob if "/customJobs/" in remote_job_id else aiplatform.PipelineJob
        kind.get(remote_job_id).cancel()

    def get_step_logs(self, run: dict, step_name: str | None, remote_job_id: str) -> str:
        from google.cloud import logging as gcp_logging
        from flowyml.ui.backend.log_events import read_events, utc_from_ms

        step = (run.get("steps") or {}).get(step_name, {})
        project, location, job = self._parse_job_id(remote_job_id)
        selector = (
            f'resource.type="aiplatform.googleapis.com/PipelineJob" '
            f"AND resource.labels.pipeline_job_id={json.dumps(job)} "
            f"AND resource.labels.location={json.dumps(location)}"
        )
        if step_name and "/pipelineJobs/" in remote_job_id:
            tasks = {step_name, step.get("cloud_group"), step.get("execution_group")} - {None, ""}
            predicates = [
                f"{field}={json.dumps(task)}"
                for task in sorted(tasks)
                for field in ("jsonPayload.taskName", "jsonPayload.payload.taskName")
            ]
            if step.get("cloud_task_id"):
                predicates.append(
                    f'labels."ml.googleapis.com/pipeline_job_task_id"={json.dumps(step["cloud_task_id"])}',
                )
            selector += " AND (" + " OR ".join(predicates) + ")"
        child = remote_job_id if "/customJobs/" in remote_job_id else step.get("cloud_job_name")
        if child:
            custom = f'resource.type="ml_job" AND resource.labels.job_id={json.dumps(child.rsplit("/", 1)[-1])}'
            selector = custom if child == remote_job_id else f"({selector}) OR ({custom})"

        def fetch(since, until):
            client = gcp_logging.Client(project=project)
            query = f'({selector}) AND timestamp <= "{utc_from_ms(until).isoformat()}"'
            if since is not None:
                query += f' AND receiveTimestamp >= "{utc_from_ms(since).isoformat()}"'
            for entry in client.list_entries(filter_=query, order_by="timestamp asc", page_size=1000):
                stamp = int(entry.timestamp.timestamp() * 1000)
                line = f"[{entry.timestamp:%H:%M:%S}] {self.log_message(entry.payload)}"
                identity = json.dumps([entry.log_name, entry.timestamp.isoformat(), entry.insert_id or line])
                yield identity, stamp, line

        return read_events(run, json.dumps([remote_job_id, selector]), fetch)

    def discover_artifacts(self, run: dict, run_id: str) -> list[CloudArtifact]:
        uri = run.get("staging_bucket")
        if not uri:
            return []
        from google.cloud import storage

        bucket_name, _, directory = uri.removeprefix("gs://").strip("/").partition("/")
        prefix = f"{directory}/runs/{run_id}/artifacts/".lstrip("/")
        bucket = storage.Client().bucket(bucket_name)
        objects = {
            blob.name[len(prefix) :]: (blob.size or 0, blob.time_created)
            for blob in bucket.list_blobs(prefix=prefix)
            if not blob.name.endswith("/")
        }
        return _bucket_artifacts(
            run,
            run_id,
            f"gs://{bucket_name}/{prefix.rstrip('/')}",
            objects,
            lambda key: bucket.blob(prefix + key).download_as_bytes(),
        )


# ─── AWS / SageMaker ────────────────────────────────────────────────


class AWSProvider(CloudProvider):
    """Amazon Web Services — SageMaker Pipelines."""

    def __init__(self, run: dict | None = None):
        self.region = (run or {}).get("region")

    def _client(self, service, job_id, region=None):
        import boto3

        region = region or (job_id.split(":")[3] if job_id.startswith("arn:") else self.region)
        return boto3.client(service, region_name=region)

    def get_dashboard_url(self, remote_job_id: str) -> str:
        region = remote_job_id.split(":")[3] if remote_job_id.startswith("arn:") else self.region or "us-east-1"
        path = (
            f"pipeline-executions/{remote_job_id.split(':')[-1]}"
            if ":pipeline/" in remote_job_id
            else f"jobs/{remote_job_id.rsplit('/', 1)[-1]}"
        )
        return f"https://{region}.console.aws.amazon.com/sagemaker/home?region={region}#/{path}"

    def get_run_status(self, remote_job_id: str) -> CloudRunInfo:
        client = self._client("sagemaker", remote_job_id)
        states = {
            "Executing": "running",
            "InProgress": "running",
            "Succeeded": "completed",
            "Completed": "completed",
            "Failed": "failed",
            "Stopped": "cancelled",
            "Stopping": "stopping",
            "Starting": "submitted",
        }
        pipeline = ":pipeline/" in remote_job_id
        response = (
            client.describe_pipeline_execution(PipelineExecutionArn=remote_job_id)
            if pipeline
            else client.describe_training_job(TrainingJobName=remote_job_id.rsplit("/", 1)[-1])
        )
        state = response["PipelineExecutionStatus" if pipeline else "TrainingJobStatus"]
        info = CloudRunInfo(
            state=state,
            status=states.get(state, "unknown"),
            error=response.get("FailureReason"),
            dashboard_url=self.get_dashboard_url(remote_job_id),
        )
        start = response.get("TrainingStartTime") or response.get("CreationTime")
        end = response.get("TrainingEndTime") or response.get("LastModifiedTime")
        if start and end and info.status in TERMINAL:
            info.duration = (end - start).total_seconds()
            info.end_time = end.isoformat()
        if pipeline:
            pages = client.get_paginator("list_pipeline_execution_steps").paginate(PipelineExecutionArn=remote_job_id)
            for page in pages:
                for step in page["PipelineExecutionSteps"]:
                    name = step["StepName"]
                    status = states.get(step["StepStatus"], "unknown")
                    if status == "completed" and step.get("CacheHitResult"):
                        status = "cached"
                    begin, end = step.get("StartTime"), step.get("EndTime")
                    metadata = step.get("Metadata", {})
                    arn = next(
                        (
                            metadata.get(kind, {}).get("Arn")
                            for kind in ("TrainingJob", "ProcessingJob", "TransformJob")
                            if metadata.get(kind, {}).get("Arn")
                        ),
                        None,
                    )
                    info.steps[name] = CloudStepInfo(
                        name=name,
                        status=status,
                        success=status in {"completed", "cached"},
                        error=step.get("FailureReason"),
                        cloud_job_name=arn,
                        start_time=begin.isoformat() if begin else None,
                        end_time=end.isoformat() if end else None,
                        duration=(end - begin).total_seconds() if begin and end else None,
                    )
        return info

    def cancel(self, remote_job_id: str):
        client = self._client("sagemaker", remote_job_id)
        if ":pipeline/" in remote_job_id:
            client.stop_pipeline_execution(PipelineExecutionArn=remote_job_id)
        else:
            client.stop_training_job(TrainingJobName=remote_job_id.rsplit("/", 1)[-1])

    def _events(self, run, job_id, sources):
        from flowyml.ui.backend.log_events import read_events, utc_from_ms

        def fetch(since, until):
            from botocore.exceptions import ClientError

            for region, group, streams in sources:
                logs = self._client("logs", job_id, region)
                query = {"logGroupName": group, **streams, "endTime": until}
                if since is not None:
                    query["startTime"] = since
                try:
                    for page in logs.get_paginator("filter_log_events").paginate(**query):
                        for event in page["events"]:
                            stamp = event["timestamp"]
                            uid = json.dumps([region, group, event["eventId"]])
                            yield uid, stamp, f"[{utc_from_ms(stamp):%H:%M:%S}] {event['message']}"
                except ClientError as exc:
                    if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                        raise
                    # CloudWatch creates the group and streams on first output.

        return read_events(run, json.dumps([job_id, self.region, sources], sort_keys=True), fetch)

    def get_step_logs(self, run: dict, step_name: str | None, remote_job_id: str) -> str:
        arn = remote_job_id
        if ":pipeline/" in remote_job_id:
            if step_name is None:
                groups = run.get("cloud_groups") or {}
                return "".join(
                    f"{key}: {value['status']}" + (f" — {value['error']}" if value.get("error") else "") + "\n"
                    for key, value in groups.items()
                )
            step = (run.get("steps") or {}).get(step_name, {})
            arn = step.get("cloud_job_name")
            if not arn:
                return ""
        job = arn.rsplit("/", 1)[-1]
        groups = {"processing-job": "ProcessingJobs", "transform-job": "TransformJobs", "training-job": "TrainingJobs"}
        kind = arn.split(":")[-1].partition("/")[0] if ":sagemaker:" in arn else "training-job"
        if kind not in groups:
            return ""
        return self._events(
            run,
            remote_job_id,
            [(None, f"/aws/sagemaker/{groups[kind]}", {"logStreamNamePrefix": f"{job}/"})],
        )

    def discover_artifacts(self, run: dict, run_id: str) -> list[CloudArtifact]:
        results = self._s3_artifacts(run, run_id)
        job_id = run["remote_job_id"]
        # The returned model URI identifies a training run's actual artifact, even if
        # several jobs use the same configured output root.
        if ":pipeline/" in job_id:
            training = {
                details["cloud_job_name"]: step
                for step, details in (run.get("steps") or {}).items()
                if ":training-job/" in (details.get("cloud_job_name") or "")
            }
        else:
            training = {job_id: "training"}
        sm = self._client("sagemaker", job_id)
        for arn, step in training.items():
            name = arn.rsplit("/", 1)[-1]
            response = sm.describe_training_job(TrainingJobName=name)
            model = (response.get("ModelArtifacts") or {}).get("S3ModelArtifacts")
            if model:
                results.append(
                    CloudArtifact(
                        artifact_id=uuid5(NAMESPACE_URL, f"{run_id}/{model}").hex,
                        name=name,
                        artifact_type="Model",
                        step=step,
                        path=model,
                        storage="s3",
                    ),
                )
        return results

    def _s3_artifacts(self, run, run_id):
        uri = run.get("artifact_root") or ""
        root = urlsplit(uri)
        if root.scheme != "s3" or not root.netloc:
            return []
        prefix = f"{root.path.strip('/')}/runs/{run_id}/artifacts/".lstrip("/")
        client = self._client("s3", run["remote_job_id"])
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=root.netloc, Prefix=prefix)
        objects = {
            obj["Key"][len(prefix) :]: (obj.get("Size", 0), obj.get("LastModified"))
            for page in pages
            for obj in page.get("Contents", [])
            if not obj["Key"].endswith("/")
        }

        def sidecar(key):
            from contextlib import closing

            with closing(client.get_object(Bucket=root.netloc, Key=prefix + key)["Body"]) as body:
                return body.read()

        return _bucket_artifacts(run, run_id, f"s3://{root.netloc}/{prefix.rstrip('/')}", objects, sidecar)


class AWSBatchProvider(AWSProvider):
    """AWS Batch attempts expose their exact CloudWatch streams in DescribeJobs."""

    def _job(self, job_id):
        jobs = self._client("batch", job_id).describe_jobs(jobs=[job_id]).get("jobs", [])
        if not jobs:
            raise LookupError(f"AWS Batch job {job_id} was not found")
        return jobs[0]

    def get_dashboard_url(self, remote_job_id: str) -> str:
        region = self.region or "us-east-1"
        return f"https://{region}.console.aws.amazon.com/batch/home?region={region}#jobs/detail/{remote_job_id}"

    def get_run_status(self, remote_job_id: str) -> CloudRunInfo:
        job = self._job(remote_job_id)
        state = job["status"]
        states = {
            "SUBMITTED": "submitted",
            "PENDING": "submitted",
            "RUNNABLE": "submitted",
            "STARTING": "submitted",
            "RUNNING": "running",
            "SUCCEEDED": "completed",
            "FAILED": "failed",
        }
        info = CloudRunInfo(
            state=state,
            status=states.get(state, "unknown"),
            dashboard_url=self.get_dashboard_url(remote_job_id),
        )
        if state == "FAILED" and (job.get("isCancelled") or job.get("isTerminated")):
            info.status = "cancelled"
        elif state == "FAILED":
            info.error = job.get("statusReason") or job.get("container", {}).get("reason")
        if job.get("stoppedAt"):
            from flowyml.ui.backend.log_events import utc_from_ms

            info.end_time = utc_from_ms(job["stoppedAt"]).isoformat()
            if job.get("startedAt"):
                info.duration = (job["stoppedAt"] - job["startedAt"]) / 1000
        return info

    def cancel(self, remote_job_id: str):
        self._client("batch", remote_job_id).terminate_job(jobId=remote_job_id, reason="Stopped from FlowyML")

    def get_step_logs(self, run: dict, step_name: str | None, remote_job_id: str) -> str:
        job = self._job(remote_job_id)
        container = job.get("container", {})
        # Each ECS container may set a different awslogs group and region.
        configs = {
            c.get("name"): c.get("logConfiguration", {})
            for task in job.get("ecsProperties", {}).get("taskProperties", [])
            for c in task.get("containers", [])
        }
        containers = [(container, container.get("logConfiguration", {}))]
        for task in job.get("ecsProperties", {}).get("taskProperties", []):
            containers.extend((c, configs[c.get("name")]) for c in task.get("containers", []))
        for attempt in job.get("attempts", []):
            containers.append((attempt.get("container", {}), container.get("logConfiguration", {})))
            for task in attempt.get("taskProperties", []):
                containers.extend((c, configs.get(c.get("name"), {})) for c in task.get("containers", []))
        groups = {}
        for details, config in containers:
            stream = details.get("logStreamName")
            if stream and config.get("logDriver", "awslogs") == "awslogs":
                opts = config.get("options", {})
                key = (opts.get("awslogs-region", ""), opts.get("awslogs-group", "/aws/batch/job"))
                groups.setdefault(key, set()).add(stream)
        sources = []
        for (region, group), names in sorted(groups.items()):
            ordered = sorted(names)
            for start in range(0, len(ordered), 100):  # CloudWatch permits 100 exact stream names per request.
                sources.append((region or None, group, {"logStreamNames": ordered[start : start + 100]}))
        return self._events(run, remote_job_id, sources) if sources else ""

    def discover_artifacts(self, run: dict, run_id: str) -> list[CloudArtifact]:
        return self._s3_artifacts(run, run_id)


# ─── Azure / Azure ML ───────────────────────────────────────────────


_AZURE_STATUS = {
    "NotStarted": "submitted",
    "Starting": "submitted",
    "Provisioning": "submitted",
    "Preparing": "submitted",
    "Queued": "submitted",
    "Running": "running",
    "Finalizing": "running",
    # A heartbeat gap can transition back to any execution state.
    "NotResponding": "running",
    "CancelRequested": "stopping",
    "Completed": "completed",
    "Failed": "failed",
    "Canceled": "cancelled",
    "Cancelled": "cancelled",
    "Skipped": "skipped",
    "Paused": "paused",
}
_AZURE_RESOURCE = re.compile(
    r"/subscriptions/([^/]+)/resourcegroups/([^/]+)/providers/"
    r"microsoft\.machinelearningservices/workspaces/([^/]+)(?:/jobs/([^/]+))?/?$",
    re.I,
)


def _job_cache(run: dict, job_name: str) -> Path:
    from flowyml.utils.config import get_config
    from flowyml.utils.run_logs import run_files_directory

    if not job_name or job_name in {".", ".."} or Path(job_name).name != job_name:
        raise ValueError("Invalid Azure ML job name")
    return run_files_directory(get_config().runs_dir.resolve(), run) / "azureml" / job_name


def _log_names(names):
    """Prefer worker stdout, then the pipeline controller or legacy driver logs."""
    for pattern in (r"user_logs/std_log[^/]*\.txt", r"logs/azureml/executionlogs\.txt", r"azureml-logs/[^/]+\.txt"):
        files = sorted(name for name in names if re.fullmatch(pattern, name, re.I))
        if files:
            return files
    return []


class AzureProvider(CloudProvider):
    """Read Azure ML jobs in the workspace recorded at submission."""

    def __init__(self, run: dict | None = None):
        self.run = cloud_metadata(run or {})
        self.client = None

    def _workspace(self, job_id):
        match = _AZURE_RESOURCE.search(job_id)
        if match:
            return match.group(1, 2, 3)
        saved = tuple(self.run.get(k) for k in ("subscription_id", "resource_group", "workspace_name"))
        if all(saved):
            return saved
        url = self.run.get("dashboard_url") or self.run.get("studio_url") or ""
        workspace_id = parse_qs(urlsplit(url).query).get("wsid", [""])[0]
        match = _AZURE_RESOURCE.search(workspace_id)
        return match.group(1, 2, 3) if match else saved

    def _client(self, job_id):
        if self.client is None:
            from flowyml.stacks.azure import AzureMLOrchestrator

            sub, group, workspace = self._workspace(job_id)
            if not all((sub, group, workspace)):
                raise ValueError("Azure ML workspace is missing. Use flowyml sync RUN_ID --stack STACK.")
            self.client = AzureMLOrchestrator(
                subscription_id=sub,
                resource_group=group,
                workspace_name=workspace,
            )._client()
        return self.client

    def get_dashboard_url(self, remote_job_id: str) -> str:
        url = self.run.get("dashboard_url") or self.run.get("studio_url")
        if url:
            return url
        name = remote_job_id.rstrip("/").rsplit("/", 1)[-1]
        sub, group, workspace = self._workspace(remote_job_id)
        return (
            f"https://ml.azure.com/runs/{name}?wsid=/subscriptions/{sub}/resourceGroups/{group}"
            f"/providers/Microsoft.MachineLearningServices/workspaces/{workspace}"
        )

    @staticmethod
    def _job_info(job) -> CloudStepInfo:
        state = _AZURE_STATUS.get(job.status, "unknown")
        times = getattr(job, "creation_context", None)
        start = getattr(job, "start_time", None) or getattr(times, "created_at", None)
        end = (
            (getattr(job, "end_time", None) or getattr(times, "last_modified_at", None)) if state in TERMINAL else None
        )
        error = getattr(job, "error", None)
        if isinstance(error, dict):
            error = error.get("message")
        elif error:
            error = getattr(error, "message", str(error))
        return CloudStepInfo(
            name=job.display_name or job.name,
            cloud_job_name=job.name,
            status=state,
            success=state == "completed",
            error=error,
            start_time=start.isoformat() if start else None,
            end_time=end.isoformat() if end else None,
            duration=(end - start).total_seconds() if start and end else None,
        )

    @staticmethod
    def _terminal_details(client, job_name, info) -> None:
        """Run History exposes actual execution times and errors that the ARM entity omits."""
        try:
            details = client.jobs._runs_operations.get_run_details(job_name)
            start, end = details.start_time_utc, details.end_time_utc
            if isinstance(start, datetime) and isinstance(end, datetime):
                info.start_time = start.isoformat()
                info.end_time = end.isoformat()
                info.duration = (end - start).total_seconds()
            if info.status == "failed" and not info.error and details.error:
                error = details.error.as_dict() if hasattr(details.error, "as_dict") else details.error
                if isinstance(error, dict):
                    info.error = (error.get("error") or error).get("message")
        except Exception:
            logger.debug("Azure ML execution details unavailable for %s", job_name)

    def get_run_status(self, remote_job_id: str) -> CloudRunInfo:
        from flowyml.storage.run_stores import run_start_timestamp

        client = self._client(remote_job_id)
        job = client.jobs.get(remote_job_id.rstrip("/").rsplit("/", 1)[-1])
        parent = self._job_info(job)
        if parent.status in TERMINAL:
            self._terminal_details(client, job.name, parent)
        info = CloudRunInfo(
            state=job.status,
            status=parent.status,
            dashboard_url=job.studio_url or self.get_dashboard_url(remote_job_id),
            end_time=parent.end_time,
            duration=parent.duration,
            error=parent.error,
        )
        if job.type == "pipeline":
            declared = getattr(job, "jobs", None)
            info.pipeline_nodes = tuple(declared) if isinstance(declared, Mapping) else ()
            recorded_groups = self.run.get("cloud_groups") or {}
            for child in client.jobs.list(parent_job_name=job.name):
                if child is None:
                    continue
                key = (
                    (child.tags or {}).get("flowyml_node")
                    or (child.properties or {}).get("azureml.nodeName")
                    or child.display_name
                    or child.name
                )
                candidate = self._job_info(child)
                previous = info.steps.get(key)
                # The service can list attempts in either order and use different UTC offsets.
                started = run_start_timestamp(candidate.start_time)
                previous_start = run_start_timestamp(previous.start_time) if previous else float("-inf")
                known_id = recorded_groups.get(key, {}).get("cloud_job_name")
                if (
                    previous is None
                    or started > previous_start
                    or (started == previous_start and candidate.cloud_job_name == known_id)
                ):
                    info.steps[key] = candidate
            known_terminal = self.run.get("status") in TERMINAL and self.run.get("cloud_state") != "NotResponding"
            if parent.status in TERMINAL or known_terminal:
                for key in recorded_groups.keys() | info.steps.keys():
                    recorded = recorded_groups.get(key, {})
                    listed = info.steps.get(key)
                    if listed is None or (
                        recorded.get("cloud_job_name") != listed.cloud_job_name
                        and run_start_timestamp(listed.start_time) < run_start_timestamp(recorded.get("start_time"))
                    ):
                        name, status = recorded.get("cloud_job_name"), recorded.get("status")
                    else:
                        name, status = listed.cloud_job_name, listed.status
                    if name and status not in TERMINAL:
                        # The parent can finish before its child listing catches up. The
                        # individual jobs endpoint can already have the final observation.
                        try:
                            current = self._job_info(client.jobs.get(name))
                            if current.cloud_job_name == name:
                                info.steps[key] = current
                        except Exception as exc:
                            if getattr(exc, "status_code", None) != 404:
                                raise
            for key, child in info.steps.items():
                if child.status == "failed":
                    recorded = recorded_groups.get(key, {})
                    if recorded.get("cloud_job_name") == child.cloud_job_name and recorded.get("error"):
                        child.error = recorded["error"]
                    else:
                        self._terminal_details(client, child.cloud_job_name, child)
        return info

    def cancel(self, remote_job_id: str):
        self._client(remote_job_id).jobs.begin_cancel(remote_job_id.rstrip("/").rsplit("/", 1)[-1])

    @staticmethod
    def _worker_results(cache, run, job_name, state) -> tuple[dict, list]:
        """Read the worker's actual step outcomes and verify their published files."""
        root = cache / "named-outputs" / "artifacts" / run["run_id"]
        directory = root / "artifacts"
        manifest = root / "step-results.json"
        if manifest.is_file():
            document = json.loads(manifest.read_text())
            outcomes = document["steps"]
            if not isinstance(outcomes, dict):
                raise ValueError(f"Invalid Azure ML step results for {job_name}")
            expected = {name for name, step in run.get("steps", {}).items() if step.get("cloud_job_name") == job_name}
            if state == "completed" and (document.get("final") is False or not expected.issubset(outcomes)):
                raise CloudOutputsPendingError(f"Waiting for final Azure ML step results from {job_name}")
            for name, result in outcomes.items():
                if (
                    not isinstance(name, str)
                    or not name
                    or not isinstance(result, dict)
                    or result.get("status") not in {"completed", "cached", "skipped", "failed"}
                    or not isinstance(result.get("outputs"), list)
                    or any(not isinstance(output, str) or not output for output in result["outputs"])
                ):
                    raise ValueError(f"Invalid Azure ML step result in {job_name}: {name}")
        else:
            if state == "completed" and run.get("azureml_worker_manifest"):
                raise CloudOutputsPendingError(f"Waiting for Azure ML step results from {job_name}")
            outcomes = {
                name: result
                for name, result in run.get("steps", {}).items()
                if result.get("cloud_job_name") == job_name
            }

        files = []
        for step, result in outcomes.items():
            for asset in result.get("outputs", []):
                try:
                    meta, path = AzureProvider._artifact_files(directory, asset)
                except FileNotFoundError:
                    if state == "completed" or (manifest.is_file() and result["status"] in {"completed", "cached"}):
                        raise CloudOutputsPendingError(f"Waiting for Azure ML output {asset} from {job_name}") from None
                    continue
                files.append((asset, step, meta, path))
        return outcomes if manifest.is_file() else {}, files

    def _download(self, run, remote_job_id, job_name, *, worker=False, state=None):
        """Stage a complete snapshot before publishing it or repairing an older partial download."""
        cache = _job_cache(run, job_name)
        if cache.is_dir():
            try:
                if worker:
                    self._worker_results(cache, run, job_name, state)
                return cache
            except FileNotFoundError:
                pass  # Older versions could publish a log-only snapshot for an unfinished child.

        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            snapshot = Path(tmp) / "snapshot"
            snapshot.mkdir()
            try:
                self._client(remote_job_id).jobs.download(name=job_name, download_path=snapshot, all=True)
            except Exception as exc:
                if worker and state == "completed" and getattr(exc, "status_code", None) == 404:
                    raise CloudOutputsPendingError(f"Waiting for Azure ML outputs from {job_name}") from None
                raise
            if worker:
                self._worker_results(snapshot, run, job_name, state)
            if not any(path.is_file() for path in snapshot.rglob("*")):
                return None
            if cache.is_dir():
                # Complete the legacy cache using atomic, same-filesystem file replacements.
                for path in snapshot.rglob("*"):
                    if path.is_file():
                        destination = cache / path.relative_to(snapshot)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        path.replace(destination)
            else:
                snapshot.rename(cache)
        return cache

    @staticmethod
    def _artifact_files(directory: Path, name: str) -> tuple[dict, Path]:
        sidecar = directory / f"{name}.meta.json"
        if not sidecar.resolve().is_relative_to(directory):
            raise ValueError(f"Invalid Azure ML artifact name {name}")
        meta = json.loads(sidecar.read_text())
        primary = directory / (name + meta["extension"])
        if not primary.resolve().is_relative_to(directory):
            raise ValueError(f"Invalid Azure ML artifact file for {name}")
        if not primary.is_file():
            raise FileNotFoundError(f"Waiting for Azure ML output {name}")
        for filename in meta.get("files", []):
            path = sidecar.parent / filename
            if not path.resolve().is_relative_to(directory):
                raise ValueError(f"Invalid Azure ML artifact file for {name}")
            if not path.is_file():
                raise FileNotFoundError(f"Waiting for Azure ML output {name}")
        return meta, primary

    @staticmethod
    def _cached_logs(archive: Path, live: Path, *, require_archive=False) -> str:
        # A downloaded snapshot can be either ahead of or behind the live blob.
        # Merge by physical log filename so a multi-worker job only prints each file once.
        files = {}
        archived_names = set()
        for root in (archive, live):
            for folder in ("user_logs", "logs/azureml", "azureml-logs"):
                for path in (root / folder).glob("*.txt"):
                    if path.is_file() and path.stat().st_size:
                        files.setdefault(path.relative_to(root).as_posix(), []).append(path)
            if root == archive and require_archive:
                archived_names.update(files)
        names = _log_names(files)
        if require_archive and not archived_names.issuperset(names):
            return ""
        contents = []
        for name in names:
            paths = files[name]
            text = paths[-1].read_bytes().decode("utf-8", errors="replace")
            if len(paths) == 2 and paths[0].stat().st_size > paths[1].stat().st_size:
                archived = paths[0].read_bytes().decode("utf-8", errors="replace")
                if archived.startswith(text):
                    text = archived
            contents.append(text)
        return "\n".join(contents)

    @staticmethod
    def _tail_log(archive: Path, live: Path, name, download) -> bool:
        from shutil import copyfile
        from filelock import FileLock
        from flowyml.ui.backend.log_events import read_growing_log

        path, snapshot = live / name, archive / name
        if not path.is_file() and snapshot.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            # Start byte-range reads from the archive without mutating an output download.
            with FileLock(str(path) + ".lock"):
                if not path.is_file():
                    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                        copy = Path(tmp) / "stdout"
                        copyfile(snapshot, copy)
                        copy.replace(path)

        def fetch(offset):
            data, partial = download(offset)
            if not partial and data is not None and not data:
                # Azure may expose an empty placeholder while a second source has stdout.
                # Keep the last nonempty snapshot available during publication or an outage.
                raise EOFError
            if not partial and data is not None and path.is_file() and len(data) < path.stat().st_size:
                # The job entity and Run History can temporarily serve different snapshots.
                with path.open("rb") as saved:
                    if saved.read(len(data)) == data:
                        raise EOFError
            return data, partial

        try:
            return bool(read_growing_log(path, fetch))
        except EOFError:
            return False

    @staticmethod
    def _log_job_name(run, step_name, remote_job_id) -> str | None:
        step = (run.get("steps") or {}).get(step_name, {}) if step_name else {}
        job_name = step.get("cloud_job_name")
        if not job_name:
            if step_name and (
                run.get("mode") == "azureml_pipeline" or run.get("azureml_nodes") or run.get("cloud_groups")
            ):
                return None  # The child may not have been scheduled yet.
            job_name = remote_job_id.rstrip("/").rsplit("/", 1)[-1]
        return job_name

    def archived_log(self, run, step, job_id):
        """Read a channel from a successfully synchronized terminal output download."""
        if run.get("status") not in TERMINAL or not run.get("cloud_sync_complete"):
            return None
        name = self._log_job_name(run, step, job_id)
        if not name:
            return None
        cache = _job_cache(run, name)
        archive, live = cache / "artifacts", cache.parent.parent / "azureml-live" / name
        return self._cached_logs(archive, live, require_archive=True) or None

    def get_step_logs(self, run: dict, step_name: str | None, remote_job_id: str) -> str:
        job_name = self._log_job_name(run, step_name, remote_job_id)
        if not job_name:
            return ""
        cache = _job_cache(run, job_name)
        archive, live = cache / "artifacts", cache.parent.parent / "azureml-live" / job_name
        if run.get("cloud_logs_settling") is False and run.get("status") in TERMINAL:
            saved = self._cached_logs(archive, live)
            if saved:
                return saved
        try:
            self._refresh_logs(remote_job_id, job_name, archive, live, settling=run.get("cloud_logs_settling"))
        except Exception as exc:
            saved = self._cached_logs(archive, live)
            if saved:
                if run.get("require_cloud_log_refresh"):
                    from flowyml.ui.backend.provider_errors import CachedLogReadError

                    raise CachedLogReadError(exc, saved) from exc
                return saved
            raise
        return self._cached_logs(archive, live)

    def _refresh_logs(self, remote_job_id, job_name, archive, live, *, settling):
        client = self._client(remote_job_id)
        job = client.jobs.get(job_name)
        if _AZURE_STATUS.get(job.status) == "skipped":
            return
        from azure.core.exceptions import HttpResponseError, ResourceNotFoundError

        def tail(name, download):
            return self._tail_log(archive, live, name, download)

        links = job.log_files or {}
        problem = None
        found = False
        try:
            found = self._linked_logs(links, tail)
            if found and not settling:
                return
        except RuntimeError as exc:
            problem = exc
        try:
            details = client.jobs._runs_operations.get_run_details(job_name)
            refreshed = details.log_files if details else None
            if refreshed and refreshed != links and self._linked_logs(refreshed, tail):
                return
        except ResourceNotFoundError:
            pass
        except Exception as exc:
            problem = exc
        if found:
            return
        if job.status in {"NotStarted", "Queued", "Starting", "Provisioning", "Preparing"}:
            if problem is not None:
                raise problem
            return
        output = (getattr(job, "outputs", None) or {}).get("default")
        uri = getattr(output, "path", "") or ""
        match = re.search(r"/datastores/([^/]+)/(?:paths/)?(.+)", uri, re.I)
        datastore, prefix = match.groups() if match else ("workspaceartifactstore", f"ExperimentRun/dcid.{job_name}")
        try:
            if self._datastore_logs(client, datastore, prefix.rstrip("/"), tail):
                return
        except ResourceNotFoundError:
            pass
        except HttpResponseError as exc:
            # Blob exception text can include signed credentials in the request URI.
            raise RuntimeError(f"Could not read Azure ML datastore logs (HTTP {exc.status_code})") from None
        if problem is not None:
            raise problem

    @staticmethod
    def _linked_logs(links, tail) -> bool:
        import requests

        names = _log_names(links)
        populated = 0
        for name in names:

            def download(offset, url=links[name]):
                options = {"headers": {"Range": f"bytes={offset}-"}} if offset else {}
                response = requests.get(url, timeout=15, **options)
                if offset and response.status_code == 416:
                    return None, True
                response.raise_for_status()
                return response.content, bool(offset and response.status_code == 206)

            try:
                if tail(name, download):
                    populated += 1
            except requests.RequestException as exc:
                if exc.response is not None and exc.response.status_code in {401, 403, 404}:
                    return False  # The job entity's SAS may have expired. Refresh from Run History.
                raise RuntimeError(f"Could not read Azure ML log {name}") from None
        return bool(names) and populated == len(names)

    @staticmethod
    def _datastore_logs(client, datastore, prefix, tail) -> bool:
        # The v2 SDK exposes the default datastore path before Run History has log URLs.
        from azure.ai.ml._artifacts._artifact_utilities import get_datastore_info
        from azure.core.exceptions import HttpResponseError
        from azure.storage.blob import ContainerClient

        info = get_datastore_info(client.datastores, datastore)
        with ContainerClient(
            account_url=info["account_url"],
            container_name=info["container_name"],
            credential=info["credential"],
        ) as container:
            for folder in ("user_logs/", "logs/azureml/", "azureml-logs/"):
                keys = [
                    blob.name[len(prefix) + 1 :] for blob in container.list_blobs(name_starts_with=f"{prefix}/{folder}")
                ]
                names = _log_names(keys)
                if names:
                    found = False
                    for name in names:

                        def download(offset, blob_name=f"{prefix}/{name}"):
                            options = {"offset": offset} if offset else {}
                            try:
                                data = container.download_blob(blob_name, **options).readall()
                            except HttpResponseError as exc:
                                if offset and exc.status_code == 416:
                                    return None, True
                                raise
                            return data, bool(offset)

                        if tail(name, download):
                            found = True
                    if found:
                        return True
        return False

    def discover_artifacts(self, run: dict, run_id: str) -> list[CloudArtifact]:
        """Cache completed job outputs and logs, and index the worker materializer sidecars."""
        return self._outputs(run, run_id)

    def cached_output(self, run: dict, artifact_id: str, location: str) -> Path | None:
        """Resolve an indexed output in this execution's local archive without contacting Azure."""
        from flowyml.ui.backend.artifact_paths import resolve_within_root
        from flowyml.utils.config import get_config
        from flowyml.utils.run_logs import run_files_directory

        root = run_files_directory(get_config().runs_dir.resolve(), run)
        candidate = resolve_within_root(location, root)
        if candidate.is_file():
            for asset in self._outputs(run, run["run_id"], cached_path=candidate):
                if asset.artifact_id == artifact_id and Path(asset.path).resolve() == candidate:
                    return candidate
        return None

    def _outputs(self, run, run_id, *, cached_path=None):
        job_id = run["remote_job_id"]
        parent = job_id.rstrip("/").rsplit("/", 1)[-1]
        nodes = run.get("azureml_nodes", {})
        groups = run.get("cloud_groups", {})
        jobs = {parent: ("pipeline", run["status"])}
        for key, group in groups.items():
            if group.get("cloud_job_name"):
                jobs[group["cloud_job_name"]] = (key, group["status"])
        results = []
        for job_name, (key, status) in jobs.items():
            if status not in TERMINAL or status == "skipped":
                continue
            worker = bool(nodes) and job_name != parent
            if cached_path is None:
                cache = self._download(run, job_id, job_name, worker=worker, state=status)
                if cache is None:
                    continue
            else:
                cache = _job_cache(run, job_name)
                if not cached_path.is_relative_to(cache) or not cache.is_dir():
                    continue
            if worker:
                outcomes, files = self._worker_results(cache, run, job_name, status)
                for name, outcome in outcomes.items():
                    step = run.setdefault("steps", {}).setdefault(name, {})
                    if step.get("cloud_job_name") not in {None, job_name}:
                        raise ValueError(f"Azure ML step {name} has outcomes from multiple workers")
                    step.update(
                        status=outcome["status"],
                        success=outcome["status"] in {"completed", "cached"},
                        cached=outcome["status"] == "cached",
                        error=outcome.get("error"),
                        duration=outcome.get("duration"),
                        outputs=outcome["outputs"],
                        cloud_job_name=job_name,
                        cloud_group=key,
                        status_scope="worker",
                    )
                for name, step_name, meta, path in files:
                    results.append(
                        CloudArtifact(
                            artifact_id=uuid5(NAMESPACE_URL, f"{job_id}/{run_id}/{key}/{name}").hex,
                            name=name,
                            step=step_name,
                            path=str(path),
                            artifact_type=meta["artifact_type"],
                            materializer=meta["materializer"],
                            storage="azure_ml",
                            size_bytes=meta["total_size_bytes"],
                            properties={"azureml_job": job_name},
                            metrics=meta.get("metrics", {}),
                        ),
                    )
            if not nodes or job_name == parent:
                # Command jobs and pre-existing Azure pipelines may publish ordinary files.
                for directory in (cache / "named-outputs", cache / "artifacts" / "outputs"):
                    if cached_path is not None and not cached_path.is_relative_to(directory):
                        continue
                    paths = [cached_path] if cached_path is not None else sorted(directory.rglob("*"))
                    for path in paths:
                        if path.is_file() and path.resolve().is_relative_to(cache):
                            name = path.relative_to(cache).as_posix()
                            results.append(
                                CloudArtifact(
                                    artifact_id=uuid5(NAMESPACE_URL, f"{job_id}/{run_id}/{job_name}/{name}").hex,
                                    name=path.name,
                                    step=key,
                                    path=str(path),
                                    size_bytes=path.stat().st_size,
                                    storage="azure_ml",
                                ),
                            )
        return results


class DatabricksProvider(CloudProvider):
    """Observe Jobs runs created by the enterprise Databricks adapter."""

    def __init__(self, run=None):
        self.host = (run or {}).get("workspace_host")
        self.client = None

    def _client(self):
        if self.client is None:
            from databricks.sdk import WorkspaceClient

            client = WorkspaceClient()
            if self.host and client.config.host.rstrip("/") != self.host.rstrip("/"):
                raise ValueError(f"Configure Databricks authentication for workspace {self.host}")
            self.client = client
        return self.client

    @staticmethod
    def _state(run) -> tuple[str, str]:
        previous = getattr(run, "state", None)
        current = getattr(run, "status", None)
        lifecycle = getattr(current, "state", None) or getattr(previous, "life_cycle_state", None)
        lifecycle = getattr(lifecycle, "value", lifecycle) or "PENDING"
        termination = getattr(current, "termination_details", None)
        result = getattr(termination, "code", None) or getattr(previous, "result_state", None)
        result = getattr(result, "value", result)
        if lifecycle == "TERMINATED" and result:
            if result in {"CANCELED", "USER_CANCELED", "UPSTREAM_CANCELED"}:
                return result, "cancelled"
            if result in {"DISABLED", "EXCLUDED", "SKIPPED", "MAXIMUM_CONCURRENT_RUNS_REACHED"}:
                return result, "skipped"
            return result, "completed" if result == "SUCCESS" else "failed"
        return lifecycle, {
            "RUNNING": "running",
            "TERMINATING": "stopping",
            "TERMINATED": "unknown",
            "SKIPPED": "skipped",
            "INTERNAL_ERROR": "failed",
        }.get(lifecycle, "submitted")

    def _tasks(self, job):
        """Jobs API 2.2 paginates large runs after 100 tasks."""
        job_id = job.run_id
        while True:
            yield from job.tasks or []
            token = getattr(job, "next_page_token", None)
            if not token:
                return
            job = self._client().jobs.get_run(job_id, page_token=token)

    def get_dashboard_url(self, remote_job_id: str) -> str:
        return self._client().jobs.get_run(int(remote_job_id)).run_page_url or ""

    def get_run_status(self, remote_job_id: str) -> CloudRunInfo:
        job = self._client().jobs.get_run(int(remote_job_id))
        state, status = self._state(job)
        from flowyml.ui.backend.log_events import utc_from_ms

        details = getattr(getattr(job, "status", None), "termination_details", None)
        message = getattr(details, "message", None) or getattr(job.state, "state_message", None)
        info = CloudRunInfo(
            state=state,
            status=status,
            dashboard_url=job.run_page_url or "",
            error=message if status == "failed" else None,
        )
        if status in TERMINAL and job.end_time:
            info.end_time = utc_from_ms(job.end_time).isoformat()
            if job.start_time:
                info.duration = (job.end_time - job.start_time) / 1000
        for task in self._tasks(job):
            _, current = self._state(task)
            begin, end = task.start_time, task.end_time
            info.steps[task.task_key] = CloudStepInfo(
                name=task.task_key,
                status=current,
                success=current == "completed",
                cloud_job_name=str(task.run_id) if task.run_id else None,
                start_time=utc_from_ms(begin).isoformat() if begin else None,
                end_time=utc_from_ms(end).isoformat() if end else None,
                duration=(end - begin) / 1000 if begin and end else None,
            )
        return info

    def cancel(self, remote_job_id: str):
        self._client().jobs.cancel_run(int(remote_job_id))

    def get_step_logs(self, run: dict, step_name: str | None, remote_job_id: str) -> str:
        jobs = self._client().jobs
        task_id = (run.get("steps") or {}).get(step_name, {}).get("cloud_job_name") if step_name else None
        if not task_id:
            if step_name:
                return ""
            job = jobs.get_run(int(remote_job_id))
            if job.tasks or getattr(job, "next_page_token", None):
                return "\n".join(f"{task.task_key}: {self._state(task)[0]}" for task in self._tasks(job)) + "\n"
            task_id = remote_job_id
        from databricks.sdk.errors import InvalidParameterValue

        try:
            output = jobs.get_run_output(int(task_id))
        except InvalidParameterValue:
            task = (run.get("steps") or {}).get(step_name, {})
            if run.get("status") in TERMINAL or task.get("status") in TERMINAL:
                raise
            return ""  # The task may not have published output yet.
        parts = [output.logs, getattr(output.notebook_output, "result", None), output.error, output.error_trace]
        if output.logs_truncated:
            parts.insert(0, "[Databricks returned the most recent 5 MB of task output]")
        return "\n".join(part for part in parts if part)

    def discover_artifacts(self, run: dict, run_id: str) -> list[CloudArtifact]:
        return []


# ─── Provider Factory ───────────────────────────────────────────────

_PROVIDERS: dict[str, type[CloudProvider]] = {
    "vertex_ai": GCPProvider,
    "gcp": GCPProvider,
    "sagemaker": AWSProvider,
    "aws": AWSProvider,
    "aws_batch": AWSBatchProvider,
    "databricks": DatabricksProvider,
    "azure_ml": AzureProvider,
    "azure": AzureProvider,
    "azureml": AzureProvider,
}


def cloud_metadata(run: dict) -> dict:
    """Read both current flat run records and previously nested JSON metadata."""
    metadata = run.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            metadata = None
    data = {**(metadata if isinstance(metadata, dict) else {}), **run}
    steps = data.get("steps") or data.get("step_results")
    if isinstance(steps, list):
        data["steps"] = {
            (s.get("step_name") or s["name"]): s
            for s in steps
            if isinstance(s, dict) and (s.get("step_name") or s.get("name"))
        }
    return data


def cloud_platform(run: dict) -> str | None:
    data = cloud_metadata(run)
    for key in ("remote_platform", "platform", "orchestrator_type"):
        platform = str(data.get(key, "")).lower()
        if platform in _PROVIDERS:
            return {"azure": "azure_ml", "azureml": "azure_ml", "aws": "sagemaker", "gcp": "vertex_ai"}.get(
                platform,
                platform,
            )
    job_id = str(data.get("remote_job_id") or "")
    if _AZURE_RESOURCE.search(job_id) or urlsplit(data.get("studio_url") or "").hostname == "ml.azure.com":
        return "azure_ml"
    if "/pipelineJobs/" in job_id or "/customJobs/" in job_id:
        return "vertex_ai"
    if job_id.startswith("arn:") and ":sagemaker:" in job_id:
        return "sagemaker"
    return None


def get_provider(platform: str, run: dict | None = None) -> CloudProvider | None:
    cls = _PROVIDERS.get(platform.lower())
    if cls in (AzureProvider, AWSProvider, AWSBatchProvider, DatabricksProvider):
        return cls(cloud_metadata(run or {}))
    return cls() if cls else None


def detect_provider(run: dict) -> CloudProvider | None:
    platform = cloud_platform(run)
    return get_provider(platform, run) if platform else None
