"""Synchronize a recorded remote job with its owning FlowyML project."""

import math
import shlex
import time
from typing import TYPE_CHECKING, Any

from flowyml.core.execution_status import TERMINAL_RUN_STATES, UNSUCCESSFUL_RUN_STATES
from flowyml.ui.backend.provider_errors import FollowReadErrors

if TYPE_CHECKING:
    from flowyml.storage.sql import SQLMetadataStore


class RunSyncError(RuntimeError):
    """The recorded job or its synchronization failed."""

    def __init__(self, message, run=None):
        super().__init__(message)
        from flowyml.utils.run_logs import public_run_record

        self.run = public_run_record(run) if run is not None else None


class RunMonitor:
    timeout_error = TimeoutError
    replaced_error = RunSyncError

    def __init__(self, run_id, timeout=None, *, remote_job_id=None, project=None, run_file_id=None):
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError("timeout must be finite and nonnegative")
        self.run_id = run_id
        self.deadline = time.monotonic() + timeout if timeout is not None else None
        self.remote_job_id = remote_job_id
        self.project = project
        self.start_time = None
        self.run_file_id = run_file_id

    def observe(self, run):
        """Keep all reads attached to the execution first seen by this caller."""
        job_id = run.get("remote_job_id")
        started = run.get("start_time")
        file_id = run.get("run_file_id")
        if (
            (self.remote_job_id and job_id != self.remote_job_id)
            or (self.start_time and started != self.start_time)
            or (self.run_file_id and file_id != self.run_file_id)
            or (self.project is not None and "project" in run and self.project != (run["project"] or ""))
        ):
            raise self.replaced_error(
                f"Run {self.run_id} now refers to a different execution. Reopen it to follow the new attempt.",
            )
        self.remote_job_id = job_id or self.remote_job_id
        self.start_time = started or self.start_time
        self.run_file_id = file_id or self.run_file_id
        if "project" in run:
            self.project = run["project"] or ""

    def remaining(self):
        if self.deadline is None:
            return None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            run = shlex.quote(self.run_id)
            if self.project is not None:
                run += " --project " + shlex.quote(self.project)
            raise self.timeout_error(
                f"Timed out waiting for {self.run_id}. Reconnect with flowyml logs {run} --follow"
                f" or flowyml sync {run} --wait for a remote run.",
            )
        return remaining

    def sleep(self, seconds):
        remaining = self.remaining()
        time.sleep(min(seconds, remaining) if remaining is not None else seconds)


def synchronize_record(monitor, run, store, *, wait, refresh, workspace=None, on_update=None):
    """Refresh a single recorded attempt and optionally follow it through output indexing."""
    from flowyml.ui.backend.cloud_providers import cloud_metadata, cloud_platform
    from flowyml.ui.backend.cloud_sync import sync_cloud_run

    if not run:
        raise RunSyncError(f"Run {monitor.run_id} was not found")
    run = cloud_metadata(run)
    monitor.observe(run)
    if not run.get("remote_job_id"):
        raise RunSyncError(f"Run {monitor.run_id} has no remote job ID")
    if not workspace and not cloud_platform(run):
        raise RunSyncError("Unknown remote provider. For a legacy Azure ML run supply --stack STACK to flowyml sync.")

    failures = FollowReadErrors(wait)
    while True:
        monitor.remaining()
        run = sync_cloud_run(run, store, workspace=workspace, refresh=refresh)
        monitor.observe(run)
        error = run.get("cloud_sync_error")
        pending = run.get("cloud_sync_pending")
        if error:
            failures.failed("sync", RunSyncError(error, run), retryable=bool(run.get("cloud_sync_retryable")))
            message = f"{error} (retrying)"
        else:
            failures.succeeded("sync")
            message = pending
            if not pending:
                refresh = False
        if on_update:
            on_update(run, message)
        monitor.remaining()
        if not wait:
            return run
        if not error and not pending and run["status"] in TERMINAL_RUN_STATES and run.get("cloud_sync_complete"):
            if run["status"] in UNSUCCESSFUL_RUN_STATES:
                raise RunSyncError(run.get("error") or f"Remote job {run['status']}", run)
            return run
        monitor.sleep(5)


def sync_run(
    run_id: str,
    *,
    wait: bool = False,
    timeout: float | None = None,
    refresh: bool = False,
    project: str | None = None,
    store: "SQLMetadataStore | None" = None,
) -> dict[str, Any]:
    """Refresh a recorded remote run and return its local status, steps and metrics.

    FlowyML discovers the owning project or configured SQL metadata store. Supply
    a project name or an explicit store to select between identical run IDs. An
    empty project selects unassigned runs. Discovered artifacts
    are indexed in that same store. With wait=True, follow through final output
    collection. The timeout in seconds is checked between provider calls.
    RunSyncError.run contains the observed record for a terminal job failure.
    """
    from itertools import chain
    from flowyml.storage.run_stores import AmbiguousRunError, find_stored_run
    from flowyml.utils.run_logs import public_run_record
    from flowyml.ui.backend.dependencies import iter_metadata_stores

    if timeout is not None and not wait:
        raise ValueError("timeout requires wait=True")
    monitor = RunMonitor(run_id, timeout, project=project)
    monitor.remaining()
    stores = iter_metadata_stores()
    if store is not None:
        others = ((p, s) for p, s in stores if s.engine.url != store.engine.url)
        stores = chain(((None, store),), others)
    try:
        run, owner = find_stored_run(run_id, stores, project=project, source_store=store)
    except AmbiguousRunError as exc:
        raise RunSyncError(str(exc)) from exc
    return public_run_record(synchronize_record(monitor, run, owner, wait=wait, refresh=refresh))
