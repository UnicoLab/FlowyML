"""Step Runner — Remote container entrypoint for executing specific steps.

This module enables per-step-group execution in remote containers (Vertex AI,
Kubernetes, etc.). The orchestrator submits a container that invokes this runner
with environment variables specifying which steps to execute.

How it works (ZenML-parity pattern):
    1. Local orchestrator analyzes DAG → splits into execution groups
    2. Builds & pushes Docker image with the full project
    3. For each group, submits a container with:
       - FLOWYML_PIPELINE_MODULE  = "payment_twin.pipelines.master_pipeline:build_master_pipeline"
       - FLOWYML_STEP_NAMES       = "data_generate,data_validate_config,..."
       - FLOWYML_RUN_ID           = "abc123"
       - FLOWYML_EXECUTION_GROUP  = "data_group"
    4. This StepRunner reads those env vars, reconstructs the pipeline,
       and runs ONLY the specified steps

Artifact passing between groups:
    - Step outputs are serialized to GCS (or local disk for development)
    - Step inputs are loaded from the artifact store on demand
    - This allows each group to run in a separate container
"""

from __future__ import annotations

import importlib
import inspect
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("flowyml.step_runner")


class StepRunner:
    """Executes specific pipeline steps inside a remote container.

    This is the core entrypoint for per-group remote execution. It:
    1. Discovers the pipeline via a module path
    2. Filters to only the requested steps
    3. Loads inputs from artifact store (GCS for cross-group dependencies)
    4. Runs the steps in topological order
    5. Serializes outputs to artifact store for downstream groups

    Attributes:
        pipeline_module: Dotted module path to the pipeline builder function
        step_names: List of step names to execute
        run_id: Unique run identifier for artifact namespacing
        group_name: Execution group name (for logging)
    """

    def __init__(
        self,
        pipeline_module: str,
        step_names: list[str],
        run_id: str,
        group_name: str = "",
        artifact_dir: str | None = None,
        staging_bucket: str | None = None,
        input_dirs: tuple[str, ...] = (),
    ):
        self.pipeline_module = pipeline_module
        self.step_names = step_names
        self.run_id = run_id
        self.input_dirs = input_dirs
        self.group_name = group_name
        self.artifact_dir = artifact_dir or os.environ.get(
            "FLOWYML_ARTIFACT_DIR",
            "/tmp/flowyml_artifacts",  # noqa: S108
        )
        self.staging_bucket = staging_bucket or os.environ.get(
            "FLOWYML_STAGING_BUCKET",
            "",
        )

    @classmethod
    def from_env(cls) -> StepRunner:
        """Create a StepRunner from environment variables.

        Expected env vars:
            FLOWYML_PIPELINE_MODULE: module:function (e.g., "my.mod:build_pipe")
            FLOWYML_STEP_NAMES: Comma-separated step names
            FLOWYML_RUN_ID: Run identifier
            FLOWYML_EXECUTION_GROUP: Group name (optional)
            FLOWYML_ARTIFACT_DIR: Local artifact directory (optional)
            FLOWYML_STAGING_BUCKET: GCS staging bucket for cross-group artifacts
        """
        module = os.environ.get("FLOWYML_PIPELINE_MODULE", "")
        step_names_str = os.environ.get("FLOWYML_STEP_NAMES", "")
        run_id = os.environ.get("FLOWYML_RUN_ID", "")
        group_name = os.environ.get("FLOWYML_EXECUTION_GROUP", "")
        artifact_dir = os.environ.get("FLOWYML_ARTIFACT_DIR")
        staging_bucket = os.environ.get("FLOWYML_STAGING_BUCKET", "")

        if not module:
            raise ValueError("FLOWYML_PIPELINE_MODULE environment variable is required")
        if not step_names_str:
            raise ValueError("FLOWYML_STEP_NAMES environment variable is required")
        if not run_id:
            raise ValueError("FLOWYML_RUN_ID environment variable is required")

        step_names = [s.strip() for s in step_names_str.split(",") if s.strip()]

        return cls(
            pipeline_module=module,
            step_names=step_names,
            run_id=run_id,
            group_name=group_name,
            artifact_dir=artifact_dir,
            staging_bucket=staging_bucket,
        )

    def _create_artifact_store(self) -> Any:
        """Create the appropriate artifact store (GCS or local)."""
        from flowyml.core.artifact_store import create_artifact_store

        return create_artifact_store(
            run_id=self.run_id,
            staging_bucket=self.staging_bucket if self.staging_bucket else None,
            local_dir=self.artifact_dir,
        )

    def discover_pipeline(self) -> Any:
        """Import and build the pipeline from the module path.

        Supports two formats:
            - "module.path:function_name"  → calls function()
            - "module.path:PipelineClass"  → instantiates class

        Returns:
            Built Pipeline object
        """
        module_path, _, attr_name = self.pipeline_module.partition(":")
        mod = importlib.import_module(module_path)
        if not attr_name:
            attr_name = "create_pipeline" if hasattr(mod, "create_pipeline") else "pipeline"
        logger.info("Importing pipeline from %s:%s", module_path, attr_name)
        builder = getattr(mod, attr_name)

        # Call if it's a function (builder pattern)
        if callable(builder):
            pipeline = builder()
        else:
            pipeline = builder

        # Build the DAG if not already built
        if hasattr(pipeline, "_built") and not pipeline._built:
            pipeline.build()

        logger.info(
            "Pipeline '%s' discovered: %d total steps",
            pipeline.name,
            len(pipeline.steps),
        )
        return pipeline

    def run(self) -> dict[str, Any]:
        """Execute the requested steps and return their outputs.

        Returns:
            Dictionary of {step_name: result} for all executed steps
        """
        start = time.time()
        group_label = f"[{self.group_name}] " if self.group_name else ""

        logger.info(
            "%s🚀 StepRunner starting | run_id=%s | steps=%s",
            group_label,
            self.run_id,
            self.step_names,
        )

        # 1. Create artifact store
        store = self._create_artifact_store()
        store_type = "GCS" if self.staging_bucket else "local"
        logger.info("  Artifact store: %s", store_type)

        # 2. Discover pipeline
        pipeline = self.discover_pipeline()
        if os.environ.get("FLOWYML_CONTEXT"):
            pipeline.context.update(json.loads(os.environ["FLOWYML_CONTEXT"]))
        from flowyml.core.artifact_store import LocalArtifactStore

        input_stores = [LocalArtifactStore(path, self.run_id, read_only=True) for path in self.input_dirs]
        azure_worker = os.environ.get("FLOWYML_PLATFORM") == "azure_ml"
        if azure_worker:
            for path in self.input_dirs:
                context_root = Path(path) / "flowyml-context"
                if (context_root / self.run_id / "artifacts" / "parameters.meta.json").is_file():
                    params = LocalArtifactStore(context_root, self.run_id, read_only=True).load("parameters")
                    pipeline.context.update(params)
            if os.environ.get("FLOWYML_WORKER_MODE") == "pipeline":
                return self._run_runtime_graph(pipeline, store, input_stores)

        # 3. Filter to requested steps
        step_map = {s.name: s for s in pipeline.steps}
        names = list(step_map) if self.step_names == ["*"] else self.step_names
        missing = [name for name in names if name not in step_map]
        if missing:
            raise ValueError(f"Unknown steps {missing} in pipeline {pipeline.name}. Available steps: {list(step_map)}")
        requested_steps = [step_map[name] for name in names]

        if not requested_steps:
            raise ValueError(
                f"No valid steps found. Requested: {self.step_names}, Available: {list(step_map.keys())}",
            )

        # 4. Get topological order within our subset
        ordered_steps = self._topological_sort(requested_steps, pipeline)

        logger.info(
            "%s📋 Execution plan: %s",
            group_label,
            [s.name for s in ordered_steps],
        )

        # 5. Execute steps sequentially
        results: dict[str, Any] = {}
        artifacts: dict[str, Any] = {}  # In-memory artifact cache

        outcomes = {}
        for i, step in enumerate(ordered_steps, start=1):
            step_start = time.monotonic()
            record = {"status": "running", "outputs": [], "duration": 0.0, "error": None}
            outcomes[step.name] = record
            logger.info("%s⏳ %s running... (%d/%d)", group_label, step.name, i, len(ordered_steps))
            try:
                kwargs = self._step_inputs(step, pipeline.context, artifacts, store, input_stores)
                if azure_worker and step.retry:
                    from flowyml.core.executor import LocalExecutor

                    attempt = LocalExecutor().execute_step(step, kwargs, {})
                    if not attempt.success:
                        raise RuntimeError(attempt.error)
                    result = attempt.output
                else:
                    result = step(**kwargs)
                results[step.name] = result
                outputs = self._outputs(step.name, step.outputs, result, implicit=azure_worker)
                for name, value in outputs.items():
                    store.save(name, value)
                    artifacts[name] = value
                    record["outputs"].append(name)
            except Exception as exc:
                record.update(status="failed", error=str(exc), duration=time.monotonic() - step_start)
                if azure_worker:
                    self._finish_manifest(store, outcomes, names)
                logger.exception("%s❌ %s failed", group_label, step.name)
                raise
            record.update(status="completed", duration=time.monotonic() - step_start)
            logger.info("%s✅ %s (%.2fs)", group_label, step.name, record["duration"])
            if azure_worker:
                store.write_step_results(outcomes, final=i == len(ordered_steps))

        total = time.time() - start
        logger.info(
            "%s🎉 StepRunner complete | %d steps | %.1fs total",
            group_label,
            len(ordered_steps),
            total,
        )

        return results

    @staticmethod
    def _step_inputs(step, context, artifacts, store, input_stores) -> dict:
        kwargs = context.inject_params(step.func)
        parameters = list(inspect.signature(step.func).parameters)
        for index, name in enumerate(step.inputs):
            if name not in artifacts:
                for source in (store, *input_stores):
                    if source.exists(name):
                        artifacts[name] = source.load(name)
                        break
            if name in artifacts:
                param = parameters[index] if name not in parameters and index < len(parameters) else name
                kwargs[param] = artifacts[name]
        for name in parameters:
            if name not in kwargs:
                for source in input_stores:
                    if source.exists(name):
                        kwargs[name] = source.load(name)
                        break
        return kwargs

    @staticmethod
    def _outputs(step_name, names, value, *, implicit) -> dict:
        if not names:
            return {f"{step_name}_output": value} if implicit and value is not None else {}
        if len(names) == 1:
            return {names[0]: value}
        if isinstance(value, (tuple, list)) and len(value) == len(names):
            return dict(zip(names, value, strict=True))
        if isinstance(value, dict) and all(name in value for name in names):
            return {name: value[name] for name in names}
        raise ValueError(f"Step {step_name} must return its declared outputs {names}")

    @staticmethod
    def _finish_manifest(store, outcomes, names) -> None:
        for name in names:
            outcomes.setdefault(name, {"status": "skipped", "duration": 0.0, "error": None, "outputs": []})
        store.write_step_results(outcomes, final=True)

    def _run_runtime_graph(self, pipeline, store, input_stores) -> dict:
        """Run branches and dynamically generated steps together inside the Azure job."""
        from flowyml.core.conditional import If

        inputs = {name: source.load(name) for source in input_stores for name in source.list_artifacts()}
        result = pipeline.run(stack="local", inputs=inputs, run_id=self.run_id, auto_start_ui=False)
        definitions = {step.name: step for step in pipeline.steps}
        for branch in pipeline.control_flows:
            if isinstance(branch, If):
                for candidate in (branch.then_step, branch.else_step):
                    if candidate is not None:
                        name = getattr(candidate, "name", None) or candidate.__name__
                        definitions.setdefault(name, candidate)

        outcomes, results = {}, {}
        for name, step_result in result.step_results.items():
            step = definitions.get(name)
            status = "completed" if step_result.success else "failed"
            if step_result.skipped:
                status = "skipped"
            elif step_result.cached:
                status = "cached"
            record = {
                "status": status,
                "duration": step_result.duration_seconds,
                "error": step_result.error,
                "outputs": [],
            }
            outcomes[name] = record
            if status in {"completed", "cached"}:
                results[name] = step_result.output
                names = getattr(step, "outputs", ()) or getattr(step, "_step_outputs", ())
                try:
                    outputs = self._outputs(name, names, step_result.output, implicit=True)
                    if getattr(step, "_is_dynamic", False) and isinstance(step_result.output, dict):
                        # Dynamic subpipelines can publish assets unknown at submission time.
                        outputs.update(
                            {
                                key: value
                                for key, value in step_result.output.items()
                                if key in result.outputs and key not in outputs
                            },
                        )
                    for key, value in outputs.items():
                        store.save(key, value)
                        record["outputs"].append(key)
                except Exception as exc:
                    record.update(status="failed", error=str(exc))
                    self._finish_manifest(store, outcomes, definitions)
                    raise
            store.write_step_results(outcomes, final=False)
        self._finish_manifest(store, outcomes, definitions)
        errors = [step["error"] or name for name, step in outcomes.items() if step["status"] == "failed"]
        if not result.success or errors:
            raise RuntimeError("\n".join(errors) or f"Pipeline {pipeline.name} failed")
        return results

    def _topological_sort(self, steps: list, pipeline: Any) -> list:
        """Sort steps in topological order based on the pipeline DAG.

        Args:
            steps: Subset of steps to sort
            pipeline: Full pipeline (for DAG reference)

        Returns:
            Steps in execution order
        """
        step_names = {s.name for s in steps}

        # Use the pipeline's DAG to get full topological order
        try:
            all_nodes = pipeline.dag.topological_sort()
            ordered_names = [n.name for n in all_nodes if n.name in step_names]
        except (AttributeError, ValueError):
            # Fallback: use the order from self.step_names
            ordered_names = [n for n in self.step_names if n in step_names]

        step_map = {s.name: s for s in steps}
        return [step_map[name] for name in ordered_names if name in step_map]


def run_steps_from_env() -> dict[str, Any]:
    """Convenience function to run steps from environment variables.

    This is the main entry point for remote containers:
        python -m flowyml.core.step_runner
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )

    runner = StepRunner.from_env()
    return runner.run()


if __name__ == "__main__":
    run_steps_from_env()
