from flowyml.ui.backend import dependencies
from contextlib import nullcontext
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from flowyml.storage.run_stores import (
    AmbiguousRunError,
    find_stored_run,
    move_project_runs,
    run_project,
    run_start_timestamp,
)
from flowyml.storage.sql import RunProjectConflictError
from flowyml.utils.run_logs import public_run_record
import json
import time

import anyio
from flowyml.ui.backend.cloud_providers import TERMINAL, cloud_metadata, cloud_platform, detect_provider
from flowyml.ui.backend.cloud_sync import (
    ProviderStopError,
    StopTargetError,
    needs_cloud_sync,
    stop_recorded_run,
    sync_cloud_run,
)
from flowyml.ui.backend.run_logs import LOG_PAGE_SIZE
from flowyml.ui.backend.dependencies import get_store

from flowyml.ui.backend.project_scope import ProjectRecords

router = APIRouter()


def _iter_metadata_stores():
    return dependencies.iter_metadata_stores()


def _run_order(pair):
    run, _ = pair
    return run_start_timestamp(run.get("start_time") or run.get("created_at")), run["run_id"], run.get("project") or ""


@router.get("/")
async def list_runs(
    limit: Annotated[int, Query(ge=1, le=1000)] = 20,
    project: str | None = None,
    pipeline_name: str | None = None,
    status: str | None = None,
    unassigned: bool = False,
):
    """List all runs, optionally filtered by project, pipeline_name, and status."""
    try:
        records = ProjectRecords(_iter_metadata_stores())
        synced_runs = []
        for run, store in sorted(records.runs(project, pipeline_name), key=_run_order, reverse=True):
            if len(synced_runs) >= limit:
                break
            if unassigned and run["project"] is not None:
                continue
            if needs_cloud_sync(run):
                run = await anyio.to_thread.run_sync(sync_cloud_run, run, store)
            if not status or run.get("status") == status:
                synced_runs.append(public_run_record(run))
        return {"runs": synced_runs}
    except Exception as e:
        raise HTTPException(500, detail="Failed to list runs") from e


class RunCreate(BaseModel):
    run_id: str
    pipeline_name: str
    status: str = "pending"
    start_time: str | None = None
    end_time: str | None = None
    duration: float | None = None
    metadata: dict = {}
    project: str | None = None
    metrics: dict | None = None
    parameters: dict | None = None
    match_attempt: bool = False


@router.post("/")
def create_run(run: RunCreate, project: str | None = None):
    """Create or update a run in its owning project, including worker progress writes."""
    assigned = run.project if run.project is not None else run.metadata.get("project")
    if project is not None and assigned is not None and project != assigned:
        raise HTTPException(422, detail="Run project differs from the requested project")
    requested = project if project is not None else assigned
    stores = list(_iter_metadata_stores())
    try:
        # A new API submission and a project move must agree on who owns the ID.
        dispatch = nullcontext() if run.match_attempt else stores[0][1].run_dispatch("project", (run.run_id,))
        with dispatch:
            return _save_selected_run(run, requested, stores)
    except RunProjectConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


def _save_selected_run(run, requested, stores):
    current, store = _find_run(
        run.run_id,
        requested,
        stores=stores,
        allow_previous_project=run.match_attempt,
        start_time=run.start_time if run.match_attempt else None,
        run_file_id=run.metadata.get("run_file_id") if run.match_attempt else None,
    )
    if current is None and run.match_attempt:
        return {"status": "superseded", "run_id": run.run_id, "saved": False}
    if store is None:
        store = next((s for name, s in stores if name and name == requested), None) or get_store()
    store_project = next((name for name, candidate in stores if candidate is store), None)
    owner = current["project"] if current else (requested if requested is not None else store_project)
    metadata = {
        **public_run_record(run.metadata),
        "pipeline_name": run.pipeline_name,
        "status": run.status,
        "start_time": run.start_time,
        "end_time": run.end_time,
        "duration": run.duration,
        "project": owner or ("" if store_project else None),
    }
    if run.metrics is not None:
        metadata["metrics"] = run.metrics
    if run.parameters is not None:
        metadata["parameters"] = run.parameters
    saved = store.save_project_run(
        run.run_id,
        metadata,
        project=owner,
        store_project=store_project,
        match_attempt=run.match_attempt,
    )
    result = {"status": "success" if saved else "superseded", "run_id": run.run_id}
    if run.match_attempt:
        result["saved"] = saved
    return result


