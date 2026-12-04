"""In-process pipeline execution with explicit artifact connections."""

from __future__ import annotations

import logging
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _cache
from ._deadline import deadline
from ._planning import planning_active
from .graph import DAG, Node
from .step import Port, Ports, Step, artifact, get_registered_steps, ports

logger = logging.getLogger("flowyml_light")


@dataclass(frozen=True)
class StepResult:
    """Timing and retry information for one completed step."""

    name: str
    status: str
    duration_seconds: float
    retries: int
    detail: str = ""
    outputs: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def cached(self) -> bool:
        return self.status == "cached"


@dataclass
class RunResult:
    """Produced artifacts and step diagnostics from this run."""

    outputs: dict[str, Any]
    step_results: dict[str, StepResult]

    def __getitem__(self, port: Port) -> Any:
        return self.outputs[artifact(port).name]

    def summary(self) -> str:
        lines = []
        for name, result in self.step_results.items():
            lines.append(
                f"{name}: {result.status}, {result.duration_seconds:.3f}s, {result.retries} retries",
            )
        return "\n".join(lines)


class Pipeline:
    """An explicitly declared graph. Construction validates the wiring before execution."""

    def __init__(self, name: str, steps: Sequence[Step], *, inputs: Ports = ()):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A pipeline needs a nonempty name")
        self.name = name
        self.steps = tuple(steps)
        self.inputs = ports(inputs)
        self.dag = DAG()
        producers = {port.name: port for port in self.inputs}
        if len(producers) != len(self.inputs):
            raise ValueError(f"Pipeline {name!r} declares the same input more than once")
        for item in self.steps:
            if not isinstance(item, Step):
                raise TypeError("Wrap each pipeline function with step() or @step")
            if item.name in self.dag.nodes:
                raise ValueError(f"Duplicate step name {item.name!r} in pipeline {name!r}")
            for port in item.outputs:
                if port.name in producers:
                    raise ValueError(
                        f"Artifact {port.name!r} has multiple sources in pipeline {name!r}",
                    )
                producers[port.name] = port
            self.dag.add_node(
                Node(item.name, item, [p.name for p in item.inputs], [p.name for p in item.outputs]),
            )
        self.dag.build_edges()
        errors, _ = self.dag.validate({port.name for port in self.inputs})
        if errors:
            raise ValueError(f"Invalid pipeline {name!r}: " + "\n".join(errors))
        for item in self.steps:
            for port in item.inputs:
                declaration = producers[port.name]
                if "artifact" not in (port.kind, declaration.kind) and port.kind != declaration.kind:
                    raise TypeError(
                        f"Step {item.name!r} expects {port.kind} for {port.name!r}, source declares {declaration.kind}",
                    )
                source = declaration.python_type
                if source and port.python_type and not issubclass(source, port.python_type):
                    raise TypeError(
                        f"Step {item.name!r} expects {port.python_type.__name__} for artifact "
                        f"{port.name!r}, but the source declares {source.__name__}",
                    )
        self._order = tuple(node.step for node in self.dag.topological_sort())

    @classmethod
    def from_steps(cls, *steps: Step, name: str, inputs: Ports = ()) -> Pipeline:
        return cls(name, steps, inputs=inputs)

    @classmethod
    def discover(cls, name: str, *, inputs: Ports = ()) -> Pipeline:
        steps = get_registered_steps(name)
        if not steps:
            raise ValueError(f"No steps registered for pipeline {name!r}")
        return cls(name, steps, inputs=inputs)

    def describe(self) -> str:
        """Return the execution order, dependencies, and named ports without running the job."""
        declarations = {p.name: p for p in self.inputs}
        declarations.update({p.name: p for item in self.steps for p in item.outputs})
        lines = [self.dag.visualize().rstrip(), "", "Artifacts"]
        for port in declarations.values():
            python_type = f" ({port.python_type.__name__})" if port.python_type is not None else ""
            description = f" — {port.description}" if port.description else ""
            lines.append(f"  {port.name} · {port.kind}{python_type}{description}")
        return "\n".join(lines)

    def input_values(self, inputs: Mapping[Port, Any] | None = None) -> dict[str, Any]:
        """Resolve and validate values supplied by the caller."""
        values = {}
        for key, value in (inputs or {}).items():
            name = artifact(key).name
            if name in values:
                raise ValueError(f"Multiple values supplied for input {name!r}")
            values[name] = value
        declared = {port.name for port in self.inputs}
        if missing := declared - values.keys():
            raise ValueError(
                f"Missing inputs for pipeline {self.name!r}: {', '.join(sorted(missing))}",
            )
        if extra := values.keys() - declared:
            raise ValueError(
                f"Unknown inputs for pipeline {self.name!r}: {', '.join(sorted(extra))}",
            )
        for port in self.inputs:
            port.check(values[port.name], f"Pipeline {self.name!r}")
        return values

    def run(
        self,
        inputs: Mapping[Port, Any] | None = None,
        *,
        cache_dir: str | Path | None = Path(".flowyml-light") / "cache",
        tui: bool = False,
        on_event=None,
    ) -> RunResult:
        """Run in the calling thread. Only steps marked cache=True may write cache files."""
        if planning_active():
            raise ValueError(f"Pipeline {self.name!r} started a run during validation")
        values = self.input_values(inputs)
        result = RunResult({}, {})
        if tui:
            from .terminal import run_with_display

            return run_with_display(self, values, cache_dir, on_event)
        for item in self._order:
            outcome, outputs = self._run_step(item, values, cache_dir, on_event)
            values.update(outputs)
            result.outputs.update(outputs)
            result.step_results[item.name] = outcome
        return result

    def _run_step(self, item, values, cache_dir, on_event):
        start = time.perf_counter()
        attempt = 0

        def emit(status, detail="", outputs=None):
            event = StepResult(
                item.name,
                status,
                time.perf_counter() - start,
                attempt,
                detail,
                outputs or {},
            )
            if on_event:
                on_event(event)
            return event

        try:
            missing = [port.name for port in item.inputs if port.name not in values]
            if missing:
                return emit("skipped", "Upstream step skipped " + ", ".join(missing)), {}
            for port in item.inputs:
                port.check(values[port.name], f"Step {item.name!r}")
            if not item.should_run(values):
                return emit("skipped", "Condition evaluated to false"), {}
            arguments = item.arguments(values)
            key = _cache.cache_key(self.name, item, values) if item.cache and cache_dir is not None else None
            outputs = _cache.load(cache_dir, key, item.outputs) if key else None
            if outputs is not None:
                return emit("cached", outputs=outputs), outputs
            for attempt in range(item.retry + 1):
                emit("running")
                try:
                    with deadline(item.timeout, item.name):
                        value = item.func(*arguments.args, **arguments.kwargs)
                    break
                except Exception as exc:
                    if attempt == item.retry:
                        raise
                    emit("retrying", str(exc))
                    logger.warning(
                        "Step %s failed (%s). Retrying %d/%d",
                        item.name,
                        exc,
                        attempt + 1,
                        item.retry,
                    )
                    time.sleep(2 ** min(attempt, 5))
            outputs = item.output_values(value)
            if key:
                _cache.save(cache_dir, key, outputs, item.outputs)
            return emit("completed", outputs=outputs), outputs
        except Exception as exc:
            message = f"Pipeline {self.name!r}, step {item.name!r} failed after {attempt + 1} attempt(s)"
            if hasattr(exc, "add_note"):
                exc.add_note(message)
            else:
                logger.error(message)
            if on_event:
                emit("failed", traceback.format_exc())
            raise
