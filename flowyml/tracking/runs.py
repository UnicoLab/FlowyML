"""Run Management - Track individual pipeline runs."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Optional
from datetime import datetime
from dataclasses import dataclass, field


def write_run_snapshot(path: Path, data: dict) -> None:
    """Replace a complete run record atomically for readers in other processes."""
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, indent=2)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def matches_snapshot(data: dict, run: dict) -> bool:
    """Compare persisted attempt identifiers, including older SDK JSON layouts."""
    metadata = data.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    saved = {**metadata, **data}
    fields = ("run_file_id", "remote_job_id", "start_time")
    if not saved.get("run_file_id") and saved.get("project") and saved["project"] != run.get("project"):
        return False
    return all(not saved.get(key) or saved[key] == run.get(key) for key in fields)


def owned_legacy_snapshot(data: dict, run: dict, alias: Path) -> bool:
    """A project-local legacy snapshot can prove its identity with its recorded native job or start."""
    from flowyml.utils.config import get_config

    if not matches_snapshot(data, run):
        return False
    if run.get("_allow_legacy_run_files") is not False or data.get("run_file_id"):
        return True
    project = run.get("project")
    if not project or Path(project).name != project or project in {".", ".."}:
        return False
    metadata = data.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return alias.parent.resolve() == (get_config().projects_dir / project / "runs").resolve() and bool(
        data.get("start_time") or data.get("remote_job_id") or metadata.get("remote_job_id"),
    )


def snapshot_path(run: dict) -> Path:
    from flowyml.utils.config import get_config
    from flowyml.utils.run_logs import run_files_directory

    return run_files_directory(get_config().runs_dir, run) / "run.json"


def adopt_previous_snapshot(run: dict, store, alias: Path) -> None:
    """Bind a verified pre-upgrade alias before the SDK replaces the store's old row."""
    from filelock import FileLock

    from flowyml.utils.run_logs import scope_run_files

    marker = alias.parent / ".snapshot-owners" / alias.name
    if not alias.is_file() or marker.is_file():
        return
    previous = store.load_run(run["run_id"])
    if not previous or previous.get("run_file_id") == run["run_file_id"]:
        return
    previous = scope_run_files({**previous, "project": previous.get("project") or run.get("project")}, store)
    marker.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(marker) + ".lock"):
        if marker.exists():
            return
        try:
            old = json.loads(alias.read_text())
        except (OSError, ValueError):
            return
        if owned_legacy_snapshot(old, previous, alias):
            write_run_snapshot(
                marker,
                {
                    "owner": previous["_run_file_owner"],
                    "attempt": previous["_run_file_scope"],
                    "start": previous.get("start_time") or "",
                },
            )


def write_scoped_snapshot(run: dict, data: dict, alias: Path, *, claim: bool = False) -> None:
    """Publish one immutable-location attempt and its backwards-compatible current-run filename."""
    from filelock import FileLock

    canonical = snapshot_path(run)
    canonical.parent.mkdir(parents=True, exist_ok=True)
    data = {**data, "project": run.get("project")}
    if run.get("run_file_id"):
        data["run_file_id"] = run["run_file_id"]
    write_run_snapshot(canonical, data)
    aliases = alias.parent / ".snapshot-owners"
    aliases.mkdir(parents=True, exist_ok=True)
    marker = aliases / alias.name
    with FileLock(str(marker) + ".lock"):
        previous = json.loads(marker.read_text()) if marker.is_file() else {}
        owner = run["_run_file_owner"]
        attempt = run["_run_file_scope"]
        if previous and previous.get("owner") != owner:
            return
        replacing = previous and previous["attempt"] != attempt
        if replacing and (not claim or (run.get("start_time") or "") < previous.get("start", "")):
            return
        if alias.is_file() and not replacing:
            old = json.loads(alias.read_text())
            if not (matches_snapshot(old, run) if previous else owned_legacy_snapshot(old, run, alias)):
                return
        write_run_snapshot(marker, {"owner": owner, "attempt": attempt, "start": run.get("start_time") or ""})
        write_run_snapshot(alias, data)


@dataclass
class RunMetadata:
    """Metadata for a pipeline run."""

    run_id: str
    pipeline_name: str
    started_at: datetime
    ended_at: datetime | None = None
    status: str = "running"  # running, success, failed
    parameters: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "run_id": self.run_id,
            "pipeline_name": self.pipeline_name,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "status": self.status,
            "parameters": self.parameters,
            "metrics": self.metrics,
            "tags": self.tags,
        }


