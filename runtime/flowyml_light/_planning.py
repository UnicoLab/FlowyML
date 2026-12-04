"""An import and validation scope shared by the CLI and both execution engines."""

import contextlib
import sys
from contextvars import ContextVar

_planning_steps = ContextVar("flowyml_planning_steps", default=None)


def planning_active() -> bool:
    """Return whether this thread or task is preparing a pipeline preview."""
    return _planning_steps.get() is not None


def record_registration(registry, key, step):
    created = _planning_steps.get()
    if created is not None:
        created.append((registry, key, step, registry.get(key)))


@contextlib.contextmanager
def planning_only(*, importing: bool = False):
    """Track steps created by this preview so failed imports and transient factories can be retried."""
    loaded = set(sys.modules)
    created = []
    token = _planning_steps.set(created)
    keep = False
    try:
        yield
        keep = importing  # A successfully imported module remains available for real runs.
    finally:
        _planning_steps.reset(token)
        if not keep:
            for registry, key, step, previous in reversed(created):
                owner = getattr(step.func, "__module__", None)
                if owner in sys.modules and owner not in loaded:
                    continue  # Keep a dependency that finished importing, even if its caller failed.
                if registry.get(key) is step:
                    if previous is None:
                        del registry[key]
                    else:
                        registry[key] = previous
