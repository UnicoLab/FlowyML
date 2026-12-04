"""Owner- and attempt-aware filesystem locations for workers, sync, and viewing."""

import hashlib
import json
from pathlib import Path

from filelock import FileLock

_PRIVATE = {"_previous_run_projects", "_run_file_scope", "_run_file_owner", "_allow_legacy_run_files"}


def _digest(*parts):
    return hashlib.blake2s(json.dumps(parts, default=str).encode(), digest_size=16).hexdigest()


def file_owner(store, project=None):
    """Identify a metadata store without exporting a database URL or credentials."""
    url = getattr(getattr(store, "engine", None), "url", None)
    if isinstance(getattr(url, "drivername", None), str):
        if url.get_backend_name() == "sqlite" and url.database:
            return _digest("sqlite", str(Path(url.database).resolve()))
        return _digest(
            "database",
            url.drivername,
            url.username,
            url.host,
            url.port,
            url.database,
            sorted(url.query.items()),
        )
    path = getattr(store, "db_path", None)
    if isinstance(path, (str, Path)):
        return _digest("sqlite", str(Path(path).resolve()))
    endpoint = getattr(store, "api_url", None)
    return _digest("store", endpoint if isinstance(endpoint, str) else "", project)


def public_run_record(run):
    return {k: v for k, v in run.items() if k not in _PRIVATE} if run.keys() & _PRIVATE else run


def scope_run_files(run, store, *, allow_legacy=None):
    """Return a view for the selected owner. Private hints never enter stored run metadata."""
    run_directory(Path(), run["run_id"])
    owner = file_owner(store, run.get("project"))
    # The SDK token follows the attempt when the user reassigns its project
    # or publishes metadata to a remote server with a different database URL.
    scope = run.get("run_file_id") or _digest(owner, run["run_id"], run.get("start_time"), run.get("remote_job_id"))
    if allow_legacy is None:
        allow_legacy = run.get("_allow_legacy_run_files")
    if allow_legacy is None:
        allow_legacy = True
        if not run.get("run_file_id"):
            from flowyml.utils.config import get_config

            old = run_directory(get_config().runs_dir, run["run_id"])
            if old.exists() or old.with_name(old.name + ".json").is_file():
                allow_legacy = _sole_legacy_owner(run["run_id"], store)
    return {**run, "_run_file_owner": owner, "_run_file_scope": scope, "_allow_legacy_run_files": allow_legacy}


def _sole_legacy_owner(run_id, store):
    from flowyml.storage.run_stores import available_run_stores
    from flowyml.ui.backend.dependencies import get_store

    owner = file_owner(store)
    return not any(
        file_owner(other) != owner and other.get_run_status(run_id) is not None
        for _, other in available_run_stores(get_store())
    )


def checkpoint_root(config, run_id, store, project):
    """Reuse checkpoints across attempts only inside the same project and metadata store."""
    from flowyml.storage.remote import RemoteMetadataStore

    if project is None and isinstance(store, RemoteMetadataStore):
        project = store.project
    root = Path(config.checkpoint_dir)
    raw = run_directory(root, run_id)
    owner = _digest(file_owner(store, project), project)
    scoped = root / ".owners" / owner
    if (scoped / (run_id + ".json")).is_file():
        return scoped
    db_path = getattr(store, "db_path", None)
    default = (
        not project and isinstance(db_path, (str, Path)) and Path(db_path).resolve() == config.metadata_db.resolve()
    )
    marker = root / ".checkpoint-owners" / _digest(run_id)
    if not default and not marker.exists() and not raw.with_name(raw.name + ".json").exists():
        return scoped
    marker.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(marker) + ".lock"):
        if marker.is_file():
            return root if marker.read_text() == owner else scoped
        if raw.with_name(raw.name + ".json").exists():
            previous = store.load_run(run_id)
            if (not previous and not default) or not _sole_legacy_owner(run_id, store):
                return scoped
        marker.write_text(owner)
        return root


def _confined(root, path):
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(Path(root).resolve()):
        raise ValueError("Log path is outside the configured runs directory")
    return resolved


def run_directory(root, run_id):
    if not run_id or run_id in {".", ".."} or Path(run_id).name != run_id:
        raise ValueError("Invalid run ID")
    return _confined(root, Path(root) / run_id)


def _legacy_matches(root, run):
    if run.get("run_file_id") or run.get("_allow_legacy_run_files") is False:
        return False
    snapshot = root.with_name(root.name + ".json")
    if snapshot.is_file():
        try:
            data = json.loads(snapshot.read_text())
            metadata = data.get("metadata") or {}
            if isinstance(metadata, str):
                metadata = json.loads(metadata)
            saved = {**metadata, **data}
        except (OSError, ValueError, TypeError, AttributeError):
            return False
        for field in ("project", "remote_job_id", "start_time", "run_file_id"):
            if saved.get(field) and run.get(field) != saved[field]:
                return False
    return True


def run_files_directory(root, run):
    """Resolve existing unique legacy files or the isolated directory for this execution."""
    old = run_directory(root, run["run_id"])
    scope = run.get("_run_file_scope") or run.get("run_file_id")
    if not scope:
        return old
    directory = _confined(root, Path(root) / ".executions" / _digest(scope) / old.name)
    if directory.exists() or run.get("run_file_id") or not old.is_dir():
        return directory
    # Existing unlabelled files can be adopted in place by one verified legacy
    # owner. Large Azure archives and SQLite event histories need no copying.
    marker = old / ".observation-owner"
    if not marker.is_file() and run.get("_allow_legacy_run_files") is False:
        return directory
    with FileLock(old / ".observation-owner.lock"):
        if marker.exists():
            return old if marker.read_text() == scope else directory
        if _legacy_matches(old, run):
            marker.write_text(scope)
            return old
    return directory


def step_log_path(root, run_id, step_name, *, worker=False, run=None):
    if not step_name or step_name in {".", ".."} or Path(step_name).name != step_name:
        raise ValueError("Invalid step name")
    if run is not None and run.get("run_id") != run_id:
        raise ValueError("Log record does not match the requested run")
    directory = run_files_directory(root, run) if run is not None else run_directory(root, run_id)
    return _confined(root, directory / ("worker-logs" if worker else "logs") / f"{step_name}.log")
