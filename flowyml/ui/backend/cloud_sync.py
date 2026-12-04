"""Synchronize a submitted cloud run into the metadata store that owns it."""

import json
import logging
import time
from pathlib import Path
from dataclasses import asdict
from filelock import FileLock, Timeout

from flowyml.core.execution_status import STOPPING_RUN_STATES
from flowyml.storage.run_stores import run_start_timestamp
from flowyml.storage.run_stores import run_project
from flowyml.tracking.runs import matches_snapshot, owned_legacy_snapshot, write_scoped_snapshot
from flowyml.utils.config import get_config
from flowyml.utils.run_logs import public_run_record, run_files_directory, scope_run_files

from flowyml.ui.backend.cloud_providers import (
    TERMINAL,
    CloudOutputsPendingError,
    cloud_metadata,
    cloud_platform,
    get_provider,
)
from flowyml.ui.backend.log_events import observe_log_status
from flowyml.ui.backend.provider_errors import is_retryable_provider_error

logger = logging.getLogger(__name__)

# Give the Azure child index and worker output publication time to converge.
AZURE_CHILD_WAIT_SECONDS = 60
CLOUD_OUTPUT_WAIT_SECONDS = 120
_COMPLETED = {"completed", "succeeded", "success"}
_CANCELLED = {"cancelled", "canceled", "stopped"}


class StopTargetError(ValueError):
    """The recorded submission does not identify a cancellable remote job."""


class ProviderStopError(RuntimeError):
    """The provider did not acknowledge a cancellation request."""


def _same_submission(expected, current):
    current = cloud_metadata(current)
    return all(current.get(key) == expected.get(key) for key in ("remote_job_id", "start_time")) and (
        not expected.get("run_file_id") or expected["run_file_id"] == current.get("run_file_id")
    )


def stop_recorded_run(run, store):
    """Request a stop in the owning store and report the current lifecycle state."""
    data = cloud_metadata(run)
    target_job = data.get("remote_job_id")
    remote = target_job or data.get("is_remote") or cloud_platform(data)

    def validate_attempt(record):
        if "_previous_run_projects" in record and (record.get("project") or None) != (data.get("project") or None):
            raise StopTargetError("The run moved to another project. Refresh the run before stopping it.")
        if not _same_submission(data, record):
            raise StopTargetError("A new attempt owns this run ID. Refresh the run before stopping it.")

    def cancel(record):
        latest = cloud_metadata(record)
        job_id = latest.get("remote_job_id")
        if not job_id:
            raise StopTargetError("The remote job ID is missing from this run.")
        platform = cloud_platform(latest)
        if not platform:
            raise StopTargetError("Remote provider unknown")
        try:
            get_provider(platform, latest).cancel(job_id)
        except Exception as exc:
            raise ProviderStopError(f"Could not stop the {platform} job: {exc}") from exc

    status, changed = store.request_stop(
        run["run_id"],
        before_stop=cancel if remote else None,
        validate_attempt=validate_attempt,
    )
    return {"status": "success", "message": "Stop signal sent" if changed else f"Run {status}", "run_status": status}


def _unlisted_azure_pipeline(data):
    return data.get("mode") == "azureml_pipeline" and not data.get("azureml_nodes") and not data.get("cloud_groups")


def needs_cloud_sync(run):
    data = cloud_metadata(run)
    platform = cloud_platform(data)
    return bool(data.get("remote_job_id") and platform) and (
        data.get("status") not in TERMINAL
        or not data.get("cloud_sync_complete")
        or (platform == "azure_ml" and (data.get("cloud_state") == "NotResponding" or _unlisted_azure_pipeline(data)))
    )


def _accept_status(previous, incoming):
    if incoming == "unknown":
        return previous in {None, "unknown"}
    if previous in TERMINAL:
        # A cache hit can become visible just after a successful task ends.
        if previous in _COMPLETED:
            return incoming in _COMPLETED or incoming == "cached"
        return incoming == previous or (previous in _CANCELLED and incoming in _CANCELLED)
    if previous in STOPPING_RUN_STATES:
        return incoming in TERMINAL or incoming in STOPPING_RUN_STATES
    return True


