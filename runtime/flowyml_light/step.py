"""Artifact declarations and adapters for ordinary Python functions."""

from __future__ import annotations

from copy import copy
import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import update_wrapper
from typing import Any, ClassVar, Generic, ParamSpec, TypeVar

from ._outputs import named_outputs
from ._planning import planning_active, record_registration

P = ParamSpec("P")
R = TypeVar("R")
Parameter = inspect.Parameter


@dataclass(frozen=True)
class Artifact:
    """A named value passed between Python functions, optionally checked at runtime."""

    name: str
    python_type: type | None = None
    description: str = ""
    encode: Callable[[Any], Any] | None = None
    decode: Callable[[Any], Any] | None = None
    kind: ClassVar[str] = "artifact"

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("An artifact needs a nonempty name")
        if self.python_type is not None and not isinstance(self.python_type, type):
            raise TypeError(f"Artifact {self.name!r} needs a Python class for python_type")
        if (self.encode is None) != (self.decode is None) or (
            self.encode is not None and not (callable(self.encode) and callable(self.decode))
        ):
            raise TypeError(f"Artifact {self.name!r} needs both an encode and a decode function")

    def check(self, value: Any, owner: str) -> None:
        if self.python_type is not None and not isinstance(value, self.python_type):
            raise TypeError(
                f"{owner} expected {self.python_type.__name__} for artifact {self.name!r}, "
                f"received {type(value).__name__}",
            )


class Dataset(Artifact):
    kind = "dataset"


class Metrics(Artifact):
    kind = "metrics"


class Model(Artifact):
    kind = "model"


Port = Artifact | str
Ports = Port | Sequence[Port]
Inputs = Ports | Mapping[str, Port]
Cache = bool | str | Callable
_registry = {}


def artifact(port: Port) -> Artifact:
    return port if isinstance(port, Artifact) else Artifact(port)


def ports(items: Ports) -> tuple[Artifact, ...]:
    if isinstance(items, (str, Artifact)):
        return (artifact(items),)
    if not isinstance(items, Sequence):
        raise TypeError("Expected an artifact name, an Artifact, or an ordered sequence of them")
    return tuple(artifact(item) for item in items)


