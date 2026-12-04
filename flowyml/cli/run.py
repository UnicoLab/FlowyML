"""Pipeline execution CLI commands."""

from contextlib import nullcontext
from typing import Any


def run_pipeline(
    pipeline_name: str,
    stack: str | None = None,
    env: str | None = None,
    dry_run: bool = False,
    context_params: dict[str, Any] | None = None,
    debug: bool = False,
    entrypoint: tuple[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Run a pipeline by name.

    Args:
        pipeline_name: Name of the pipeline to run.
        stack: Stack name, URI, or ``None`` for default.
        env: Environment name from ``flowyml.yaml``.
        dry_run: If ``True``, validate without executing.
        context_params: Context parameters to override.
        debug: Enable debug mode.
        entrypoint: Previously resolved module and pipeline, if provided.
        **kwargs: Additional arguments passed to ``pipeline.run``.

    Returns:
        Dictionary with run results.
    """
    from flowyml.core.entrypoint import run_pipeline_entrypoint
    from flowyml_light._entrypoint import load_reference

    options = {
        **kwargs,
        "stack": stack,
        "env": env,
        "dry_run": dry_run,
        "debug": debug,
        "context": {**(kwargs.get("context") or {}), **(context_params or {})},
    }
    reference = nullcontext(entrypoint) if entrypoint is not None else load_reference(pipeline_name, preview=dry_run)
    with reference as (source, exported):
        result = run_pipeline_entrypoint(exported, source, options, dry_run=dry_run)

    return {
        "run_id": result.run_id,
        "status": result.state,
        "remote_job_id": result.remote_job_id,
        "run_file_id": getattr(result, "run_file_id", None),
        "error": next((step.error for step in result.step_results.values() if step.error), None),
        "duration": getattr(result, "duration_seconds", None),
        "outputs": getattr(result, "outputs", None),
    }


def execute_sdk_command(args, source, job, inputs):
    """Bridge the common console to SDK validation, submission and live monitoring."""
    import json

    import click

    from flowyml.cli.main import execute_run_command
    from flowyml.core.entrypoint import run_pipeline_entrypoint

    try:
        if args.command == "inspect":
            result = run_pipeline_entrypoint(job, source, {}, dry_run=True)
            print(json.dumps(result.plan, indent=2, default=str))
        else:
            if args.tui or args.cache_dir is not None or args.no_cache:
                raise click.UsageError(
                    "--tui, --cache-dir and --no-cache apply to a local artifact job",
                )
            options = {"inputs": inputs} if inputs is not None else {}
            execute_run_command(
                args.pipeline,
                args.stack,
                args.env,
                args.dry_run,
                args.context,
                args.debug,
                args.retry,
                args.follow,
                args.timeout,
                entrypoint=(source, job),
                **options,
            )
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except click.Abort:
        return 1
    return 0
