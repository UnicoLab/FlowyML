"""Load and run pipeline entrypoints for the CLI and execution API."""

from contextlib import nullcontext
from typing import Any

from flowyml.core.pipeline import PipelineResult
from flowyml.core.step import Step, planning_active, planning_only
from flowyml_light._entrypoint import (
    PipelineEntrypointNotFoundError as PipelineEntrypointNotFoundError,
    load_pipeline_entrypoint as load_pipeline_entrypoint,
)


class InvalidPipelineEntrypointError(TypeError):
    """The exported object does not support the requested pipeline operation."""


def run_pipeline_entrypoint(exported, source: str, options: dict[str, Any], *, dry_run: bool = False):
    """Resolve a factory and validate or execute its pipeline under the appropriate scope."""
    with planning_only() if dry_run and not planning_active() else nullcontext():
        if isinstance(exported, Step):
            raise InvalidPipelineEntrypointError(
                "Entrypoint points to a step. Choose a pipeline or a pipeline factory.",
            )
        pipeline = exported() if callable(exported) and not hasattr(exported, "run") else exported
        if not callable(getattr(pipeline, "run", None)):
            raise InvalidPipelineEntrypointError("Entrypoint must provide a FlowyML pipeline")

        if dry_run:
            preview = getattr(pipeline, "dry_run", None)
            if not callable(preview):
                raise InvalidPipelineEntrypointError("Entrypoint does not support dry-run validation")
            options = {k: v for k, v in options.items() if k not in {"dry_run", "auto_start_ui"}}
            result = preview(**options)
            if not isinstance(result, PipelineResult) or result.state != "dry_run" or result.plan is None:
                raise InvalidPipelineEntrypointError("Entrypoint did not produce a validated execution plan")
            return result

        pipeline._source_module = source
        return pipeline.run(**options)
