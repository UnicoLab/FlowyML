"""Build the SDK graph or run a selected entrypoint under VS Code's Python debugger."""

import argparse
import importlib.util
import inspect
import json
import os
import sys
from contextlib import contextmanager, suppress
from pathlib import Path


def is_local_job(target):
    try:
        from flowyml.light import Pipeline
    except ImportError:
        return False
    return isinstance(target, Pipeline)


@contextmanager
def planning(importing=False):
    try:
        try:
            from flowyml_light._planning import planning_only
        except ModuleNotFoundError:
            from flowyml.core.step import planning_only
    except ImportError:
        # Older SDK releases predate planning_only. Block pipeline.run at import and factory time.
        from unittest.mock import patch
        from flowyml import Pipeline

        with patch.object(
            Pipeline,
            "run",
            side_effect=ValueError("Move the run() call under an if __name__ == '__main__' guard."),
        ):
            yield
    else:
        with planning_only(importing=importing):
            yield


def load_target(filename, symbol):
    parts = [filename.stem]
    root = filename.parent
    while (root / "__init__.py").is_file():
        parts.insert(0, root.name)
        root = root.parent
    sys.path[:0] = [str(root), str(Path.cwd()), str(filename.parent)]
    name = ".".join(parts)
    spec = importlib.util.spec_from_file_location(name, filename)
    if not spec or not spec.loader:
        raise ValueError(f"Cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    with planning(importing=True):
        spec.loader.exec_module(module)
    with planning(importing=True):
        target = getattr(module, symbol)
        if callable(target) and not hasattr(target, "run"):
            target = target()
        if not is_local_job(target) and (
            not callable(getattr(target, "build", None)) or not callable(getattr(target, "run", None))
        ):
            raise ValueError(f"{symbol} must be a pipeline or a zero-argument pipeline factory")
    return target


def declared_ports(ports):
    return {
        p.name: {
            "type": p.kind.capitalize(),
            "pythonType": getattr(p.python_type, "__name__", ""),
            "description": p.description,
        }
        for p in ports
    }


def graph(pipeline):
    errors = []
    with planning():
        try:
            if not is_local_job(pipeline):
                pipeline.build()
        except ValueError as exc:
            if not getattr(getattr(pipeline, "dag", None), "nodes", None):
                raise
            errors.append(str(exc))
    dag = pipeline.dag
    nodes = []
    for name, node in dag.nodes.items():
        step = node.step
        cache = getattr(step, "cache", None)
        resources = getattr(step, "resources", None)
        path, line = getattr(step, "source_file", None), getattr(step, "source_line", None)
        if not path and getattr(step, "func", None):
            with suppress(OSError, TypeError):
                path, line = inspect.getsourcefile(step.func), inspect.getsourcelines(step.func)[1]
        nodes.append(
            {
                "name": name,
                "inputs": list(node.inputs or []),
                "outputs": list(node.outputs or []),
                "dependencies": sorted(dag.edges.get(name, ())),
                "portDetails": declared_ports((*step.inputs, *step.outputs)) if is_local_job(pipeline) else {},
                "contextParams": step.context_parameters(pipeline.context.keys())
                if hasattr(step, "context_parameters")
                else [],
                "group": getattr(step, "execution_group", None),
                "cache": getattr(cache, "__name__", cache),
                "resources": resources.to_dict() if hasattr(resources, "to_dict") else resources,
                "file": str(Path(path).resolve()) if path else None,
                "line": max(0, (line or 1) - 1),
            },
        )
    pipeline_ports = declared_ports(pipeline.inputs) if is_local_job(pipeline) else {}
    return {
        "name": pipeline.name,
        "nodes": nodes,
        "errors": errors,
        "pipelineInputs": list(pipeline_ports),
        "portDetails": pipeline_ports,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["graph", "run", "debug"])
    parser.add_argument("file", type=Path)
    parser.add_argument("symbol")
    args = parser.parse_args()
    protocol = None
    if args.action == "graph":
        protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    target = load_target(args.file.resolve(), args.symbol)
    if protocol:
        json.dump(graph(target), protocol, default=str)
        protocol.close()
    elif is_local_job(target):
        result = target.run(cache_dir=None) if args.action == "debug" else target.run()
        print(result.summary())
    else:
        from flowyml import LocalStack, VersionedPipeline
        from flowyml.utils.config import get_config

        config = get_config()
        stack = LocalStack(artifact_path=str(config.artifacts_dir), metadata_path=str(config.metadata_db))
        pipeline = target.pipeline if isinstance(target, VersionedPipeline) else target
        # The SDK normally preserves an executor supplied by a factory when switching stacks.
        # These two editor actions explicitly run steps in the local Python process.
        pipeline.executor = stack.executor
        if hasattr(pipeline, "_provided_executor"):
            pipeline._provided_executor = stack.executor
        if args.action == "debug":
            pipeline.cache_store = None
        result = target.run(stack=stack, orchestrator=stack.orchestrator, auto_start_ui=False)
        if not result.success:
            for step in result.step_results.values():
                if step.error:
                    print(step.error, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
