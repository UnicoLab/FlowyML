"""Orchestrator Module - Manages the execution of pipelines."""

import logging
from typing import Any, TYPE_CHECKING

from flowyml.stacks.components import Orchestrator, ComponentType, ResourceConfig, DockerConfig


# Import lifecycle hooks
from flowyml.core.hooks import get_global_hooks

# Import observability
from flowyml.core.observability import get_metrics_collector

# Import retry policy
from flowyml.core.retry_policy import with_retry

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from flowyml.core.pipeline import Pipeline, PipelineResult
    from flowyml.core.executor import ExecutionResult
    from flowyml.core.step import Step


class LocalOrchestrator(Orchestrator):
    """Orchestrator that runs pipelines locally."""

    def __init__(self, name: str = "local"):
        super().__init__(name)

    @property
    def component_type(self) -> ComponentType:
        return ComponentType.ORCHESTRATOR

    def validate(self) -> bool:
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": "local",
        }

    def get_run_status(self, run_id: str) -> str:
        # Local runs are synchronous, so if we are asking for status, it's likely finished
        # But we don't track status persistence here (MetadataStore does that).
        # We can return "UNKNOWN" or query metadata store if we had access.
        return "COMPLETED"

    @with_retry
    def run_pipeline(
        self,
        pipeline: "Pipeline",
        run_id: str,
        resources: ResourceConfig | None = None,
        docker_config: DockerConfig | None = None,
        inputs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        **kwargs,
    ) -> Any:
        """Run the pipeline locally in the current process."""
        from flowyml.core.executor import local_stop_scope
        from flowyml.core.pipeline import PipelineResult

        result = PipelineResult(run_id, pipeline.name)
        result.attach_configs(resources, docker_config)
        with local_stop_scope(
            pipeline.metadata_store,
            run_id,
            result.start_time.isoformat(),
            files=pipeline._file_record(result),
        ) as request:
            try:
                return self._run_local_pipeline(pipeline, run_id, result, inputs, request)
            except KeyboardInterrupt:
                for name, outcome in request.outcomes.items():
                    if name not in result.step_results:
                        result.add_step_result(outcome)
                        if outcome.success and not outcome.skipped:
                            self._process_step_output(pipeline, outcome, {}, result)
                if result.state not in {"completed", "failed"}:
                    result.finalize(False, stopped=True)
                self._save_unsuccessful(pipeline, result)
                raise

    @staticmethod
    def _save_unsuccessful(pipeline, result) -> "PipelineResult":
        from flowyml.core.executor import ExecutionResult

        if result.state == "stopped":
            for step in pipeline._observable_steps():
                if step.name not in result.step_results:
                    result.add_step_result(ExecutionResult(step.name, success=False, skipped=True))
        pipeline._save_run(result)
        pipeline._save_pipeline_definition()
        return result

    def _run_local_pipeline(self, pipeline, run_id, result, inputs, request):
        from copy import copy
        from flowyml.core.step_grouping import get_execution_units, StepGroup
        from flowyml.core.executor import ExecutionResult, stop_requested
        from flowyml.storage.run_stores import remember_run_store
        from flowyml.storage.sql import RunProjectConflictError
        import inspect

        result.state = "running"

        def save_progress(names=(), *, initial=False):
            if pipeline.metadata_store:
                try:
                    observed = copy(result)
                    observed.step_results = {**result.step_results, **request.outcomes}
                    metadata = pipeline._run_metadata(observed, names)
                    previous = pipeline.metadata_store.load_run(run_id) or {}
                    if initial and previous.get("start_time") != metadata["start_time"]:
                        previous = {}
                    if previous.get("status") == "stopping":
                        metadata["status"] = "stopping"
                    request.save({**previous, **metadata}, initial=initial)
                except RunProjectConflictError:
                    raise
                except Exception as exc:
                    logger.debug("Could not save run progress: %s", exc)

        save_progress(initial=True)
        remember_run_store(pipeline.metadata_store)
        active_step = None

        def mark_running(name):
            nonlocal active_step
            if name != active_step:
                active_step = name
                save_progress([name])

        request.on_step_start = mark_running

        # Run pipeline start hooks
        hooks = get_global_hooks()
        hooks.run_pipeline_start_hooks(pipeline)

        # Record metrics if collector configured
        metrics_collector = get_metrics_collector()
        if metrics_collector:
            metrics_collector.record_pipeline_start(pipeline, run_id)

        # Check executor
        if pipeline.executor is None:
            raise RuntimeError(
                "Pipeline has no executor configured. LocalOrchestrator requires a stack with an executor.",
            )

        step_outputs = dict(inputs or {})

        # Map step names to step objects for easier lookup
        pipeline.steps_dict = {step.name: step for step in pipeline.steps}

        # Get execution units (individual steps or groups)
        execution_units = get_execution_units(pipeline.dag, pipeline.steps)
        # Retain the group executor for unfinished runs of consecutive group members.
        # Restored members must publish their individual outputs before that executor starts.
        from dataclasses import replace
        from itertools import groupby

        completed = getattr(pipeline, "_completed_steps_from_checkpoint", set())
        forced = getattr(pipeline, "_force_steps_from_checkpoint", set())
        ordered_units = []
        for unit in execution_units:
            if not isinstance(unit, StepGroup):
                ordered_units.append(unit)
            elif any(getattr(step, "_is_dynamic", False) for step in unit.steps):
                ordered_units.extend(pipeline.steps_dict[name] for name in unit.execution_order)
            elif not (completed or forced):
                ordered_units.append(unit)
            else:
                for (restored, _), segment in groupby(
                    unit.execution_order,
                    key=lambda n: (n in completed, n in forced),
                ):
                    names = list(segment)
                    steps = [pipeline.steps_dict[name] for name in names]
                    if restored:
                        ordered_units.extend(steps)
                    else:
                        ordered_units.append(replace(unit, steps=steps, execution_order=names))

        # Execute steps/groups in order
        for unit in ordered_units:
            if result.state != "running":
                return self._save_unsuccessful(pipeline, result)
            if stop_requested():
                result.finalize(False, stopped=True)
                return self._save_unsuccessful(pipeline, result)
            mark_running(unit.execution_order[0] if isinstance(unit, StepGroup) else unit.name)
            # Check if unit is a group or individual step
            if isinstance(unit, StepGroup):
                # Execute entire group
                # Show group execution start
                if hasattr(pipeline, "_display") and pipeline._display:
                    for step in unit.steps:
                        pipeline._display.update_step_status(step_name=step.name, status="running")

                # Pass pipeline context so each step can get its own injected params
                group_results = pipeline.executor.execute_step_group(
                    step_group=unit,
                    inputs=step_outputs,
                    context=pipeline.context,  # Pass full context object
                    cache_store=None if forced.intersection(unit.execution_order) else pipeline.cache_store,
                    artifact_store=pipeline.stack.artifact_store if pipeline.stack else None,
                    run_id=run_id,
                    project_name=getattr(pipeline, "project_name", None) or pipeline.name,
                )

                # Process each step result
                for step_result in group_results:
                    # Fire step end hooks for grouped steps (fix: previously only ungrouped steps got hooks)
                    step_obj = pipeline.steps_dict.get(step_result.step_name)
                    if step_obj:
                        hooks.run_step_end_hooks(step_obj, step_result)

                    # Update display
                    if hasattr(pipeline, "_display") and pipeline._display:
                        pipeline._display.update_step_status(
                            step_name=step_result.step_name,
                            status=step_result.status,
                            duration=step_result.duration_seconds,
                            cached=step_result.cached,
                            error=step_result.error,
                        )

                    result.add_step_result(step_result)

                    # Handle failure
                    if result.state == "running" and (
                        step_result.stopped or (not step_result.success and not step_result.skipped)
                    ):
                        result.finalize(False, stopped=step_result.stopped)

                    self._record_step_output(pipeline, step_result, step_outputs, result, step_obj)

                    # Check for control flows that need to be evaluated after this step
                    if result.state == "running":
                        self._evaluate_control_flows(pipeline, step_result, step_outputs, result, run_id)
                if result.state != "running":
                    return self._save_unsuccessful(pipeline, result)

            else:
                # Execute single ungrouped step
                step = unit

                if self._restore_step(pipeline, step, step_outputs, result):
                    self._evaluate_control_flows(pipeline, result.step_results[step.name], step_outputs, result, run_id)
                    if result.state != "running":
                        return self._save_unsuccessful(pipeline, result)
                    continue

                # Prepare step inputs
                step_inputs = {}

                if getattr(step, "_is_dynamic", False):
                    step = self._dynamic_execution_step(step, step_outputs, result)

                # Get function signature to map inputs to parameters
                sig = inspect.signature(step.func)
                params = list(sig.parameters.values())

                # Filter out self/cls
                params = [p for p in params if p.name not in ("self", "cls")]

                # Track which parameters have been assigned
                assigned_params = set()

                if step.inputs:
                    for i, input_name in enumerate(step.inputs):
                        if input_name not in step_outputs:
                            continue

                        val = step_outputs[input_name]

                        # Check if input name matches a parameter
                        param_match = next((p for p in params if p.name == input_name), None)

                        if param_match:
                            step_inputs[param_match.name] = val
                            assigned_params.add(param_match.name)
                        elif i < len(params):
                            # Positional fallback
                            target_param = params[i]
                            if target_param.name not in assigned_params:
                                step_inputs[target_param.name] = val
                                assigned_params.add(target_param.name)

                # Auto-map parameters from available outputs
                for param in params:
                    if param.name in step_outputs and param.name not in step_inputs:
                        step_inputs[param.name] = step_outputs[param.name]
                        assigned_params.add(param.name)

                # Validate context parameters
                exclude_params = list(step.inputs) + list(step_inputs.keys())
                missing_params = pipeline.context.validate_for_step(
                    step.func,
                    exclude=exclude_params,
                )
                if missing_params:
                    error_msg = f"Missing required parameters: {missing_params}"
                    step_result = ExecutionResult(
                        step_name=step.name,
                        success=False,
                        error=error_msg,
                    )
                    result.add_step_result(step_result)
                    result.finalize(success=False)
                    pipeline._save_run(result)
                    pipeline._save_pipeline_definition()
                    return result

                # Get all context parameters for this step (to allow conditions to access any of them)
                context_params = step.context_arguments(pipeline.context, include_all=True)

                # Update display - step starting
                if hasattr(pipeline, "_display") and pipeline._display:
                    pipeline._display.update_step_status(step_name=step.name, status="running")

                # Run step start hooks
                hooks.run_step_start_hooks(step, step_inputs)

                # Execute step
                step_result = pipeline.executor.execute_step(
                    step,
                    step_inputs,
                    context_params,
                    None if step.name in forced else pipeline.cache_store,
                    artifact_store=pipeline.stack.artifact_store if pipeline.stack else None,
                    run_id=run_id,
                    project_name=getattr(pipeline, "project_name", None) or pipeline.name,
                    all_outputs=step_outputs,
                )

                # Run step end hooks
                hooks.run_step_end_hooks(step, step_result)

                # Update display - step completed
                if hasattr(pipeline, "_display") and pipeline._display:
                    pipeline._display.update_step_status(
                        step_name=step.name,
                        status=step_result.status,
                        duration=step_result.duration_seconds,
                        cached=step_result.cached,
                        error=step_result.error,
                    )

                result.add_step_result(step_result)

                # Handle failure
                if not step_result.success:
                    result.finalize(False, stopped=step_result.stopped)
                    return self._save_unsuccessful(pipeline, result)

                self._record_step_output(pipeline, step_result, step_outputs, result, step)

                # Check for control flows that need to be evaluated after this step
                self._evaluate_control_flows(pipeline, step_result, step_outputs, result, run_id)
                if result.state != "running":
                    return self._save_unsuccessful(pipeline, result)

        # Success! Finalize and return
        if result.state != "running":
            return self._save_unsuccessful(pipeline, result)
        result.finalize(success=True)

        # Save final checkpoint if checkpointing is enabled
        checkpoint = getattr(pipeline, "_checkpoint", None)
        if checkpoint and result.success:
            try:
                checkpoint.save_step_state(
                    "pipeline_complete",
                    result.outputs,
                    metadata={
                        "duration": result.duration_seconds,
                        "success": True,
                    },
                )
            except Exception as e:
                import warnings

                warnings.warn(f"Failed to save final checkpoint: {e}", stacklevel=2)

        # Run pipeline end hooks
        hooks.run_pipeline_end_hooks(pipeline, result)

        # Record metrics
        if metrics_collector:
            metrics_collector.record_pipeline_end(pipeline, result)

        pipeline._save_run(result)
        pipeline._save_pipeline_definition()
        return result

    @staticmethod
    def _dynamic_execution_step(step, step_outputs, result) -> "Step":
        from copy import copy
        from functools import wraps

        # Use the builder's signature for the ordinary input/context binder, and
        # execute through the same retry, condition and logging path as other steps.
        executable = copy(getattr(step, "step", step))

        @wraps(step._dynamic_func)
        def expand(*args, **kwargs):
            workflow = step.func(*args, **kwargs)
            if not workflow.expanded:
                return workflow.results
            child = workflow.results
            if not child.success:
                if child.state == "stopped":
                    from flowyml.core.executor import StopExecution

                    raise StopExecution
                error = next((s.error for s in child.step_results.values() if s.error), None)
                raise RuntimeError(error or f"Dynamic pipeline {child.pipeline_name} failed")
            step_outputs.update(child.outputs)
            result.outputs.update(child.outputs)
            return child.outputs

        executable.func = expand
        executable.cache = False
        return executable

    def _evaluate_control_flows(
        self,
        pipeline: "Pipeline",
        step_result: "ExecutionResult",
        step_outputs: dict[str, Any],
        result: "PipelineResult",
        run_id: str,
    ) -> None:
        """Evaluate control flows after a step completes.

        Args:
            pipeline: Pipeline instance
            step_result: Result of the step that just completed
            step_outputs: Current step outputs dictionary
            result: Pipeline result object
            run_id: Run identifier
        """
        from flowyml.core.conditional import If
        from flowyml.core.executor import StopExecution

        # Create a context object for condition evaluation
        class ExecutionContext:
            """Context object for conditional evaluation.

            Provides access to step outputs via ctx.steps['step_name'].outputs['output_name']
            and context parameters via ctx.params
            """

            def __init__(self, result: "PipelineResult", pipeline: "Pipeline"):
                self.result = result
                self.pipeline = pipeline
                self._steps_cache = None

            @property
            def params(self):
                """Get pipeline context parameters as a dictionary."""
                if self.pipeline.context:
                    return self.pipeline.context._params
                return {}

            @property
            def steps(self):
                """Lazy-load steps dictionary with outputs."""
                if self._steps_cache is None:
                    self._steps_cache = {}
                    # Build steps dictionary with outputs
                    for step_name, step_res in self.result.step_results.items():
                        if step_res.success and step_res.output is not None:
                            step_def = next(
                                (s for s in self.pipeline.steps if s.name == step_name),
                                None,
                            )
                            if step_def:
                                # Create step outputs dictionary
                                step_outputs = {}
                                if len(step_def.outputs) == 1:
                                    step_outputs[step_def.outputs[0]] = step_res.output
                                elif isinstance(step_res.output, dict):
                                    step_outputs = step_res.output
                                elif step_def.outputs:
                                    # Try to map tuple/list outputs
                                    if isinstance(step_res.output, (list, tuple)) and len(
                                        step_res.output,
                                    ) == len(
                                        step_def.outputs,
                                    ):
                                        for out_name, val in zip(
                                            step_def.outputs,
                                            step_res.output,
                                            strict=False,
                                        ):
                                            step_outputs[out_name] = val
                                    else:
                                        step_outputs[step_def.outputs[0]] = step_res.output

                                # Create step object with outputs attribute that supports Asset objects
                                class StepContext:
                                    def __init__(self, outputs):
                                        # Wrap outputs to support Asset object access
                                        self._raw_outputs = outputs
                                        self.outputs = self._wrap_outputs(outputs)

                                    def _wrap_outputs(self, outputs):
                                        """Wrap outputs to support Asset object property access."""
                                        wrapped = {}
                                        for key, value in outputs.items():
                                            wrapped[key] = self._wrap_asset(value)
                                        return wrapped

                                    def _wrap_asset(self, value):
                                        """Wrap Asset objects to expose their properties."""
                                        # Check if it's an Asset object
                                        from flowyml.assets.base import Asset
                                        from flowyml.assets.metrics import Metrics
                                        from flowyml.assets.featureset import FeatureSet

                                        if isinstance(value, Asset):
                                            # Create a wrapper that exposes Asset properties
                                            class AssetWrapper:
                                                def __init__(self, asset):
                                                    self._asset = asset
                                                    # Expose the asset itself
                                                    self._self = asset

                                                def __getattr__(self, name):  # noqa: B023
                                                    # Handle special cases FIRST before generic hasattr check
                                                    # This is important because Asset has a 'metadata' attribute
                                                    # that is an AssetMetadata dataclass, not a dict

                                                    # Expose metadata as a merged dict of properties + tags
                                                    # This MUST come before hasattr check because Asset.metadata
                                                    # is an AssetMetadata dataclass, not a dict
                                                    if name == "metadata":  # noqa: B023
                                                        # Create a dict that merges properties and tags
                                                        # Tags take precedence if there's a conflict
                                                        metadata_dict = (
                                                            dict(self._asset.properties)
                                                            if self._asset.properties
                                                            else {}
                                                        )
                                                        if self._asset.tags:
                                                            metadata_dict.update(self._asset.tags)
                                                        return metadata_dict

                                                    # For Metrics, map .metrics to .data or .get_all_metrics()
                                                    if isinstance(self._asset, Metrics):
                                                        if name == "metrics":  # noqa: B023
                                                            return (
                                                                self._asset.get_all_metrics() or self._asset.data or {}  # noqa: B023
                                                            )

                                                    # Now try to get from asset (handles all Asset properties)
                                                    try:
                                                        if hasattr(self._asset, name):  # noqa: B023
                                                            attr = getattr(
                                                                self._asset,
                                                                name,
                                                            )  # noqa: B023
                                                            # If it's a property/method, return it
                                                            # If it's callable but we want the value, call it
                                                            if callable(attr) and not isinstance(
                                                                attr,
                                                                type,
                                                            ):
                                                                # It's a method, not a property - return as-is
                                                                return attr
                                                            return attr
                                                    except Exception as e:
                                                        # If accessing the attribute fails, log and continue to fallback logic
                                                        # This can happen if a property raises an exception
                                                        import warnings

                                                        warnings.warn(
                                                            f"Failed to access attribute '{name}' on {type(self._asset).__name__}: {e}",  # noqa: B023
                                                            stacklevel=3,
                                                        )
                                                        pass

                                                    # Fallback: expose common properties/tags/data
                                                    if name == "data":  # noqa: B023
                                                        return self._asset.data

                                                    if name == "properties":  # noqa: B023
                                                        return self._asset.properties

                                                    if name == "tags":  # noqa: B023
                                                        return self._asset.tags

                                                    raise AttributeError(  # noqa: B023
                                                        f"'{type(self).__name__}' object has no attribute '{name}'",  # noqa: B023
                                                    )

                                                def __getitem__(self, key):
                                                    """Allow dict-like access for Metrics.data and Asset.data."""
                                                    # For Metrics, access via get_all_metrics()
                                                    if isinstance(self._asset, Metrics):
                                                        metrics = (
                                                            self._asset.get_all_metrics() or self._asset.data or {}
                                                        )
                                                        if isinstance(metrics, dict):
                                                            return metrics[key]  # noqa: B023

                                                    # For all Assets, allow dict access to .data if it's a dict
                                                    if isinstance(self._asset.data, dict):
                                                        return self._asset.data[key]

                                                    # For FeatureSet, allow access to statistics
                                                    if isinstance(self._asset, FeatureSet):
                                                        if key in self._asset.statistics:
                                                            return self._asset.statistics[key]

                                                    raise KeyError(
                                                        f"'{key}' not found in {type(self._asset).__name__}",
                                                    )

                                                def __contains__(self, key):
                                                    """Support 'in' operator."""
                                                    # For Metrics, check in metrics dict
                                                    if isinstance(self._asset, Metrics):
                                                        metrics = (
                                                            self._asset.get_all_metrics() or self._asset.data or {}
                                                        )
                                                        if isinstance(metrics, dict):
                                                            return key in metrics

                                                    # For all Assets, check in .data if it's a dict
                                                    if isinstance(self._asset.data, dict):
                                                        return key in self._asset.data

                                                    # For FeatureSet, check in statistics
                                                    if isinstance(self._asset, FeatureSet):
                                                        return key in self._asset.statistics

                                                    return False

                                                def __repr__(self):
                                                    return f"<AssetWrapper({type(self._asset).__name__})>"

                                            return AssetWrapper(value)
                                        # For dict values, return as-is but allow attribute access
                                        elif isinstance(value, dict):

                                            class DictWrapper(dict):
                                                """Dict wrapper that allows attribute access."""

                                                def __getattr__(self, name):  # noqa: B023
                                                    if name in self:  # noqa: B023
                                                        return self[name]  # noqa: B023
                                                    raise AttributeError(  # noqa: B023
                                                        f"'{type(self).__name__}' object has no attribute '{name}'",  # noqa: B023
                                                    )

                                            return DictWrapper(value)
                                        # For other types, return as-is
                                        return value

                                self._steps_cache[step_name] = StepContext(step_outputs)
                return self._steps_cache

        context = ExecutionContext(result, pipeline)

        # Evaluate each control flow
        for control_flow in pipeline.control_flows:
            if result.state != "running":
                return
            if isinstance(control_flow, If):
                try:
                    selected_step = control_flow.evaluate(context)
                except StopExecution:
                    result.finalize(False, stopped=True)
                    return
                except Exception:
                    # Condition evaluation failed (e.g., referenced step not yet executed).
                    # SKIP this control flow — do NOT fall back to else_step.
                    # The control flow will be re-evaluated after the next step completes.
                    continue

                # Execute selected_step if it exists (could be then_step, else_step, or None)
                if selected_step:
                    from flowyml.core.step import Step

                    # Check if selected_step is already a Step object or a function
                    if isinstance(selected_step, Step):
                        # Already a Step object (e.g., from @step decorator), use it directly
                        step_obj = selected_step
                    else:
                        # It's a function, try to find existing Step in pipeline.steps
                        # or check if any step has this function
                        step_obj = next(
                            (s for s in pipeline.steps if s.func == selected_step),
                            None,
                        )

                        # If step not found in pipeline.steps, it's a conditional step - create Step object on the fly
                        if step_obj is None:
                            # Get function name safely
                            func_name = getattr(selected_step, "__name__", "conditional_step")
                            # Create a Step object for the conditional step function
                            step_obj = Step(
                                func=selected_step,
                                name=func_name,
                                inputs=[],  # Conditional steps may not have explicit inputs
                                outputs=[],  # Conditional steps may not have explicit outputs
                            )

                    if step_obj.name not in result.step_results:
                        from flowyml.core.executor import stop_requested

                        if stop_requested():
                            result.finalize(False, stopped=True)
                            return
                        # Execute the selected step
                        # The check above prevents re-execution of the same step
                        # If step has inputs defined, copy them to the step object for proper input mapping
                        if hasattr(selected_step, "_step_inputs") and selected_step._step_inputs:
                            step_obj.inputs = selected_step._step_inputs
                        elif hasattr(selected_step, "inputs"):
                            step_obj.inputs = selected_step.inputs or []

                        self._execute_conditional_step(
                            pipeline,
                            step_obj,
                            step_outputs,
                            result,
                            run_id,
                        )
                        # Note: Control flows will be re-evaluated after conditional step completes

    def _execute_conditional_step(
        self,
        pipeline: "Pipeline",
        step: "Step",
        step_outputs: dict[str, Any],
        result: "PipelineResult",
        run_id: str,
    ) -> None:
        """Execute a step that was selected by conditional logic.

        Args:
            pipeline: Pipeline instance
            step: Step to execute
            step_outputs: Current step outputs
            result: Pipeline result object
            run_id: Run identifier
        """
        if self._restore_step(pipeline, step, step_outputs, result):
            self._evaluate_control_flows(pipeline, result.step_results[step.name], step_outputs, result, run_id)
            return

        # Prepare step inputs (similar to regular step execution)
        import inspect

        step_inputs = {}
        sig = inspect.signature(step.func)
        params = [p for p in sig.parameters.values() if p.name not in ("self", "cls")]
        assigned_params = set()

        # First, try to map from declared inputs (like "model/trained" -> function param)
        if step.inputs:
            for i, input_name in enumerate(step.inputs):
                if input_name not in step_outputs:
                    continue
                val = step_outputs[input_name]
                # Try to match input name directly to a parameter
                param_match = next((p for p in params if p.name == input_name), None)
                if param_match:
                    step_inputs[param_match.name] = val
                    assigned_params.add(param_match.name)
                elif i < len(params):
                    # Positional fallback - use parameter at same position
                    target_param = params[i]
                    if target_param.name not in assigned_params:
                        step_inputs[target_param.name] = val
                        assigned_params.add(target_param.name)

        # Then, try direct parameter name matching from step_outputs
        for param in params:
            if param.name not in assigned_params and param.name in step_outputs:
                step_inputs[param.name] = step_outputs[param.name]
                assigned_params.add(param.name)

        # Get context parameters
        context_params = step.context_arguments(pipeline.context)

        # Update display
        if hasattr(pipeline, "_display") and pipeline._display:
            pipeline._display.update_step_status(step_name=step.name, status="running")

        # Execute step
        step_result = pipeline.executor.execute_step(
            step,
            step_inputs,
            context_params,
            None if step.name in getattr(pipeline, "_force_steps_from_checkpoint", set()) else pipeline.cache_store,
            artifact_store=pipeline.stack.artifact_store if pipeline.stack else None,
            run_id=run_id,
            project_name=getattr(pipeline, "project_name", None) or pipeline.name,
        )

        # Update display
        if hasattr(pipeline, "_display") and pipeline._display:
            pipeline._display.update_step_status(
                step_name=step.name,
                status=step_result.status,
                duration=step_result.duration_seconds,
                cached=step_result.cached,
                error=step_result.error,
            )

        result.add_step_result(step_result)

        # Handle failure
        if not step_result.success:
            result.finalize(False, stopped=step_result.stopped)
            return

        self._record_step_output(pipeline, step_result, step_outputs, result, step)

        # Check for control flows that need to be evaluated after conditional step
        self._evaluate_control_flows(pipeline, step_result, step_outputs, result, run_id)

    def _restore_step(self, pipeline, step, step_outputs, result):
        from flowyml.core.executor import ExecutionResult

        completed = getattr(pipeline, "_completed_steps_from_checkpoint", set())
        if step.name not in completed:
            return False
        checkpoint = pipeline._checkpoint
        try:
            output, metadata = checkpoint.read_step(step.name)
            if metadata.get("result_format") != 2 and isinstance(output, dict):
                # Older orchestrators saved every asset accumulated so far. Reconstruct
                # only this step's declared outputs, excluding inputs and prior steps.
                names = step.outputs or [step.name]
                values = [output[name] for name in names]
                output = values[0] if len(values) == 1 else tuple(values)
        except Exception as exc:
            import warnings

            warnings.warn(f"Could not restore checkpoint for '{step.name}': {exc}. Re-executing.", stacklevel=2)
            state = checkpoint.load()
            previous = state.get("completed_steps", [])
            if step.name not in previous:
                # Another recovery already invalidated this step.
                completed.intersection_update(previous)
                pipeline._force_steps_from_checkpoint.update(state.get("rerun_steps", []))
                pipeline._force_steps_from_checkpoint.add(step.name)
                return False
            index = previous.index(step.name)
            keep = set(previous[:index])
            forced = set(previous[index:]) - {"pipeline_complete"}
            checkpoint.rewind(keep, forced)
            completed.intersection_update(keep)
            pipeline._force_steps_from_checkpoint.update(forced)
            return False

        skipped = metadata.get("skipped", False)
        restored = ExecutionResult(
            step_name=step.name,
            success=True,
            output=output,
            cached=not skipped,
            skipped=skipped,
            duration_seconds=metadata.get("duration", 0),
            artifact_uri=metadata.get("artifact_uri"),
            artifact_uris=metadata.get("artifact_uris") or {},
            retries=metadata.get("retries", 0),
        )
        if restored.artifact_uri and not restored.artifact_uris and len(step.outputs) <= 1:
            name = step.outputs[0] if step.outputs else f"{step.name}_output"
            restored.artifact_uris[name] = restored.artifact_uri
        result.add_step_result(restored)
        if not skipped:
            if getattr(step, "_is_dynamic", False) and isinstance(output, dict):
                step_outputs.update(output)
                result.outputs.update(output)
            self._process_step_output(pipeline, restored, step_outputs, result, step)
        if getattr(pipeline, "_display", None):
            pipeline._display.update_step_status(
                step_name=step.name,
                status="skipped" if skipped else "success",
                cached=not skipped,
            )
        return True

    def _record_step_output(self, pipeline, step_result, step_outputs, result, step):
        if not step_result.success or result.state != "running":
            # A group marks unstarted members as skipped after a failure or stop.
            return
        if not step_result.skipped:
            self._process_step_output(pipeline, step_result, step_outputs, result, step)
        checkpoint = getattr(pipeline, "_checkpoint", None)
        if checkpoint:
            try:
                checkpoint.save_step_state(
                    step_result.step_name,
                    step_result.output,
                    metadata={
                        "result_format": 2,
                        "duration": step_result.duration_seconds,
                        "cached": step_result.cached,
                        "skipped": step_result.skipped,
                        "artifact_uri": step_result.artifact_uri,
                        "artifact_uris": step_result.artifact_uris,
                        "retries": step_result.retries,
                    },
                )
                pipeline._completed_steps_from_checkpoint.add(step_result.step_name)
                pipeline._force_steps_from_checkpoint.discard(step_result.step_name)
            except Exception as exc:
                import warnings

                warnings.warn(f"Failed to save checkpoint for step {step_result.step_name}: {exc}", stacklevel=2)

    def _process_step_output(self, pipeline, step_result, step_outputs, result, step_def=None):
        """Helper to process step outputs and update state."""
        from flowyml.core.step import named_outputs

        step_def = step_def or next((s for s in pipeline.steps if s.name == step_result.step_name), None)
        if not step_def or (step_result.output is None and not step_def.outputs):
            return

        values = named_outputs(step_def.outputs, step_result.output)
        if not step_def.outputs and not isinstance(step_result.output, dict):
            values[step_result.step_name] = step_result.output
        step_outputs.update(values)
        result.outputs.update(values)