def _reconcile_group(previous, incoming):
    """Keep the last observation of the newest physical attempt for this node."""
    incoming = {key: value for key, value in incoming.items() if value is not None}
    # A provider may expose a task ID before its physical worker job exists.
    identity = (
        "cloud_job_name" if previous.get("cloud_job_name") and incoming.get("cloud_job_name") else "cloud_task_id"
    )
    old_id, new_id = previous.get(identity), incoming.get(identity)
    if old_id and new_id and old_id != new_id:
        superseded = previous.get("superseded_cloud_jobs", [])
        started = run_start_timestamp(incoming.get("start_time"))
        if new_id in superseded or started < run_start_timestamp(previous.get("start_time")):
            return previous
        return {**incoming, "superseded_cloud_jobs": [*superseded, old_id]}
    if not _accept_status(previous.get("status"), incoming.get("status")):
        # A stale status can still identify a previously unnamed physical worker.
        identifiers = {
            k: incoming[k] for k in ("name", "cloud_job_name", "cloud_task_id", "start_time") if k in incoming
        }
        return {**identifiers, **{k: v for k, v in previous.items() if v is not None}}
    return {**previous, **incoming}


def _merge_steps(run, groups, platform):
    steps = run["steps"] = run.get("steps") or {}
    node_steps = (run.get("vertex_nodes") if platform == "vertex_ai" else run.get("azureml_nodes")) or {}
    if node_steps:
        for names in node_steps.values():
            for name in names:
                steps.setdefault(name, {})
    elif not steps:
        run["cloud_discovered_steps"] = True
    previous_groups = run.get("cloud_groups") or {}
    current_groups = run["cloud_groups"] = dict(previous_groups)
    changed = False
    for key, incoming in groups.items():
        old = previous_groups.get(key, {})
        current = current_groups[key] = _reconcile_group(old, incoming)
        if any(old.get(field) != current.get(field) for field in ("status", "cloud_job_name", "cloud_task_id")):
            changed = True
        old_job = old.get("cloud_job_name")
        if platform == "azure_ml" and key in node_steps and old_job and old_job != current.get("cloud_job_name"):
            # Expanded steps are owned by their worker attempt. A retry may produce
            # different steps, or legitimately reuse the same expanded step name.
            for name, step in list(steps.items()):
                if (
                    name not in node_steps[key]
                    and step.get("cloud_group") == key
                    and step.get("cloud_job_name") == old_job
                ):
                    del steps[name]
    if run.get("cloud_discovered_steps") and not node_steps:
        for key in current_groups:
            steps.setdefault(key, {})
    if platform == "vertex_ai" and not node_steps:
        # KFP numbers components in DAG order, independently of FlowyML group names.
        order = [steps.get(n["id"], {}).get("execution_group") for n in (run.get("dag") or {}).get("nodes", [])]
        labels = list(dict.fromkeys(label for label in order if label))
        keys = sorted(
            (k for k in current_groups if k.startswith("flowyml-step-group")),
            key=lambda k: int(k.split("-")[-1]) if k.split("-")[-1].isdigit() else 0,
        )
        node_steps = {
            key: [n for n, s in steps.items() if s.get("execution_group") == label]
            for key, label in zip(keys, labels, strict=False)
        }
    job_id = str(run.get("remote_job_id") or "")
    if not current_groups and (
        platform == "aws_batch"
        or "/customJobs/" in job_id
        or (platform == "sagemaker" and ":pipeline/" not in job_id)
        or (platform == "azure_ml" and not node_steps and run.get("mode") != "azureml_pipeline")
    ):
        for step in steps.values():
            if step.get("status_scope") == "job" or step.get("status") not in TERMINAL:
                step.update(
                    status=run["status"],
                    success=run["status"] in _COMPLETED or run["status"] == "cached",
                    status_scope="job",
                )
    for key, details in current_groups.items():
        label = details.get("name") or key
        job = details.get("cloud_job_name")
        prior = previous_groups.get(key, {})
        legacy_manifest = (
            platform == "azure_ml"
            and run.get("azureml_worker_manifest")
            and run.get("cloud_sync_complete")
            and prior.get("cloud_job_name") == job
            and prior.get("status") in TERMINAL
        )
        names = node_steps.get(key) or [
            n for n, s in steps.items() if n in (key, label) or s.get("execution_group") == label
        ]
        for name in names:
            step = steps[name]
            if job and job == step.get("cloud_job_name"):
                # Previously synced Azure manifests predate the worker scope marker.
                if (
                    legacy_manifest
                    and step.get("status") in TERMINAL
                    and any(step.get(field) != prior.get(field) for field in ("status", "duration", "error"))
                ):
                    step["status_scope"] = "worker"
                if step.get("status_scope") == "worker":
                    continue
            if job and step.get("cloud_job_name") not in (None, job):
                for field in ("error", "start_time", "end_time", "duration", "cloud_task_id", "status_scope"):
                    step.pop(field, None)
            step.update(
                {k: v for k, v in details.items() if v is not None and k not in {"name", "superseded_cloud_jobs"}},
            )
            if "cached" in step or step["status"] == "cached":
                step["cached"] = step["status"] == "cached"
            step["cloud_group"] = key
    return changed


