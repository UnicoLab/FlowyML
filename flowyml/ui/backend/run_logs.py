"""Read the same resumable log snapshots for the dashboard and the CLI."""

import hashlib
import json
import tempfile
import time
from copy import deepcopy
from dataclasses import dataclass

from filelock import FileLock, Timeout
from pathlib import Path

from flowyml.ui.backend.cloud_providers import TERMINAL, AzureProvider, cloud_platform, detect_provider
from flowyml.ui.backend.log_events import LOG_SETTLE_SECONDS, LogPhase, log_phase, observe_log_status
from flowyml.ui.backend.provider_errors import CachedLogReadError, FollowReadErrors, is_retryable_provider_error
from flowyml.utils.config import get_config
from flowyml.utils.run_logs import run_files_directory, step_log_path


def _digest(text):
    return hashlib.blake2s(text.encode(), digest_size=12).hexdigest()


LOG_PAGE_SIZE = 64 * 1024


def log_pages(text, offset=0, cursor=None, page_size=None):
    """Page one snapshot in Unicode code points and fingerprint each emitted prefix."""
    if page_size is not None and page_size < 1:
        raise ValueError("Log page size must be positive")
    reset = offset < 0 or offset > len(text)
    start = 0 if reset else offset
    digest = hashlib.blake2s(digest_size=12)
    # A resumed stream may already have many megabytes. Hash its prefix once,
    # then extend that same hash as we deliver the rest of this snapshot.
    for pos in range(0, start, LOG_PAGE_SIZE):
        digest.update(text[pos : min(pos + LOG_PAGE_SIZE, start)].encode())
    if not reset and cursor is not None and cursor != digest.hexdigest():
        start, reset = 0, True
        digest = hashlib.blake2s(digest_size=12)
    while True:
        end = len(text) if page_size is None else min(start + page_size, len(text))
        chunk = text[start:end]
        digest.update(chunk.encode())
        yield {"logs": chunk, "offset": end, "cursor": digest.hexdigest(), "reset": reset, "has_more": end < len(text)}
        if end == len(text):
            return
        start, reset = end, False


def log_delta(text, offset=0, cursor=None):
    """Return the full delta for existing callers."""
    return next(log_pages(text, offset, cursor))


def appended_text(previous, current):
    """Emit only new lines on non-replaceable outputs such as terminals."""
    if current.startswith(previous):
        return current[len(previous) :]
    from difflib import SequenceMatcher

    before, after = previous.splitlines(keepends=True), current.splitlines(keepends=True)
    changes = SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
    return "".join(line for op, _, _, start, end in changes if op in {"insert", "replace"} for line in after[start:end])


def _single_job(run):
    job = str(run.get("remote_job_id") or "")
    platform = cloud_platform(run)
    return (
        platform == "aws_batch"
        or "/customJobs/" in job
        or (platform == "sagemaker" and ":pipeline/" not in job)
        or (
            platform == "azure_ml"
            and run.get("mode") != "azureml_pipeline"
            and not run.get("azureml_nodes")
            and not run.get("cloud_groups")
        )
    )


def _log_source(run, step):
    details = (run.get("steps") or {}).get(step, {})
    return details.get("cloud_job_name") or details.get("cloud_task_id") or details.get("cloud_group") or step


def _resolve_log_record(run):
    if not (run.get("_run_file_scope") or run.get("run_file_id") or run.get("remote_job_id")):
        from flowyml.storage.run_stores import find_stored_run
        from flowyml.ui.backend.dependencies import iter_metadata_stores

        record, _ = find_stored_run(
            run["run_id"],
            iter_metadata_stores(),
            project=run.get("project"),
            start_time=run.get("start_time"),
        )
        if record:
            return record
    return run


def local_log_files(run):
    """Return the local step files for this execution, preferring original worker stdout."""
    directory = run_files_directory(get_config().runs_dir, _resolve_log_record(run))
    return {
        path.stem: path
        for folder in ("logs", "worker-logs")
        for path in (directory / folder).glob("*.log")
        if path.resolve().is_relative_to(directory.resolve()) and path.is_file()
    }


