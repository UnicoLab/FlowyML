"""Adapt light declarations to the SDK executor's keyword calling convention."""

import inspect
import keyword
from functools import wraps

from flowyml_light._cache import cache_key
from flowyml_light._deadline import deadline
from flowyml_light._context import activated, run_context

from flowyml.core.step import Step


class LightSDKStep(Step):
    def __init__(self, definition, pipeline_name, artifact_names):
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
        context_key = "_flowyml_context"
        while (
            context_key in reserved or context_key in definition.signature.parameters or context_key in artifact_names
        ):
            context_key += "_"
        self.context_key = context_key

        @wraps(definition.func)
        def invoke(**kwargs):
            values = {name: kwargs[param] for param, name in bindings.items()}
            for port in definition.inputs:
                port.check(values[port.name], f"Step {definition.name!r}")
            params = kwargs.get(context_key, {})
            with activated(run_context(params)):
                args = definition.arguments(values, params)
                with deadline(definition.timeout, definition.name):
                    value = definition.func(*args.args, **args.kwargs)
                definition.output_values(value)
            return value

        invoke.__signature__ = inspect.Signature(
            inspect.Parameter(param, inspect.Parameter.KEYWORD_ONLY, default=None) for param in (*bindings, context_key)
        )
        # The light graph validates each declared output, including multi-output functions.
        invoke.__annotations__ = {}

        def should_run(**kwargs):
            if not bindings.keys() <= kwargs.keys():
                return False
            params = kwargs.get(context_key, {})
            with activated(run_context(params)):
                return definition.should_run({name: kwargs[param] for param, name in bindings.items()}, params)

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

    def context_arguments(self, context, *, include_all=False):
        return {self.context_key: context.to_dict()}

    def get_cache_key(self, inputs=None, context_params=None):
        kwargs = {**(inputs or {}), **(context_params or {})}
        params = kwargs.get(self.context_key, {})
        values = {port: kwargs[param] for param, port in self.bindings.items()}
        with activated(run_context(params)):
            return cache_key(self.pipeline_name, self.definition, values, params)
