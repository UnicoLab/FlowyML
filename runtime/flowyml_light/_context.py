"""Context Management - Automatic parameter injection for ML pipelines."""

import inspect
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any


class Context:
    """Pipeline context with automatic parameter injection.

    Example:
        >>> ctx = Context(learning_rate=0.001, epochs=10, batch_size=32, device="cuda")
    """

    def __init__(self, **kwargs):
        self._params = kwargs
        self._parent = None
        self._metadata = {}

    def __getattr__(self, name: str) -> Any:
        """Allow dot notation access to parameters."""
        if name.startswith("_"):
            return super().__getattribute__(name)

        if name in self._params:
            return self._params[name]

        if self._parent is not None:
            return getattr(self._parent, name)

        raise AttributeError(f"Context has no parameter '{name}'")

    def __getitem__(self, key: str) -> Any:
        """Allow dict-style access to parameters."""
        if key in self._params:
            return self._params[key]

        if self._parent is not None:
            return self._parent[key]

        raise KeyError(f"Context has no parameter '{key}'")

    def get(self, key: str, default: Any = None) -> Any:
        """Get parameter with default value."""
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self) -> set[str]:
        """Return all parameter keys."""
        keys = set(self._params.keys())
        if self._parent:
            keys.update(self._parent.keys())
        return keys

    def items(self) -> list[tuple]:
        """Return all parameter items."""
        result = {}
        if self._parent:
            result.update(dict(self._parent.items()))
        result.update(self._params)
        return list(result.items())

    def to_dict(self) -> dict[str, Any]:
        """Convert context to dictionary."""
        result = {}
        if self._parent:
            result.update(self._parent.to_dict())
        result.update(self._params)
        return result

    def update(self, data: dict[str, Any]) -> None:
        """Update context with new data.

        Args:
            data: Dictionary of key-value pairs to add to context
        """
        self._params.update(data)

    def inherit(self, **overrides) -> "Context":
        """Create child context with inheritance."""
        child = Context(**overrides)
        child._parent = self
        return child

    def inject_params(self, func: callable) -> dict[str, Any]:
        """Automatically inject parameters based on function signature.

        Args:
            func: Function to analyze and inject parameters for

        Returns:
            Dictionary of parameters to inject
        """
        sig = inspect.signature(func)
        injected = {}

        for param_name, param in sig.parameters.items():
            # Skip self, cls, args, kwargs
            if param_name in ("self", "cls"):
                continue
            if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue

            # Check if parameter exists in context
            if param_name in self.keys():
                injected[param_name] = self[param_name]

        return injected

    def validate_for_step(self, step_func: callable, exclude: list[str] = None) -> list[str]:
        """Validate that all required parameters are available.

        Args:
            step_func: Step function to validate
            exclude: List of parameter names to exclude from validation (e.g. inputs)

        Returns:
            List of missing required parameters
        """
        sig = inspect.signature(step_func)
        missing = []
        exclude = exclude or []

        for param_name, param in sig.parameters.items():
            # Skip optional parameters
            if param_name in ("self", "cls"):
                continue
            if param_name in exclude:
                continue
            if param.default != inspect.Parameter.empty:
                continue
            if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue

            # Check if required param is missing
            if param_name not in self.keys():
                missing.append(param_name)

        return missing

    @property
    def _trackable_params(self) -> dict[str, Any]:
        """Return a cleaned dict of parameters suitable for experiment tracking.

        Filters out non-serializable values and truncates long strings.
        Uses the ``_tracked_keys`` set if ``mark_as_tracked()`` was called,
        otherwise includes all parameters.

        Returns:
            Dict of serializable parameters.
        """
        all_params = self.to_dict()

        # If user explicitly marked params, filter to those
        if hasattr(self, "_tracked_keys") and self._tracked_keys:
            all_params = {k: v for k, v in all_params.items() if k in self._tracked_keys}

        # Clean values for tracking
        clean: dict[str, Any] = {}
        for k, v in all_params.items():
            if k.startswith("_"):
                continue
            if isinstance(v, (int, float, bool, str, type(None))):
                if isinstance(v, str) and len(v) > 250:
                    clean[k] = v[:250]
                else:
                    clean[k] = v
            else:
                try:
                    clean[k] = str(v)[:250]
                except Exception:
                    clean[k] = f"<{type(v).__name__}>"

        return clean

    def mark_as_tracked(self, *param_names: str) -> "Context":
        """Mark specific parameters for experiment tracking.

        When this method is called, only the named parameters will be
        included in auto-tracked experiment logs. If never called,
        **all** parameters are tracked (the default).

        Args:
            *param_names: Parameter names to include in tracking.

        Returns:
            self, for chaining.

        Example::

            ctx = context(
                learning_rate=0.001,
                epochs=10,
                batch_size=32,
                _internal_flag=True,  # won't be tracked (starts with _)
            ).mark_as_tracked("learning_rate", "epochs", "batch_size")
        """
        if not hasattr(self, "_tracked_keys"):
            self._tracked_keys: set[str] = set()
        self._tracked_keys.update(param_names)
        return self

    def __repr__(self) -> str:
        params_str = ", ".join(f"{k}={v}" for k, v in list(self._params.items())[:5])
        if len(self._params) > 5:
            params_str += "..."
        return f"Context({params_str})"


def context(**kwargs) -> Context:
    """Create a new context with parameters.

    Example:
        >>> ctx = context(learning_rate=0.001, epochs=10, batch_size=32)
    """
    return Context(**kwargs)


_active = ContextVar("flowyml_context", default=None)


def current_context() -> Context:
    """Get the active Light run's configuration in a step, condition or event callback."""
    active = _active.get()
    if active is None:
        raise RuntimeError("No FlowyML Light pipeline is executing in this context")
    return active


def run_context(base=None, overrides=None) -> Context:
    """Take a per-run snapshot without mutating the caller's parameters."""
    result = {}
    for value in (base, overrides):
        if value is None:
            continue
        if isinstance(value, Context):
            value = value.to_dict()
        if not isinstance(value, Mapping) or not all(isinstance(k, str) for k in value):
            raise TypeError("Pipeline context must be a Context or a mapping with string keys")
        result.update(value)
    snapshot = Context(**result)
    for source in (base, overrides):
        if isinstance(source, Context) and getattr(source, "_tracked_keys", None):
            snapshot.mark_as_tracked(*source._tracked_keys)
    return snapshot


@contextmanager
def activated(context):
    token = _active.set(context)
    try:
        yield context
    finally:
        _active.reset(token)