@router.get("/{run_id}")
def get_run(run_id: str, project: str | None = None):
    """Get details for a specific run.

    For remote (cloud) runs that are still 'submitted', automatically
    syncs the latest status from the cloud orchestrator.
    """
    run, store = _find_run(run_id, project)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    # ── Auto-sync cloud status for remote runs ──────────────────────────
    if needs_cloud_sync(run):
        run = sync_cloud_run(run, store)
    _apply_step_heartbeats(run, store)

    return public_run_record(run)


@router.get("/{run_id}/metrics")
def get_run_metrics(run_id: str, project: str | None = None):
    """Get metrics for a specific run."""
    store = _find_store_for_run(run_id, project)
    metrics = store.get_metrics(run_id)
    return {"metrics": metrics}


@router.get("/{run_id}/status")
def get_recorded_status(
    run_id: str,
    start_time: str | None = None,
    project: str | None = None,
    run_file_id: str | None = None,
):
    """Read the recorded worker state for its project and attempt."""
    row, _ = _find_run(
        run_id,
        project,
        start_time=start_time,
        run_file_id=run_file_id,
        summary_only=run_file_id is None,
        allow_previous_project=True,
    )
    if row is None:
        raise HTTPException(404, detail="Run or attempt not found")
    return {"run_id": run_id, "status": row.get("status") or "unknown"}


@router.get("/{run_id}/artifacts")
def get_run_artifacts(run_id: str, project: str | None = None):
    """Get artifacts for a specific run."""
    run, store = _find_run(run_id, project)
    if run is None:
        raise HTTPException(404, detail="Run not found")
    owner = run.get("project")
    return {
        "artifacts": [
            {**asset, "project": run_project(asset, owner), "run_project": owner}
            for asset in store.list_assets(run_id=run_id)
        ],
    }


class ProjectUpdate(BaseModel):
    project_name: str


@router.put("/{run_id}/project")
def update_run_project(run_id: str, update: ProjectUpdate, project: str | None = None):
    """Update the project for a run."""
    stores = list(_iter_metadata_stores())
    current, _ = _find_run(run_id, project, stores=stores)
    if current is None:
        raise HTTPException(404, detail="Run not found")
    destination = update.project_name
    try:
        move_project_runs(stores, [(run_id, current["project"], destination)])
    except KeyError as exc:
        raise HTTPException(404, detail="Run no longer exists in the source project") from exc
    except RunProjectConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    return {"status": "success", "project": destination}


def _find_run(run_id, project=None, *, stores=None, **identity):
    try:
        return find_stored_run(
            run_id,
            _iter_metadata_stores() if stores is None else stores,
            project=project,
            **identity,
        )
    except AmbiguousRunError as exc:
        raise HTTPException(409, detail={"message": str(exc), "projects": exc.projects}) from exc


def _find_store_for_run(run_id, project=None):
    _, store = _find_run(run_id, project)
    if store is None:
        raise HTTPException(404, detail="Run not found")
    return store


@router.get("/{run_id}/cloud-status")
async def get_cloud_status(run_id: str, project: str | None = None):
    """Refresh the recorded provider job and return its local lifecycle status."""
    run, store = _find_run(run_id, project)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    platform = cloud_platform(run)
    remote = bool(cloud_metadata(run).get("remote_job_id"))
    if remote and platform:
        run = await anyio.to_thread.run_sync(sync_cloud_run, run, store)
    status = run.get("status", "unknown")
    return {
        "run_id": run_id,
        "status": status,
        "is_remote": remote,
        "orchestrator_type": platform or ("unknown" if remote else "local"),
        "cloud_status": {
            "status": status,
            "is_finished": status in TERMINAL,
            "is_successful": status in ("completed", "cached"),
        }
        if remote
        else None,
        "cloud_error": run.get("cloud_sync_error"),
    }


