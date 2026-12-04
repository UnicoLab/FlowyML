"""Pipeline checkpointing for resumable execution."""

import json
import pickle
import tempfile
from contextlib import suppress
from uuid import uuid4

from filelock import FileLock

from flowyml.utils.run_logs import run_directory
from pathlib import Path
from typing import Any
from datetime import datetime


class PipelineCheckpoint:
    """Save and restore pipeline execution state.

    Allows resuming failed pipelines from the last successful step.

    Examples:
        >>> checkpoint = PipelineCheckpoint(run_id="run_123")
        >>> # Save state after each step
        >>> checkpoint.save_step_state("step1", outputs)
        >>> # Resume from checkpoint
        >>> state = checkpoint.load()
        >>> last_step = state["last_completed_step"]
    """

    def __init__(
        self,
        run_id: str,
        checkpoint_dir: str = ".flowyml/checkpoints",
    ):
        self.run_id = run_id
        self.checkpoint_dir = Path(checkpoint_dir)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

        self.state_dir = run_directory(self.checkpoint_dir, run_id)
        self.state_dir.mkdir(exist_ok=True)
        self.checkpoint_file = self.checkpoint_dir / f"{run_id}.json"
        self._lock = FileLock(self.state_dir / ".lock")

    def _write(self, data: dict[str, Any]) -> None:
        with tempfile.TemporaryDirectory(dir=self.checkpoint_dir) as directory:
            staged = Path(directory) / "checkpoint.json"
            with staged.open("w") as handle:
                json.dump(data, handle, indent=2)
            staged.replace(self.checkpoint_file)

    def _state_file(self, data, step_name):
        name = data.get("state_files", {}).get(step_name, f"{step_name}.pkl")
        if Path(name).name != name or not name.endswith(".pkl"):
            raise ValueError(f"Invalid checkpoint file for step '{step_name}'")
        return self.state_dir / name

    def save_step_state(
        self,
        step_name: str,
        outputs: Any,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Publish the new payload and manifest together. Readers keep the old payload until commit."""
        with self._lock:
            data = self.load()
            old_file = self._state_file(data, step_name) if step_name in data.get("completed_steps", []) else None
            payload = self.state_dir / f"{uuid4().hex}.pkl"
            try:
                with payload.open("xb") as handle:
                    pickle.dump(outputs, handle)
                completed = data.setdefault("completed_steps", [])
                if step_name not in completed:
                    completed.append(step_name)
                data.setdefault("state_files", {})[step_name] = payload.name
                data.setdefault("step_metadata", {})[step_name] = metadata or {}
                pending = data.get("rerun_steps", [])
                if step_name in pending:
                    pending.remove(step_name)
                data.update(run_id=self.run_id, last_completed_step=step_name, last_update=datetime.now().isoformat())
                self._write(data)
            except BaseException:
                payload.unlink(missing_ok=True)
                raise
            if old_file is not None:
                with suppress(OSError):
                    old_file.unlink(missing_ok=True)

    def read_step(self, step_name: str) -> tuple[Any, dict]:
        """Read the payload and metadata from the same committed checkpoint."""
        with self._lock:
            data = self.load()
            if step_name not in data.get("completed_steps", []):
                raise FileNotFoundError(f"No checkpoint found for step: {step_name}")
            path = self._state_file(data, step_name)
            if path.exists():
                with path.open("rb") as handle:
                    value = pickle.load(handle)
            elif step_name in data.get("step_outputs", {}):
                value = data["step_outputs"][step_name]
            else:
                raise FileNotFoundError(f"No checkpoint found for step: {step_name}")
            return value, data.get("step_metadata", {}).get(step_name, {})

    def load_step_state(self, step_name: str) -> Any:
        """Load a step value from a current or legacy checkpoint."""
        return self.read_step(step_name)[0]

    def load(self) -> dict[str, Any]:
        try:
            with self.checkpoint_file.open() as handle:
                return json.load(handle)
        except FileNotFoundError:
            return {}

    def exists(self) -> bool:
        return self.checkpoint_file.is_file()

    def get_completed_steps(self) -> list:
        return self.load().get("completed_steps", [])

    def save(self, data: dict[str, Any]) -> None:
        """Merge arbitrary checkpoint metadata atomically."""
        with self._lock:
            existing = self.load()
            existing.update(data)
            existing.setdefault("run_id", self.run_id)
            existing["last_update"] = data.get("last_update", datetime.now().isoformat())
            self._write(existing)

    def rewind(self, keep, execute) -> dict:
        """Invalidate the old suffix before executing it, including across failures and process restarts."""
        with self._lock:
            data = self.load()
            previous = data.get("completed_steps", [])
            completed = [name for name in previous if name in keep and name != "pipeline_complete"]
            removed = set(previous).difference(completed)
            files = []
            for name in removed:
                # Discard malformed legacy references without unlinking an unrelated path.
                with suppress(ValueError):
                    files.append(self._state_file(data, name))
            for key in ("state_files", "step_metadata", "step_outputs"):
                if key in data:
                    data[key] = {name: value for name, value in data[key].items() if name not in removed}
            data.update(
                completed_steps=completed,
                last_completed_step=completed[-1] if completed else None,
                last_update=datetime.now().isoformat(),
                rerun_steps=sorted(
                    (set(data.get("rerun_steps", [])) | set(execute) | removed)
                    - set(completed)
                    - {"pipeline_complete"},
                ),
            )
            self._write(data)
            for path in files:
                with suppress(OSError):
                    path.unlink(missing_ok=True)
            return data

    def clear(self) -> None:
        """Remove the published checkpoint and its payloads."""
        with self._lock:
            self.checkpoint_file.unlink(missing_ok=True)
            for path in self.state_dir.glob("*.pkl"):
                path.unlink()

    def resume_point(self) -> str | None:
        """Get the resume point (last completed step)."""
        data = self.load()
        return data.get("last_completed_step")


def checkpoint_enabled_pipeline(pipeline, run_id: str):
    """Wrap a pipeline to enable checkpointing.

    This is a decorator-style wrapper that adds checkpoint functionality.
    When resuming, completed steps are skipped and their cached outputs
    are injected automatically by the orchestrator.
    """
    from functools import wraps
    from flowyml.utils.config import get_config

    original_run = pipeline.run

    @wraps(original_run)
    def run_with_checkpoints(*args, **kwargs):
        selected_id = kwargs.setdefault("run_id", run_id)
        if kwargs.get("dry_run") or "_resume_checkpoint" in kwargs:
            return original_run(*args, **kwargs)
        checkpoint = PipelineCheckpoint(selected_id, str(get_config().checkpoint_dir))
        if "pipeline_complete" in checkpoint.get_completed_steps():
            import warnings

            warnings.warn(f"Pipeline run '{selected_id}' already completed. Re-running from scratch.", stacklevel=2)
            checkpoint.clear()
        return original_run(*args, _resume_checkpoint=checkpoint, **kwargs)

    pipeline.run = run_with_checkpoints
    return pipeline
