"""The shared FlowyML console and Python module entry point."""

import argparse
import inspect
import json
import sys
from contextlib import ExitStack
from importlib.metadata import PackageNotFoundError, distribution
from importlib.util import find_spec
from pathlib import Path

from . import Pipeline, Step
from ._commands import SDK_COMMANDS
from ._entrypoint import PipelineEntrypointNotFoundError, load_reference

SDK_INSTALL = "python -m pip install flowyml"


def _parser():
    from flowyml import __version__

    parser = argparse.ArgumentParser(
        prog="flowyml",
        description="Inspect and execute FlowyML pipelines.",
        epilog=f"Additional SDK commands include {', '.join(sorted(SDK_COMMANDS))}. Install with {SDK_INSTALL}.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"flowyml, version {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser(
        "inspect",
        help="Show the graph and artifact declarations",
        allow_abbrev=False,
    )
    run = commands.add_parser("run", help="Execute a pipeline", allow_abbrev=False)
    for command in (view, run):
        command.add_argument(
            "pipeline",
            metavar="PIPELINE",
            help="Project name, path/to/job.py[:export], or package.module:export",
        )
    source = run.add_mutually_exclusive_group()
    source.add_argument("--inputs", help="JSON object of pipeline inputs")
    source.add_argument("--inputs-file", type=Path, help="Read pipeline inputs from a JSON file")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the pipeline without executing steps",
    )
    run.add_argument("--tui", action="store_true", help="Show live progress for a local job")
    cache = run.add_mutually_exclusive_group()
    cache.add_argument(
        "--cache-dir",
        type=Path,
        help="Local job cache directory (default: .flowyml-light/cache)",
    )
    cache.add_argument(
        "--no-cache",
        action="store_true",
        help="Run every eligible local step again",
    )
    sdk = run.add_argument_group("SDK execution")
    sdk.add_argument("--stack", help="Stack name or URI")
    sdk.add_argument("--env", help="Named environment from flowyml.yaml")
    run.add_argument("-c", "--context", action="append", default=[], metavar="KEY=VALUE")
    sdk.add_argument("--debug", action="store_true", help="Enable SDK debug mode")
    sdk.add_argument("--retry", type=int, help="Maximum orchestrator attempts")
    sdk.add_argument(
        "-f",
        "--follow",
        action="store_true",
        help="Follow a remote run and sync outputs",
    )
    sdk.add_argument("--timeout", type=int, metavar="SECONDS", help="Polling timeout with --follow")
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else None
    if command not in {"run", "inspect", "--version"}:
        # A Light interpreter launched inside the source checkout can see SDK source files.
        # Only advertise the extended console when its distribution was actually installed.
        try:
            distribution("flowyml")
        except PackageNotFoundError:
            if command in SDK_COMMANDS:
                _parser().error(
                    f"The '{command}' command requires the SDK. Install with {SDK_INSTALL}",
                )
        else:
            from flowyml.cli.main import cli

            return cli.main(args=argv, prog_name="flowyml")
    parser = _parser()
    args = parser.parse_args(argv)
    preview = args.command == "inspect" or args.dry_run
    inputs = None
    with ExitStack() as stack:
        try:
            if args.command == "run":
                if args.timeout is not None and (not args.follow or args.timeout < 1):
                    raise ValueError("--timeout requires --follow and a positive number of seconds")
                raw = args.inputs_file.read_text(encoding="utf-8") if args.inputs_file else args.inputs
                if raw is not None:
                    inputs = json.loads(raw)
                    if not isinstance(inputs, dict):
                        raise ValueError("Pipeline inputs must be a JSON object")
            source, job = stack.enter_context(load_reference(args.pipeline, preview=preview))
            if not hasattr(job, "run") and (inspect.isfunction(job) or inspect.ismethod(job)):
                job = job()
            if isinstance(job, Step):
                raise ValueError("Choose a pipeline or pipeline factory instead of a step")
        except (
            OSError,
            ImportError,
            ValueError,
            TypeError,
            PipelineEntrypointNotFoundError,
        ) as exc:
            parser.error(str(exc))
        if isinstance(job, Pipeline):
            overrides = {}
            if args.command == "run":
                for entry in args.context:
                    key, separator, value = entry.partition("=")
                    if not separator or not key.strip():
                        parser.error("Use --context KEY=VALUE with a nonempty key.")
                    overrides[key] = value
                if args.stack or args.env or args.debug or args.retry is not None or args.follow:
                    parser.error(
                        f"SDK execution options require a tracked pipeline. Install with {SDK_INSTALL} and use Pipeline.from_light(job).",
                    )
                if inputs is not None or not preview:
                    try:
                        inputs = job.input_values(inputs or {})
                    except (ValueError, TypeError) as exc:
                        parser.error(str(exc))
            if preview:
                print(job.describe())
                return 0
            cache_dir = args.cache_dir if args.cache_dir is not None else Path(".flowyml-light/cache")
            result = job.run(inputs, cache_dir=None if args.no_cache else cache_dir, tui=args.tui, context=overrides)
            print(result.summary())
            return 0

        if find_spec("flowyml._sdk") is None or not (callable(getattr(job, "run", None)) or callable(job)):
            parser.error(f"{args.pipeline!r} must export a FlowyML pipeline or a pipeline factory")
        from flowyml.cli.run import execute_sdk_command

        return execute_sdk_command(args, source, job, inputs)
