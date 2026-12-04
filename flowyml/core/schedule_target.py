"""Reloadable pipeline targets for the local scheduler."""

import importlib
import json
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class ScheduledPipeline:
    """An executable project pipeline or an explicitly registered importable factory."""

    name: str
    directory: str
    stack: str | None = None
    module: str | None = None
    attribute: str | None = None
    project: str | None = None

    @classmethod
    def resolve(cls, name, *, stack=None, factory=None, project=None) -> "ScheduledPipeline":
        directory = Path.cwd().resolve()
        if not name or Path(name).name != name or name in {".", ".."}:
            raise ValueError(f"Invalid pipeline name {name!r}")
        if project and (Path(project).name != project or project in {".", ".."}):
            raise ValueError("Invalid project name")
        if factory is not None:
            module = getattr(factory, "__module__", None)
            attribute = getattr(factory, "__name__", None)
            if (
                module
                and module != "__main__"
                and attribute
                and getattr(sys.modules.get(module), attribute, None) is factory
            ):
                return cls(name, str(directory), stack, module, attribute, project)
        candidates = [directory]
        if project:
            from flowyml.utils.config import get_config

            candidates.insert(0, (get_config().projects_dir / project).resolve())
        for base in candidates:
            for path in (
                base / "pipelines" / f"{name}.py",
                base / f"{name}.py",
                base / "pipelines" / f"{name}_pipeline.py",
            ):
                if path.is_file():
                    return cls(name, str(base), stack, project=project)
        raise FileNotFoundError(
            f"No executable pipeline for {name!r}. Add pipelines/{name}.py or register an importable pipeline factory.",
        )

    def __call__(self):
        # Each worker gets the submitting project's cwd, stack configuration and
        # fresh imports. Concurrent dashboard requests keep their own process state.
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "result.json"
            result = subprocess.run(
                [sys.executable, "-m", "flowyml.core.schedule_target", json.dumps(asdict(self)), str(receipt)],
                cwd=self.directory,
                check=False,
            )
            if receipt.is_file():
                data = json.loads(receipt.read_text(encoding="utf-8"))
                if result.returncode == 0:
                    return data
                raise RuntimeError(data.get("error") or f"Scheduled worker exited with status {result.returncode}")
            raise RuntimeError(f"Scheduled worker exited with status {result.returncode} before recording a run")

    def execute(self):
        if self.module:
            from flowyml.core.entrypoint import load_pipeline_entrypoint, run_pipeline_entrypoint

            options = {"stack": self.stack, "auto_start_ui": False}
            with load_pipeline_entrypoint(lambda: importlib.import_module(self.module), self.attribute) as (
                name,
                factory,
            ):
                result = run_pipeline_entrypoint(factory, f"{self.module}:{name}", options)
            return {
                "run_id": result.run_id,
                "status": result.state,
                "error": next((step.error for step in result.step_results.values() if step.error), None),
            }

        from flowyml.cli.run import run_pipeline

        result = run_pipeline(self.name, stack=self.stack, auto_start_ui=False)
        return {key: result.get(key) for key in ("run_id", "status", "error")}


def _main():
    target = ScheduledPipeline(**json.loads(sys.argv[1]))
    receipt = Path(sys.argv[2])
    try:
        result = target.execute()
    except Exception as exc:
        receipt.write_text(json.dumps({"error": str(exc) or type(exc).__name__}), encoding="utf-8")
        raise
    receipt.write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    _main()