class HeartbeatRequest(BaseModel):
    step_name: str
    status: str = "running"
    metrics: dict | None = None
    run_start_time: str | None = None
    run_file_id: str | None = None


HEARTBEAT_INTERVAL = 5
DEAD_THRESHOLD = 3


def _apply_step_heartbeats(run, store):
    """Attach the latest sample and derive liveness for active local steps."""
    if cloud_metadata(run).get("remote_job_id"):
        return []
    active = (run.get("status") or "").lower() not in TERMINAL
    stale_before = time.time() - HEARTBEAT_INTERVAL * DEAD_THRESHOLD
    steps = run.get("steps") or {}
    dead = []
    for name, (timestamp, metrics) in store.get_step_heartbeats(run["run_id"], run.get("start_time")).items():
        step = steps.get(name)
        if not isinstance(step, dict):
            continue
        step["last_heartbeat"] = timestamp
        if metrics:
            step["metrics"] = {**(step.get("metrics") or {}), **metrics}
        if active and step.get("status") == "running" and timestamp < stale_before:
            step.update(status="dead", success=False)
            dead.append(name)
    return sorted(dead)


@router.post("/{run_id}/steps/{step_name}/heartbeat")
def step_heartbeat(run_id: str, step_name: str, heartbeat: HeartbeatRequest, project: str | None = None):
    """Record a worker sample and return the instruction for its current attempt."""
    row, store = _find_run(
        run_id,
        project,
        start_time=heartbeat.run_start_time,
        run_file_id=heartbeat.run_file_id,
        summary_only=heartbeat.run_file_id is None,
        allow_previous_project=True,
    )
    if row is None:
        if heartbeat.run_start_time is not None or heartbeat.run_file_id is not None:
            current, _ = _find_run(run_id, project, summary_only=True)
            if current is not None:
                return {"action": "stop"}
        raise HTTPException(404, detail="Run not found")
    action = store.record_step_heartbeat(
        run_id,
        step_name,
        heartbeat.metrics,
        row.get("start_time"),
        run_file_id=heartbeat.run_file_id,
    )
    return {"action": action or "stop"}


@router.get("/{run_id}/dead-steps")
def get_dead_steps(run_id: str, project: str | None = None):
    """List running steps whose worker has missed three heartbeat intervals."""
    run, store = _find_run(run_id, project)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"dead_steps": _apply_step_heartbeats(run, store)}


@router.post("/{run_id}/stop")
async def stop_run(run_id: str, project: str | None = None):
    """Signal a run to stop."""
    run, store = await anyio.to_thread.run_sync(_find_run, run_id, project)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        return await anyio.to_thread.run_sync(stop_recorded_run, run, store)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    except StopTargetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProviderStopError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class LogChunk(BaseModel):
    content: str
    level: str = "INFO"
    timestamp: str | None = None
    run_start_time: str | None = None
    run_file_id: str | None = None


@router.post("/{run_id}/steps/{step_name}/logs")
async def post_step_logs(run_id: str, step_name: str, log_chunk: LogChunk, project: str | None = None):
    """Append and publish a chunk to the channel for the worker's project and attempt."""
    from flowyml.ui.backend.routers.websocket import manager
    from flowyml.utils.config import get_config
    from flowyml.utils.run_logs import step_log_path

    def write_log():
        record, _ = _find_run(
            run_id,
            project,
            start_time=log_chunk.run_start_time,
            run_file_id=log_chunk.run_file_id,
            allow_previous_project=True,
        )
        if record is None and (log_chunk.run_start_time is not None or log_chunk.run_file_id is not None):
            return None
        if record is None and project is not None:
            raise HTTPException(404, detail="Run not found in this project")
        try:
            path = step_log_path(get_config().runs_dir, run_id, step_name, run=record)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{log_chunk.timestamp or ''}] [{log_chunk.level}] {log_chunk.content}\n")
        return record or {"run_id": run_id}

    record = await anyio.to_thread.run_sync(write_log)
    if record is None:
        return {"status": "superseded"}
    await manager.broadcast_log(record, step_name, log_chunk.content)
    return {"status": "success"}