def log_channels(run, provider=None):
    """Enumerate physical log sources once when multiple logical steps share a worker."""
    steps = run.get("steps") or {}
    channels = [None] if run.get("remote_job_id") and (provider or detect_provider(run)) else []
    seen = set()
    local_names = local_log_files(run)
    for name in dict.fromkeys([*steps, *sorted(local_names)]):
        if name not in local_names:
            if channels and _single_job(run):
                continue
            key = _log_source(run, name)
            if key in seen:
                continue
            seen.add(key)
        channels.append(name)
    return channels


@dataclass(frozen=True)
class LogSnapshot:
    text: str
    source: str
    error: str | None
    finished: bool
    retryable: bool = False


def read_log_snapshot(run, step, provider=None, *, prefer_archive=False):
    """Read one channel and determine whether it has had its final provider read."""
    root = get_config().runs_dir
    run = _resolve_log_record(run)
    directory = run_files_directory(root, run)
    local = ""
    if step is not None:
        for worker in (True, False):
            path = step_log_path(root, run["run_id"], step, worker=worker, run=run)
            if path.is_file():
                local = path.read_bytes().decode("utf-8", errors="replace")
                break
    job_id = run.get("remote_job_id")
    provider = provider or detect_provider(run)
    phase = log_phase(run)
    finished = phase == LogPhase.FINISHED
    if not job_id or not provider:
        return LogSnapshot(local, "local", None, finished)
    if step is not None and step not in (run.get("steps") or {}):
        return LogSnapshot(local, "local" if local else "cloud_logging", None, finished)

    if prefer_archive and isinstance(provider, AzureProvider):
        try:
            archived = provider.archived_log(run, step, job_id)
        except (OSError, ValueError):
            # A local archive can be missing or undergoing repair. The normal
            # read below can still recover logs, or return the actual diagnostic.
            archived = None
        if archived is not None:
            # One-shot readers may be offline. Never mark an archived read as the
            # successful final live request needed by a concurrent follower.
            return LogSnapshot(archived, "cloud_logging", None, finished)

    details = (run.get("steps") or {}).get(step, {})
    key = None if _single_job(run) else _log_source(run, step)
    cache = directory / "cloud-logs" / _digest(json.dumps([job_id, key]))
    cache.parent.mkdir(parents=True, exist_ok=True)
    state = json.dumps([run.get("status"), details.get("status"), phase])
    stamp = cache.with_suffix(".state")

    def snapshot(text, error=None, *, ready=finished, retryable=False):
        # A callback may arrive before the first cloud page, or outlive a service outage.
        if local and not text:
            return LogSnapshot(local, "local", error, ready, retryable)
        return LogSnapshot(text, "cloud_logging", error, ready, retryable)

    lock = FileLock(cache.with_suffix(".lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        # Another process may still be fetching the final page.
        return snapshot(cache.read_bytes().decode("utf-8", errors="replace") if cache.is_file() else "", ready=False)
    try:
        previous = cache.read_bytes().decode("utf-8", errors="replace") if cache.is_file() else ""
        # Share a provider request across concurrent viewers. State transitions
        # bypass this short cache so the last update includes the terminal tail.
        prior_state = stamp.read_text() if stamp.is_file() else None
        if prior_state == state and time.time() - stamp.stat().st_mtime < 1:
            return snapshot(previous)
        try:
            settling = phase == LogPhase.SETTLING or (finished and prior_state != state)
            text = provider.get_step_logs(
                {**run, "cloud_logs_settling": settling, "require_cloud_log_refresh": True},
                step,
                job_id,
            )
        except Exception as exc:
            fallback = exc.cached_text if isinstance(exc, CachedLogReadError) else previous
            return snapshot(
                fallback,
                str(exc) or type(exc).__name__,
                ready=False,
                retryable=is_retryable_provider_error(exc),
            )
        if text != previous and text:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=cache.parent,
                delete=False,
            ) as handle:
                handle.write(text)
            try:
                Path(handle.name).replace(cache)
            finally:
                Path(handle.name).unlink(missing_ok=True)
        stamp.write_text(state)
        return snapshot(text or previous)
    finally:
        lock.release()


def read_log(run, step, provider=None):
    """Return the snapshot text, source and diagnostic for one-shot readers."""
    snapshot = read_log_snapshot(run, step, provider, prefer_archive=True)
    return snapshot.text, snapshot.source, snapshot.error


def job_log_messages(provider, job_id, scope, interval=None):
    """Observe a provider job directly for SDK callers that have only its remote ID."""
    from flowyml.ui.backend.cloud_sync import merge_cloud_status, settle_cloud_steps

    run = {
        **scope,
        "remote_job_id": job_id,
        "run_id": _digest(json.dumps([job_id, scope], sort_keys=True, default=str)),
        "steps": deepcopy(scope.get("steps") or {}),
        "cloud_groups": deepcopy(scope.get("cloud_groups") or {}),
    }
    platform = cloud_platform(run)
    seen = {}
    fragments = {}
    children_pending_since = None
    errors = FollowReadErrors(interval is not None)
    while True:
        if isinstance(provider, AzureProvider):
            provider.run.update(
                {field: run[field] for field in ("status", "cloud_state", "cloud_groups") if field in run},
            )
        try:
            info = provider.get_run_status(job_id)
        except Exception as exc:
            errors.failed("status", exc)
            time.sleep(interval)
            continue
        if info is None:
            errors.failed("status", RuntimeError(f"No status available for remote job {job_id}"), retryable=True)
            time.sleep(interval)
            continue
        errors.succeeded("status")
        merge_cloud_status(run, info, platform)
        run.pop("cloud_sync_error", None)
        pending = False
        if run["status"] in TERMINAL:
            if platform == "azure_ml":
                pending = not settle_cloud_steps(run)
            else:
                pending = any(group.get("status") not in TERMINAL for group in run["cloud_groups"].values())
                if pending:
                    if children_pending_since is None:
                        children_pending_since = time.time()
                    elif time.time() - children_pending_since >= LOG_SETTLE_SECONDS:
                        run["cloud_sync_error"] = f"Final task status unavailable for remote job {job_id}"
        if run.get("cloud_sync_error"):
            errors.failed("children", RuntimeError(run["cloud_sync_error"]), retryable=True)
        else:
            errors.succeeded("children")
        if not pending:
            children_pending_since = None
        observe_log_status(run, run.get("end_time"), children_pending=pending)
        finished = log_phase(run) == LogPhase.FINISHED
        channels = log_channels(run, provider)
        sources = {_log_source(run, name) for name in channels}
        # A retry starts a new physical log. Preserve the last unterminated line
        # of its predecessor before emitting any output from the new worker.
        for source in list(fragments):
            if source not in sources:
                name, fragment = fragments.pop(source)
                for line in fragment.splitlines():
                    yield {"timestamp": None, "severity": "INFO", "step": name, "message": line, "is_finished": False}
        for name in channels:
            snapshot = read_log_snapshot(run, name, provider, prefer_archive=interval is None)
            finished = finished and snapshot.finished
            source = _log_source(run, name)
            channel = ("logs", source)
            if snapshot.error:
                errors.failed(channel, RuntimeError(snapshot.error), retryable=snapshot.retryable)
                continue
            errors.succeeded(channel)
            text = snapshot.text
            if interval is not None:
                # Defer the unterminated line until all channels have a successful
                # final read. A following page can also complete a trailing CRLF.
                complete = text[:-1] if text.endswith("\r") else text
                end = max(complete.rfind("\n"), complete.rfind("\r")) + 1
                if end < len(text):
                    fragments[source] = (name, text[end:])
                else:
                    fragments.pop(source, None)
                text = text[:end]
            delta = appended_text(seen.get(source, ""), text)
            seen[source] = text
            for line in delta.splitlines():
                yield {"timestamp": None, "severity": "INFO", "step": name, "message": line, "is_finished": False}
        if interval is None:
            return
        if finished:
            for name, fragment in fragments.values():
                for line in fragment.splitlines():
                    yield {"timestamp": None, "severity": "INFO", "step": name, "message": line, "is_finished": False}
            yield {
                "timestamp": run.get("end_time"),
                "severity": "INFO",
                "message": f"Job {run['status']}",
                "is_finished": True,
            }
            return
        time.sleep(interval)
