"""Adapt light declarations to the SDK executor's keyword calling convention."""

import inspect
import keyword
from functools import wraps

from flowyml_light._cache import cache_key
from flowyml_light._deadline import deadline

from flowyml.core.step import Step


class LightSDKStep(Step):
    def __init__(self, definition, pipeline_name):
        self.definition = definition
        self.pipeline_name = pipeline_name
        names = list(dict.fromkeys(port.name for port in definition.inputs))
        reserved = set(names)
        bindings = {}
        for index, name in enumerate(names):
            param = name
            if not name.isidentifier() or keyword.iskeyword(name) or name in {"self", "cls"}:
                param = f"_light_input_{index}"
                while param in reserved:
                    param += "_"
            reserved.add(param)
            bindings[param] = name
        self.bindings = bindings

        @wraps(definition.func)
        def invoke(**kwargs):
            values = {name: kwargs[param] for param, name in bindings.items()}
            for port in definition.inputs:
                port.check(values[port.name], f"Step {definition.name!r}")
            args = definition.arguments(values)
            with deadline(definition.timeout, definition.name):
                value = definition.func(*args.args, **args.kwargs)
            definition.output_values(value)
            return value

        invoke.__signature__ = inspect.Signature(
            inspect.Parameter(param, inspect.Parameter.KEYWORD_ONLY, default=None) for param in bindings
        )
        # The light graph validates each declared output, including multi-output functions.
        invoke.__annotations__ = {}

        def should_run(**kwargs):
            if not bindings.keys() <= kwargs.keys():
                return False
            return definition.should_run({name: kwargs[param] for param, name in bindings.items()})

        should_run.__signature__ = invoke.__signature__
        super().__init__(
            invoke,
            name=definition.name,
            inputs=names,
            outputs=[p.name for p in definition.outputs],
            retry=definition.retry,
            cache=definition.cache,
            timeout=definition.timeout,
            condition=should_run,
            resources=definition.resources,
            tags=definition.tags,
            execution_group=definition.execution_group,
        )

    def get_cache_key(self, inputs=None, context_params=None):
        kwargs = {**(inputs or {}), **(context_params or {})}
        values = {port: kwargs[param] for param, port in self.bindings.items()}
        return cache_key(self.pipeline_name, self.definition, values, context_params)