def _log_run(run_id, *, refresh, project=None, monitor=None, allow_empty=False):
    run, store = _find_run(run_id, project)
    data = cloud_metadata(run or {"run_id": run_id})
    if not run:
        if project is not None:
            raise HTTPException(404, detail="Run not found in this project")
        from flowyml.ui.backend.run_logs import log_channels

        try:
            recorded = log_channels(data)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
        if not recorded and not allow_empty:
            raise HTTPException(404, detail="Run not found")
    if monitor is not None:
        monitor.observe(data)
    if refresh and needs_cloud_sync(data):
        data = sync_cloud_run(data, store, include_outputs=False)
        if monitor is not None:
            monitor.observe(data)
    return data


LogPageSize = Annotated[int, Query(ge=1, le=1024 * 1024)]


def _snapshot_pages(data, step, offset, cursor, page_size):
    from flowyml.ui.backend.run_logs import log_pages, read_log_snapshot

    snapshot = read_log_snapshot(data, step)
    error = snapshot.error or data.get("cloud_sync_error")
    retryable = snapshot.retryable if snapshot.error else bool(data.get("cloud_sync_retryable"))
    return (
        {
            **page,
            "source": snapshot.source,
            "error": error,
            "retryable": retryable,
            "finished": snapshot.finished and not page["has_more"] and not error,
        }
        for page in log_pages(snapshot.text, offset, cursor, page_size)
    )


def _log_page(run_id, step, offset, cursor, refresh, page_size=None, project=None, allow_empty=False):
    data = _log_run(run_id, refresh=refresh, project=project, allow_empty=allow_empty)
    return next(_snapshot_pages(data, step, offset, cursor, page_size))


@router.get("/{run_id}/steps/{step_name}/logs")
async def get_step_logs(
    run_id: str,
    step_name: str,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: str | None = None,
    page_size: LogPageSize | None = None,
    project: str | None = None,
):
    """Read from an offset, or replace a snapshot when its prefix changed."""
    return await anyio.to_thread.run_sync(_log_page, run_id, step_name, offset, cursor, True, page_size, project, True)


@router.get("/{run_id}/logs/tail")
async def get_log_tail(
    run_id: str,
    step: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: str | None = None,
    page_size: LogPageSize | None = None,
    project: str | None = None,
):
    """Read one job or step channel using the same resume cursor as the stream."""
    return await anyio.to_thread.run_sync(_log_page, run_id, step, offset, cursor, True, page_size, project)