class Step(Generic[P, R]):
    """A callable Python function with named inputs, outputs, and local execution options."""

    def __init__(
        self,
        func: Callable[P, R],
        *,
        name: str | None = None,
        inputs: Inputs | None = None,
        outputs: Ports | None = None,
        retry: int = 0,
        cache: Cache = False,
        timeout: float | None = None,
        condition: Callable | None = None,
        tags: Mapping[str, str] | None = None,
        resources=None,
        execution_group=None,
    ):
        self.name = name if name is not None else func.__name__
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A step needs a nonempty name")
        if isinstance(retry, bool) or not isinstance(retry, int) or retry < 0:
            raise ValueError(f"Step {self.name!r} needs a nonnegative integer for retry")
        if not isinstance(cache, bool) and cache not in ("code_hash", "input_hash") and not callable(cache):
            raise TypeError(f"Invalid cache strategy for step {self.name!r}")
        if timeout is not None and (
            isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < float("inf")
        ):
            raise ValueError(f"Step {self.name!r} needs a positive timeout in seconds")
        if condition is not None and not callable(condition):
            raise TypeError("condition must be callable")
        if inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func):
            raise TypeError(f"Step {self.name!r} needs a synchronous function")
        self.func = func
        self.retry = retry
        self.cache = cache
        self.timeout = timeout
        self.condition = condition
        self.tags = dict(tags or {})
        self.resources = resources
        self.execution_group = execution_group
        self.outputs = ports(self.name if outputs is None else outputs)
        if len({out.name for out in self.outputs}) != len(self.outputs):
            raise ValueError(f"Step {self.name!r} declares the same output more than once")
        self.signature = inspect.signature(func)
        self._inferred_inputs = inputs is None
        self._bindings, self._varargs = self._bind_inputs(inputs)
        self.inputs = (*self._bindings.values(), *self._varargs)
        # Check the calling convention now, before any upstream function can run.
        try:
            self.arguments(dict.fromkeys(port.name for port in self.inputs), partial=True)
        except TypeError as exc:
            raise TypeError(f"Invalid inputs for step {self.name!r}: {exc}") from exc
        update_wrapper(self, func, updated=())

    def _bind_inputs(self, inputs: Inputs | None):
        params = self.signature.parameters
        regular = {
            name: p for name, p in params.items() if p.kind not in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
        }
        if inputs is None:
            return {name: Artifact(name) for name, p in regular.items() if p.default is Parameter.empty}, ()
        if isinstance(inputs, Mapping):
            return {name: artifact(port) for name, port in inputs.items()}, ()

        declared = ports(inputs)
        matched = {port.name for port in declared if port.name in regular}
        remaining = iter(name for name in regular if name not in matched)
        has_args = any(p.kind == Parameter.VAR_POSITIONAL for p in params.values())
        has_kwargs = any(p.kind == Parameter.VAR_KEYWORD for p in params.values())
        bindings = {}
        varargs = []
        for port in declared:
            name = port.name if port.name in matched else next(remaining, None)
            if name is None and has_args:
                varargs.append(port)
                continue
            if name is None and has_kwargs:
                name = port.name
            if name is None or name in bindings:
                raise ValueError(
                    f"Cannot bind artifact {port.name!r} to step {self.name!r}. Use a parameter-to-artifact mapping.",
                )
            bindings[name] = port
        return bindings, tuple(varargs)

    def for_pipeline(self, context_keys, artifacts):
        """Resolve inferred names against this pipeline without modifying a reusable declaration."""
        if not self._inferred_inputs or not (self._bindings.keys() & (context_keys - artifacts)):
            return self
        bound = copy(self)
        bound._bindings = {k: v for k, v in self._bindings.items() if k in artifacts or k not in context_keys}
        bound.inputs = tuple(bound._bindings.values())
        return bound

    def context_parameters(self, context):
        """Return named parameters this pipeline supplies from configuration."""
        return [
            name
            for name, param in self.signature.parameters.items()
            if name in context
            and name not in self._bindings
            and param.kind not in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
        ]

    def arguments(self, values: Mapping[str, Any], context=None, *, partial=False) -> inspect.BoundArguments:
        kwargs = {name: values[port.name] for name, port in self._bindings.items()}
        if context:
            kwargs.update((name, context[name]) for name in self.context_parameters(context))
        args = []
        for p in self.signature.parameters.values():
            if p.kind == Parameter.POSITIONAL_ONLY or (self._varargs and p.kind == Parameter.POSITIONAL_OR_KEYWORD):
                if p.name in kwargs:
                    args.append(kwargs.pop(p.name))
                elif p.default is not Parameter.empty:
                    args.append(p.default)
                elif not partial:
                    raise TypeError(f"missing required argument {p.name!r}")
                else:
                    # Keep positional indices aligned while validating the decorator's structure.
                    args.append(None)
        args.extend(values[port.name] for port in self._varargs)
        return (self.signature.bind_partial if partial else self.signature.bind)(*args, **kwargs)

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R:
        if planning_active():
            raise ValueError(f"Pipeline validation attempted to execute step {self.name!r}")
        return self.func(*args, **kwargs)

    def output_values(self, value: R) -> dict[str, Any]:
        outputs = named_outputs([port.name for port in self.outputs], value)
        for port in self.outputs:
            if port.name not in outputs:
                raise ValueError(
                    f"Step {self.name!r} did not return declared artifact {port.name!r}",
                )
            port.check(outputs[port.name], f"Step {self.name!r}")
        return outputs

    def should_run(self, values: Mapping[str, Any], context=None) -> bool:
        if self.condition is None:
            return True
        bound = self.arguments(values, context)
        bound.apply_defaults()
        available = {**(context or {}), **{p.name: values[p.name] for p in self.inputs}, **bound.arguments}
        signature = inspect.signature(self.condition)
        params = signature.parameters.values()
        args = []
        for p in params:
            if p.kind == Parameter.POSITIONAL_ONLY:
                if p.name in available:
                    args.append(available[p.name])
                elif p.default is not Parameter.empty:
                    args.append(p.default)
                else:
                    raise TypeError(
                        f"Condition for step {self.name!r} needs undeclared input {p.name!r}",
                    )
        kwargs = {
            p.name: available[p.name]
            for p in params
            if p.name in available and p.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
        }
        if any(p.kind == Parameter.VAR_KEYWORD for p in params):
            kwargs.update({k: v for k, v in available.items() if k not in signature.parameters})
        return bool(self.condition(*args, **kwargs))


def step(
    func=None,
    *,
    name: str | None = None,
    inputs: Inputs | None = None,
    outputs: Ports | None = None,
    retry: int = 0,
    cache: Cache = False,
    timeout: float | None = None,
    condition: Callable | None = None,
    tags: Mapping[str, str] | None = None,
    resources=None,
    execution_group: str | None = None,
    pipeline: str | None = None,
    register: bool | None = None,
):
    """Wrap an existing function or decorate it. Direct calls keep normal Python behavior."""

    def wrap(function):
        metadata = dict(tags or {})
        if pipeline is not None:
            metadata["pipeline"] = pipeline
        item = Step(
            function,
            name=name,
            inputs=inputs,
            outputs=outputs,
            retry=retry,
            cache=cache,
            timeout=timeout,
            condition=condition,
            tags=metadata,
            resources=resources,
            execution_group=execution_group,
        )
        item.discoverable = register is not False
        if register is True or (register is None and pipeline is not None):
            key = metadata.get("pipeline"), item.name
            previous = _registry.get(key)
            if previous is not None and (previous.func.__module__, previous.func.__qualname__) != (
                function.__module__,
                function.__qualname__,
            ):
                raise ValueError(f"Step {item.name!r} is already registered for {key[0]!r}")
            record_registration(_registry, key, item)
            _registry[key] = item
        return item

    return wrap if func is None else wrap(func)


def get_registered_steps(pipeline: str) -> list[Step]:
    return [item for (scope, _), item in _registry.items() if scope in (None, pipeline)]