def _update_run_file(directory, data):
    """Update an SDK run snapshot atomically alongside its local database record."""
    alias_dir = get_config().runs_dir
    project = data.get("project")
    if project and Path(project).name == project and project not in {".", ".."}:
        alias_dir = get_config().projects_dir / project / "runs"
    alias = alias_dir / (data["run_id"] + ".json")
    path = directory / "run.json"
    if not path.is_file():
        # Legacy project-less aliases are safe to adopt only while this is
        # the sole recorded run. A newly submitted SDK attempt has its own JSON.
        path = alias
        if not path.is_file() and data.get("_allow_legacy_run_files") and project:
            path = get_config().runs_dir / alias.name
        if not path.is_file():
            return
        alias = path
        snapshot = json.loads(path.read_text())
        if not owned_legacy_snapshot(snapshot, data, alias):
            return
    else:
        snapshot = json.loads(path.read_text())
        if not matches_snapshot(snapshot, data):
            return
    snapshot.update(
        state=data["status"],
        success=data["status"] in _COMPLETED or data["status"] == "cached",
        end_time=data.get("end_time"),
        duration_seconds=data.get("duration") or 0,
        steps=data.get("steps", {}),
        metrics=data.get("metrics", {}),
    )
    # Experiment tracking can add aliases to the same SDK snapshot.
    if "status" in snapshot:
        snapshot["status"] = data["status"]
    if "ended_at" in snapshot:
        snapshot["ended_at"] = data.get("end_time")
    metadata = snapshot.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    if not isinstance(metadata, dict):
        raise ValueError("Invalid metadata in the local run JSON")
    snapshot["metadata"] = metadata
    for key in (
        "remote_job_id",
        "remote_platform",
        "dashboard_url",
        "cloud_state",
        "cloud_sync_complete",
        "error",
        "cloud_sync_pending",
        "cloud_sync_error",
        "cloud_sync_retryable",
    ):
        if key in data:
            metadata[key] = data[key]
        else:
            metadata.pop(key, None)
    write_scoped_snapshot(data, snapshot, alias)


def settle_cloud_steps(data):
    """Wait for Azure's child index without manufacturing a successful execution."""
    if data["remote_platform"] != "azure_ml":
        return True
    groups = data["cloud_groups"]
    active = [
        group.get("cloud_job_name") or key for key, group in groups.items() if group.get("status") not in TERMINAL
    ]
    steps = data.get("steps") or {}
    missing = sorted(
        name
        for key, names in (data.get("azureml_nodes") or {}).items()
        for name in names
        if not steps.get(name, {}).get("cloud_job_name") and groups.get(key, {}).get("status") != "skipped"
    )
    outstanding = sorted(set(missing + active))
    unlisted = _unlisted_azure_pipeline(data)
    if not outstanding and not unlisted:
        data.pop("azureml_missing_children", None)
        data.pop("azureml_child_pending_since", None)
        return True
    now = time.time()
    if outstanding != data.get("azureml_missing_children") or "azureml_child_pending_since" not in data:
        # Older failed/cancelled parents may have deliberately unscheduled downstream nodes.
        # One more stable listing suffices when their publication window already elapsed.
        ended = run_start_timestamp(data.get("end_time"))
        recently_observed = max(data.get("cloud_last_active_at", 0), data.get("azureml_child_pending_since", 0))
        historic = now - recently_observed >= AZURE_CHILD_WAIT_SECONDS and ended != float("-inf")
        since = min(now, ended) if data["status"] in _CANCELLED | {"failed"} and historic else now
        data.update(azureml_missing_children=outstanding, azureml_child_pending_since=since)
        return False
    if now - data["azureml_child_pending_since"] < AZURE_CHILD_WAIT_SECONDS:
        return False
    if unlisted:
        data.update(
            cloud_sync_error=(
                f"Azure ML has not published child jobs or a node map for pipeline {data['remote_job_id']}. "
                "Run flowyml sync again to check for late results."
            ),
            cloud_sync_retryable=True,
        )
        return False
    if active or data["status"] not in _CANCELLED | {"failed"}:
        for name in missing:
            steps[name]["status"] = "unknown"
            steps[name].pop("success", None)
        data.update(
            cloud_sync_error=f"Azure ML parent {data['remote_job_id']} is {data['status']}, but final child results "
            f"are unavailable for {', '.join(outstanding)}. Run flowyml sync again to check for late results.",
            cloud_sync_retryable=True,
        )
        return False
    for name in missing:
        steps.setdefault(name, {}).update(status="skipped", success=False)
    return True