@router.get("/{run_id}/logs/stream")
async def stream_run_logs(
    run_id: str,
    request: Request,
    step: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: str | None = None,
    page_size: LogPageSize = LOG_PAGE_SIZE,
    project: str | None = None,
):
    """Stream snapshots and subsequent deltas. EventSource reconnects with Last-Event-ID."""
    from time import monotonic
    from starlette.responses import StreamingResponse

    resume = request.headers.get("last-event-id", "").split(".", 1)
    if len(resume) == 2 and len(resume[0]) <= 18 and resume[0].isdigit():
        offset, cursor = int(resume[0]), resume[1]

    from flowyml.tracking.sync import RunMonitor, RunSyncError

    monitor = RunMonitor(run_id, project=project)

    def poll(position, fingerprint, refresh):
        data = _log_run(run_id, refresh=refresh, project=monitor.project, monitor=monitor)
        return _snapshot_pages(data, step, position, fingerprint, page_size)

    try:
        initial = await anyio.to_thread.run_sync(poll, offset, cursor, True)
    except RunSyncError as exc:
        raise HTTPException(409, detail=str(exc)) from exc

    async def events(pages):
        next_status = monotonic() + 5
        while not await request.is_disconnected():
            page = await anyio.to_thread.run_sync(next, pages)
            position, fingerprint = page["offset"], page["cursor"]
            yield f"id: {position}.{fingerprint}\ndata: {json.dumps(page)}\n\n"
            if page["has_more"]:
                continue
            if page["finished"] or (page["error"] and not page["retryable"]):
                break
            del pages
            await anyio.sleep(2)
            refresh = monotonic() >= next_status
            if refresh:
                next_status = monotonic() + 5
            try:
                pages = await anyio.to_thread.run_sync(poll, position, fingerprint, refresh)
            except (HTTPException, RunSyncError) as exc:
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                message = detail.get("message") if isinstance(detail, dict) else detail
                ended = {**page, "logs": "", "error": message, "retryable": False, "reset": False, "finished": True}
                yield f"data: {json.dumps(ended)}\n\n"
                break

    return StreamingResponse(
        events(initial),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{run_id}/logs")
async def get_run_logs(run_id: str, project: str | None = None):
    """Read the recorded parent and step logs for the owning provider."""
    from flowyml.ui.backend.run_logs import log_channels, read_log

    def snapshot():
        run = _log_run(run_id, refresh=True, project=project)
        provider = detect_provider(run)
        parent, _, error = read_log(run, None, provider)
        steps = run.get("steps") or {}
        logs, errors, seen = {}, {}, {}
        if error:
            errors["job"] = error
        for name in dict.fromkeys([*steps, *(s for s in log_channels(run) if s is not None)]):
            key = steps.get(name, {}).get("cloud_job_name") or name
            if key not in seen:
                seen[key] = read_log(run, name, provider)
            logs[name], _, error = seen[key]
            if error:
                errors[name] = error
        return {"logs": logs, "job_logs": parent, "errors": errors}

    return await anyio.to_thread.run_sync(snapshot)


@router.get("/{run_id}/training-history")
def get_training_history(run_id: str, project: str | None = None):
    """Get training history (per-epoch metrics) for a run.

    This combines:
    1. Training history from model artifacts (saved by FlowymlKerasCallback)
    2. Per-epoch metrics saved in the metrics table

    Returns a consolidated training history suitable for visualization.
    """
    store = _find_store_for_run(run_id, project)

    # Get per-epoch metrics from the metrics table
    from math import isfinite

    metrics = store.get_metrics(run_id, include_summary=False)
    aliases = {"loss": "train_loss", "accuracy": "train_accuracy", "acc": "train_accuracy", "val_acc": "val_accuracy"}
    epoch_metrics = {}
    metric_names = {}
    for metric in metrics:
        name = aliases.get(metric["name"], metric["name"])
        if not name or name == "epochs":
            continue
        metric_names[name] = None
        value = metric["value"]
        epoch_metrics.setdefault(metric["step"] or 0, {})[name] = (
            value if value is not None and isfinite(value) else None
        )
    epochs = sorted(epoch_metrics)
    training_history_from_metrics = {"epochs": [epoch + 1 for epoch in epochs]}
    for name in metric_names:
        training_history_from_metrics[name] = [epoch_metrics[epoch].get(name) for epoch in epochs]

    # Also try to get training history from model artifacts
    final_history, source = training_history_from_metrics, "metrics"
    for artifact in store.list_assets(run_id=run_id):
        for metadata in (artifact, artifact.get("properties"), artifact.get("metadata")):
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except ValueError:
                    continue
            candidate = metadata.get("training_history") if isinstance(metadata, dict) else None
            if isinstance(candidate, dict) and isinstance(candidate.get("epochs"), list):
                if len(candidate["epochs"]) > len(final_history["epochs"]):
                    final_history, source = candidate, "artifact"

    # Clean up empty arrays
    cleaned_history = {k: v for k, v in final_history.items() if v and (not isinstance(v, list) or len(v) > 0)}

    return {
        "training_history": cleaned_history,
        "has_history": len(cleaned_history.get("epochs", [])) > 0,
        "total_epochs": len(cleaned_history.get("epochs", [])),
        "source": source,
    }
