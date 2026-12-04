"""Follow the recorded run from submission through its final local sync."""

import rich_click as click

from flowyml.storage.run_stores import AmbiguousRunError, find_stored_run
from flowyml.tracking.sync import RunMonitor as RecordedRunMonitor
from flowyml.tracking.sync import RunSyncError, synchronize_record
from flowyml.ui.backend.provider_errors import FollowReadErrors


class MonitoringTimeout(click.ClickException):
    exit_code = 124


class RunReplaced(click.ClickException):
    """The recorded run ID now belongs to a different execution."""


class RunMonitor(RecordedRunMonitor):
    timeout_error = MonitoringTimeout
    replaced_error = RunReplaced


def _find_run(monitor):
    from flowyml.ui.backend.dependencies import iter_metadata_stores

    try:
        return find_stored_run(monitor.run_id, iter_metadata_stores(), project=monitor.project)
    except AmbiguousRunError as exc:
        if (monitor.run_file_id or monitor.remote_job_id) and monitor.project is None:
            # A caller following its own submission already knows the provider's job ID.
            try:
                selected = find_stored_run(
                    monitor.run_id,
                    iter_metadata_stores(),
                    remote_job_id=monitor.remote_job_id,
                    run_file_id=monitor.run_file_id,
                )
            except AmbiguousRunError:
                selected = (None, None)
            if selected[0]:
                return selected
        raise click.ClickException(f"{exc} Use --project NAME.") from exc


def _azure_workspace(run, stack_name):
    from flowyml.plugins.stack_config import get_stack_manager
    from flowyml.stacks.azure import AzureMLOrchestrator
    from flowyml.ui.backend.cloud_providers import cloud_platform

    config = get_stack_manager().get_stack(stack_name)
    orchestrator = config.to_stack().orchestrator if config else None
    if not isinstance(orchestrator, AzureMLOrchestrator):
        raise click.ClickException(f"Stack {stack_name} has no Azure ML orchestrator")
    workspace = {k: getattr(orchestrator, k) for k in ("subscription_id", "resource_group", "workspace_name")}
    if cloud_platform(run) not in (None, "azure_ml") or any(run.get(k) and run[k] != v for k, v in workspace.items()):
        raise click.ClickException("The selected stack differs from the recorded submission")
    return {**workspace, "platform": "azure_ml"}


def sync_run(monitor, *, wait, stack_name=None, refresh=False):
    from flowyml.ui.backend.cloud_providers import cloud_metadata

    run, store = _find_run(monitor)
    workspace = _azure_workspace(cloud_metadata(run), stack_name) if stack_name and run else None
    last_status = last_message = None

    def report(record, message):
        nonlocal last_status, last_message
        if record["status"] != last_status:
            click.echo(f"{monitor.run_id}  {record['status']}")
            last_status = record["status"]
        if message and message != last_message:
            click.echo(message, err=True)
        last_message = message

    try:
        synchronize_record(monitor, run, store, wait=wait, refresh=refresh, workspace=workspace, on_update=report)
    except RunSyncError as exc:
        if exc.run:
            report(exc.run, None)
        raise click.ClickException(str(exc)) from exc


def show_logs(monitor, *, step=None, tail=100, follow=False):
    from flowyml.ui.backend.cloud_providers import TERMINAL, cloud_metadata, detect_provider
    from flowyml.ui.backend.cloud_sync import needs_cloud_sync, sync_cloud_run
    from flowyml.ui.backend.log_events import LogPhase, log_phase
    from flowyml.ui.backend.run_logs import appended_text, log_channels, read_log_snapshot

    run_id = monitor.run_id
    seen, workers = {}, {}
    failures = FollowReadErrors(follow)
    previous_status = None
    previous_errors = {}
    while True:
        monitor.remaining()
        record, store = _find_run(monitor)
        if record is None and monitor.project is not None:
            raise click.ClickException(f"Run {run_id} was not found in the selected project")
        run = cloud_metadata(record or {"run_id": run_id})
        monitor.observe(run)
        if needs_cloud_sync(run):
            run = sync_cloud_run(run, store, include_outputs=False)
            monitor.observe(run)
        channels = log_channels(run)
        if not record and not channels:
            raise click.ClickException(f"Run {run_id} was not found")
        status = run.get("status", "running")
        steps = run.get("steps") or {}
        if step and step not in steps and step not in channels:
            still_discovering = (
                run.get("remote_job_id")
                and status not in TERMINAL
                and (not steps or run.get("cloud_discovered_steps") or run.get("cloud_sync_error"))
            )
            if not (follow and still_discovering):
                raise click.ClickException(f"Unknown step {step}")
        if status != previous_status:
            click.echo(f"{run_id}  {status}", err=True)
            previous_status = status
        provider = detect_provider(run)
        finished = log_phase(run) == LogPhase.FINISHED
        errors = {}
        if run.get("cloud_sync_error"):
            errors[("status", None)] = (run["cloud_sync_error"], run.get("cloud_sync_retryable"))
        for name in [step] if step else channels:
            monitor.remaining()
            snapshot = read_log_snapshot(run, name, provider, prefer_archive=not follow)
            finished = finished and snapshot.finished
            worker = steps.get(name, {}).get("cloud_job_name") if name is not None else None
            if worker:
                if name in workers and workers[name] != worker:
                    # Identical startup messages from a retried worker are new output.
                    seen.pop(name, None)
                workers[name] = worker
            if snapshot.error:
                errors[("logs", name, workers.get(name))] = (snapshot.error, snapshot.retryable)
            text = snapshot.text
            content = appended_text(seen.get(name, ""), text)
            if content:
                if name not in seen and tail:
                    content = "".join(content.splitlines(keepends=True)[-tail:])
                if not step:
                    click.echo(f"[{name or 'job'}]", err=True)
                click.echo(content, nl=False)
            if text:
                seen[name] = text
        for source in previous_errors.keys() - errors.keys():
            failures.succeeded(source)
        for source, (message, retryable) in errors.items():
            failures.failed(source, click.ClickException(message), retryable=bool(retryable))
        last_messages = {message for message, _ in previous_errors.values()}
        for message in sorted({message for message, _ in errors.values()} - last_messages):
            click.echo(f"{message} (retrying)", err=True)
        previous_errors = errors
        if not follow or (finished and not errors):
            return
        monitor.sleep(2)


def follow_submission(monitor):
    try:
        show_logs(monitor, tail=0, follow=True)
    except (MonitoringTimeout, RunReplaced):
        raise
    except click.ClickException:
        # Save available outputs and surface the provider's final failure reason.
        sync_run(monitor, wait=True)
        raise
    sync_run(monitor, wait=True)