def _collect_outputs(data, provider):
    run_id = data["run_id"]
    records = []
    summary = {}
    for artifact in provider.discover_artifacts(data, run_id):
        record = asdict(artifact)
        record["type"] = record.pop("artifact_type")
        metrics = record.pop("metrics")
        summary.update(metrics or {})
        record.update(run_id=run_id, project=data.get("project"))
        records.append(record)
    return records, summary


def _databricks_repair_start(data, info):
    """A repair can start another task attempt under the same terminal run ID."""
    ended = run_start_timestamp(data.get("end_time"))
    if data["remote_platform"] != "databricks" or data.get("status") not in TERMINAL or ended == float("-inf"):
        return None
    for key, task in info.steps.items():
        old = (data.get("cloud_groups") or {}).get(key, {})
        if (
            task.cloud_job_name
            and task.cloud_job_name != old.get("cloud_job_name")
            and run_start_timestamp(task.start_time) > ended
        ):
            return task.start_time
    return None


def merge_cloud_status(data, info, platform):
    """Merge a provider observation for this run and its physical task attempts."""
    data["remote_platform"] = platform
    repair = _databricks_repair_start(data, info)
    if repair:
        data["cloud_repair_start"] = repair
    # Older releases recorded Azure heartbeat gaps as terminal failures.
    legacy_heartbeat = (
        platform == "azure_ml" and data.get("status") in TERMINAL and data.get("cloud_state") == "NotResponding"
    )
    if legacy_heartbeat or repair:
        for key in ("status", "end_time", "duration", "error", "success", "cloud_terminal_observed_at"):
            data.pop(key, None)
        data["cloud_sync_complete"] = False

    accepted = _accept_status(data.get("status"), info.status)
    if info.end_time and run_start_timestamp(info.end_time) < run_start_timestamp(data.get("cloud_repair_start")):
        accepted = False  # A snapshot of the terminal run predates the current Databricks repair.
    if accepted:
        data.update(status=info.status, cloud_state=info.state)
        if info.error:
            data["error"] = info.error
        if info.status in TERMINAL:
            data["success"] = info.status in _COMPLETED or info.status == "cached"
            if info.end_time:
                data["end_time"] = info.end_time
            if info.duration is not None:
                data["duration"] = info.duration
    if info.dashboard_url:
        data["dashboard_url"] = info.dashboard_url
    declared = getattr(info, "pipeline_nodes", None)
    if platform == "azure_ml" and declared is not None:
        data.setdefault("mode", "azureml_pipeline")
        # A job-ID-only reader can recover the graph before Azure indexes its workers.
        if declared and not data.get("azureml_nodes") and (not data.get("steps") or data.get("cloud_discovered_steps")):
            data["azureml_nodes"] = {name: [name] for name in declared}
    groups = {key: asdict(step) for key, step in info.steps.items()}
    return accepted, _merge_steps(data, groups, platform)


