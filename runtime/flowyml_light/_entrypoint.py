"""Resolve local files, installed modules and conventional project pipeline names."""

import importlib
import importlib.util
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

from ._planning import planning_only


class PipelineEntrypointNotFoundError(AttributeError):
    """The module does not export the requested pipeline or factory."""


@contextmanager
def load_pipeline_entrypoint(
    load_module: Callable[[], ModuleType],
    name: str | None = None,
    *,
    dry_run: bool = False,
) -> Iterator[tuple[str, Any]]:
    """Import the module and select its export, retaining successful module registrations."""
    with planning_only(importing=True) if dry_run else nullcontext():
        module = load_module()
    # A module can provide an export dynamically through __getattr__.
    with planning_only() if dry_run else nullcontext():
        names = (name,) if name is not None else ("create_pipeline", "pipeline", "job")
        for candidate in names:
            try:
                exported = getattr(module, candidate)
            except AttributeError:
                continue
            yield candidate, exported
            return
    if name is not None:
        raise PipelineEntrypointNotFoundError(
            f"Pipeline '{name}' not found in module '{module.__name__}'",
        )
    raise PipelineEntrypointNotFoundError(
        "Pipeline module must define 'create_pipeline()' function, 'pipeline' or 'job' variable",
    )


@contextmanager
def load_reference(reference: str, *, preview: bool = False):
    location, separator, export = reference.rpartition(":")
    if not separator or not export.isidentifier():
        location, export = reference, None
    cwd = Path.cwd()
    if location.endswith(".py"):
        file = Path(location).resolve(strict=True)
    else:
        candidates = [
            cwd / "pipelines" / f"{location}.py",
            cwd / f"{location}.py",
            cwd / "pipelines" / f"{location}_pipeline.py",
        ]
        file = next((path.resolve() for path in candidates if path.is_file()), None)

    roots = [str(cwd)]
    if file is None:
        module_name = location
        load = partial(_import_reference, module_name, candidates if export is None else ())
    else:
        # Keep importable dotted names for remote workers and package-relative imports.
        base = file.parent
        while (base / "__init__.py").is_file() and base != base.parent:
            base = base.parent
        project_root = cwd if file.is_relative_to(cwd) else base
        module_name = ".".join(file.relative_to(project_root).with_suffix("").parts)
        roots = [str(file.parent), str(base), *roots]
        load = partial(_load_module, module_name, file)

    paths = list(dict.fromkeys(roots))
    sys.path[:0] = paths
    try:
        with load_pipeline_entrypoint(load, export, dry_run=preview) as (name, value):
            yield f"{module_name}:{name}", value
    finally:
        # Keep sys.path edits made by the job or by another caller.
        for path in paths:
            for index, entry in enumerate(sys.path):
                if entry is path:
                    del sys.path[index]
                    break


def _import_reference(module_name, candidates):
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if not candidates or exc.name != module_name:
            raise
        looked = "\n".join(f"  - {path}" for path in candidates)
        raise FileNotFoundError(f"Pipeline {module_name!r} not found. Looked in:\n{looked}") from exc


def _load_module(module_name: str, pipeline_file: Path) -> ModuleType:
    # Reuse a loaded module so a second submission does not register its steps twice.
    module = sys.modules.get(module_name)
    source = getattr(module, "__file__", None)
    if not source or Path(source).resolve() != pipeline_file.resolve():
        spec = importlib.util.spec_from_file_location(module_name, pipeline_file)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load pipeline from {pipeline_file}")
        previous = module
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if previous is None:
                del sys.modules[module_name]
            else:
                sys.modules[module_name] = previous
            raise

    return module