class Run:
    """Represents a single pipeline execution run.

    Example:
        >>> run = Run(run_id="training_20240115_120000", pipeline_name="training_pipeline")
        >>> run.log_metric("accuracy", 0.95)
        >>> run.complete(status="success")
    """

    def __init__(
        self,
        run_id: str,
        pipeline_name: str,
        parameters: dict[str, Any] | None = None,
        tags: dict[str, str] | None = None,
        runs_dir: str | Path = ".flowyml/runs",
        *,
        file_record: dict | None = None,
    ):
        self.run_id = run_id
        self.file_record = file_record
        self.pipeline_name = pipeline_name

        self.metadata = RunMetadata(
            run_id=run_id,
            pipeline_name=pipeline_name,
            started_at=datetime.now(),
            parameters=parameters or {},
            tags=tags or {},
        )

        # Storage
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

        self._save()

    def log_metric(self, name: str, value: Any) -> None:
        """Log a metric for this run."""
        self.metadata.metrics[name] = value
        self._save()

    def log_metrics(self, metrics: dict[str, Any]) -> None:
        """Log multiple metrics."""
        self.metadata.metrics.update(metrics)
        self._save()

    def log_parameter(self, name: str, value: Any) -> None:
        """Log a parameter."""
        self.metadata.parameters[name] = value
        self._save()

    def add_tag(self, key: str, value: str) -> None:
        """Add a tag to the run."""
        self.metadata.tags[key] = value
        self._save()

    def complete(self, status: str = "success") -> None:
        """Mark run as complete.

        Args:
            status: Final status ("success" or "failed")
        """
        self.metadata.status = status
        self.metadata.ended_at = datetime.now()
        self._save()

    def get_duration(self) -> float | None:
        """Get run duration in seconds."""
        if self.metadata.ended_at:
            return (self.metadata.ended_at - self.metadata.started_at).total_seconds()
        return None

    def _save(self) -> None:
        """Save run metadata to disk."""
        alias = self.runs_dir / f"{self.run_id}.json"
        run_file = snapshot_path(self.file_record) if self.file_record else alias
        snapshot = {}
        if run_file.is_file():
            try:
                previous = json.loads(run_file.read_text())
                if isinstance(previous, dict) and "state" in previous and "steps" in previous:
                    snapshot = previous
            except (OSError, ValueError):
                pass
        tracked = self.metadata.to_dict()
        if snapshot.get("start_time"):
            tracked["started_at"] = snapshot["start_time"]
        if snapshot.get("end_time"):
            tracked["ended_at"] = snapshot["end_time"]
        data = {**snapshot, **tracked}
        if self.file_record:
            write_scoped_snapshot(self.file_record, data, alias)
        else:
            write_run_snapshot(run_file, data)

    @classmethod
    def load(
        cls,
        run_id: str,
        runs_dir: str | Path | None = None,
        *,
        project: str | None = None,
        file_record: dict | None = None,
    ) -> Optional["Run"]:
        """Read a project-selected run, an already resolved attempt or a standalone tracking directory."""
        from flowyml.utils.config import get_config
        from flowyml.utils.run_logs import run_directory

        config = get_config()
        if runs_dir is None and file_record is None:
            from flowyml.storage.run_stores import find_stored_run
            from flowyml.ui.backend.dependencies import iter_metadata_stores

            file_record, _ = find_stored_run(run_id, iter_metadata_stores(), project=project)
            if project is not None and file_record is None:
                return None
        if file_record is not None:
            if file_record.get("run_id") != run_id or not file_record.get("_run_file_scope"):
                raise ValueError("A store-resolved record for the requested run is required")
            project = file_record.get("project")
        directory = Path(runs_dir or config.runs_dir)
        if runs_dir is None and project and Path(project).name == project and project not in {".", ".."}:
            directory = config.projects_dir / project / "runs"
        base = run_directory(directory, run_id)
        alias = base.with_name(base.name + ".json")
        canonical = snapshot_path(file_record) if file_record else None
        run_file = canonical or alias
        if not run_file.exists() and file_record:
            run_file = alias
            if not run_file.exists() and file_record.get("_allow_legacy_run_files") and project:
                run_file = config.runs_dir / alias.name
        if not run_file.is_file():
            return None
        try:
            with run_file.open() as handle:
                data = json.load(handle)
            if file_record:
                valid = (
                    matches_snapshot(data, file_record)
                    if run_file == canonical
                    else owned_legacy_snapshot(data, file_record, run_file)
                )
                if not valid:
                    return None
            run = cls.__new__(cls)
            run.file_record = file_record
            run.run_id = data["run_id"]
            run.pipeline_name = data["pipeline_name"]
            run.runs_dir = directory
            run.metadata = RunMetadata(
                run_id=run.run_id,
                pipeline_name=run.pipeline_name,
                started_at=datetime.fromisoformat(data.get("started_at") or data["start_time"]),
                status=data.get("status") or data["state"],
                metrics=data.get("metrics", {}),
                parameters=data.get("parameters", {}),
                tags=data.get("tags", {}),
            )
            ended_at = data.get("ended_at") or data.get("end_time")
            if ended_at:
                run.metadata.ended_at = datetime.fromisoformat(ended_at)

            return run

        except Exception:
            return None

    def __repr__(self) -> str:
        return f"Run(id='{self.run_id}', status='{self.metadata.status}')"