def sync_cloud_run(run, store, *, workspace=None, include_outputs=True, refresh=False):
    """Refresh a run by its provider job ID. Retain the last snapshot on service errors."""
    run_id = run["run_id"]
    refresh = refresh or bool(run.get("cloud_sync_error"))
    run = scope_run_files(cloud_metadata(run), store)

    def current_record():
        latest = cloud_metadata(store.load_run(run_id) or run)
        latest["project"] = run_project(latest, run.get("project"))
        return scope_run_files(latest, store, allow_legacy=run["_allow_legacy_run_files"])

    directory = run_files_directory(get_config().runs_dir, run)
    directory.mkdir(parents=True, exist_ok=True)
    lock = FileLock(directory / "cloud-sync.lock")
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return {**current_record(), "cloud_sync_pending": "Sync in progress"}
    try:
        data = current_record()
        if not _same_submission(cloud_metadata(run), data):
            return data
        if workspace:
            data.update(workspace)
        platform = cloud_platform(data)
        job_id = data.get("remote_job_id")
        if not platform or not job_id:
            return data
        if not refresh and not needs_cloud_sync(data):
            return data
        provider = get_provider(platform, data)
        data.update(is_remote=True, remote_platform=platform)
        try:
            info = provider.get_run_status(job_id)
            if info is None:
                raise RuntimeError(f"No status available from {platform}. Check the SDK and workspace access.")
        except Exception as exc:
            logger.warning("Cloud status unavailable for %s: %s", run_id, exc)
            return {
                **data,
                "cloud_sync_error": str(exc) or type(exc).__name__,
                "cloud_sync_retryable": is_retryable_provider_error(exc),
            }

        data.pop("cloud_sync_error", None)
        data.pop("cloud_sync_retryable", None)
        data.pop("cloud_sync_pending", None)
        accepted, groups_changed = merge_cloud_status(data, info, platform)
        artifacts, summary = [], {}
        if data["status"] in TERMINAL:
            settled = settle_cloud_steps(data)
            observe_log_status(
                data,
                data.get("end_time"),
                children_pending=not settled and not data.get("cloud_sync_error"),
            )
            if not settled or groups_changed or include_outputs:
                data["cloud_sync_complete"] = False
            else:
                data.setdefault("cloud_sync_complete", False)
            if include_outputs:
                try:
                    artifacts, summary = _collect_outputs(data, provider)
                    data["cloud_sync_complete"] = settled
                    data.pop("cloud_outputs_pending_since", None)
                except CloudOutputsPendingError as exc:
                    now = time.time()
                    since = data.setdefault("cloud_outputs_pending_since", now)
                    if now - since < CLOUD_OUTPUT_WAIT_SECONDS:
                        if not data.get("cloud_sync_error"):
                            data["cloud_sync_pending"] = str(exc)
                    else:
                        data.update(
                            cloud_sync_error=f"{exc}. Run flowyml sync again to check for late outputs.",
                            cloud_sync_retryable=True,
                        )
                except Exception as exc:
                    logger.warning("Cloud outputs unavailable for %s: %s", run_id, exc)
                    data.update(
                        cloud_sync_error=str(exc) or type(exc).__name__,
                        cloud_sync_retryable=is_retryable_provider_error(exc),
                    )
            if not settled and not data.get("cloud_sync_error"):
                data.setdefault("cloud_sync_pending", "Waiting for final child job states")
        elif accepted and info.status != "unknown":
            observe_log_status(data)

        def matches(current):
            return _same_submission(data, current)

        snapshot = {**data, "metrics": {**(data.get("metrics") or {}), **summary}} if summary else data
        try:
            saved = store.save_run_for_attempt(
                run_id,
                public_run_record(snapshot),
                matches=matches,
                artifacts=artifacts,
            )
        except Exception as exc:
            if not artifacts:
                raise
            data.update(
                cloud_sync_complete=False,
                cloud_sync_error=f"Could not index cloud outputs: {exc}",
                cloud_sync_retryable=is_retryable_provider_error(exc),
            )
            saved = store.save_run_for_attempt(run_id, public_run_record(data), matches=matches)
        else:
            data = snapshot
        if not saved:
            return current_record()
        if data["status"] not in TERMINAL:
            # A stop may have landed while this poll was calling the provider.
            data["status"] = store.get_run_status(run_id) or data["status"]
        try:
            _update_run_file(directory, data)
        except (OSError, ValueError) as exc:
            data["cloud_sync_complete"] = False
            data["cloud_sync_error"] = f"Could not update the local run JSON: {exc}"
            data["cloud_sync_retryable"] = False
            store.save_run_for_attempt(run_id, public_run_record(data), matches=matches)
        return data
    finally:
        lock.release()
