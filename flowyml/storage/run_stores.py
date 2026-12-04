"""Find the metadata stores that own local, project, and remote-stack runs."""

import hashlib
import logging
import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

from flowyml.storage.sql import RunProjectConflictError, SQLMetadataStore
from flowyml.utils.config import get_config

logger = logging.getLogger(__name__)


def run_start_timestamp(value: str | None) -> float:
    """Order ISO timestamps by instant, including legacy local timestamps."""
    if not isinstance(value, str):
        return float("-inf")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return float("-inf")


def _project_for_path(path):
    if path.name == "metadata.db" and path.parent.parent == get_config().projects_dir.resolve():
        return path.parent.name
    return None


def store_project_name(store):
    path = getattr(store, "db_path", None)
    if path:
        return _project_for_path(Path(path).resolve())
    return None


def remember_run_store(store):
    """Remember SDK runs in custom SQLite stores across processes."""
    if not isinstance(store, SQLMetadataStore) or not store.db_path or not store.db_path.is_file():
        return
    config = get_config()
    path = store.db_path.resolve()
    if path == config.metadata_db.resolve() or _project_for_path(path):
        return
    registry = config.runs_dir / ".metadata-stores"
    marker = registry / hashlib.sha256(str(path).encode()).hexdigest()
    if marker.is_file():
        return
    try:
        registry.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=registry, mode="w", encoding="utf-8", prefix=".", delete=False) as handle:
            handle.write(str(path))
        try:
            Path(handle.name).replace(marker)
        finally:
            Path(handle.name).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Run saved in %s, but its store could not be indexed: %s", path, exc)


def _locations():
    from flowyml.core.project import ProjectManager
    from flowyml.plugins.stack_config import get_stack_manager

    config = get_config()
    legacy = {}
    for project in sorted(ProjectManager().list_projects(), key=lambda item: item.get("name") or ""):
        name = project.get("name")
        if name and Path(name).name == name and name not in {".", ".."}:
            yield name, config.projects_dir / name / "metadata.db"
            prefix, sep, _ = name.partition("?")
            if sep and prefix:
                legacy.setdefault(config.projects_dir / prefix, []).append(name)
    # Older releases passed filenames through a URL parser. Runs from projects
    # containing '?' could land in a sibling file named only for the prefix.
    for path, names in legacy.items():
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                tables = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('runs','artifacts')",
                )
                if len(tables.fetchall()) == 2:
                    yield names[0] if len(names) == 1 else None, path
        except sqlite3.Error:
            continue
    for marker in (config.runs_dir / ".metadata-stores").glob("[!.]*"):
        try:
            yield None, Path(marker.read_text(encoding="utf-8"))
        except OSError:
            continue
    stacks = get_stack_manager()
    for name in stacks.list_stacks():
        spec = stacks.get_stack(name).metadata_store or {}
        if isinstance(spec, dict) and spec.get("path"):
            yield None, spec["path"]


@lru_cache(maxsize=32)
def _open_store(url):
    return SQLMetadataStore(db_url=url)


def available_run_stores(default):
    """Visit each configured database once, without initializing unused SQLite files."""
    yield store_project_name(default), default
    seen = {default.engine.url}
    for name, location in _locations():
        try:
            url = make_url(str(location)) if "://" in str(location) else URL.create("sqlite", database=str(location))
            if url.get_backend_name() == "sqlite":
                if not url.database or not Path(url.database).is_file():
                    continue
                url = url.set(database=str(Path(url.database).resolve()))
            if url not in seen:
                store = _open_store(url)
                seen.add(url)
                yield name, store
        except (OSError, SQLAlchemyError):
            logger.debug("Could not open a configured metadata store", exc_info=True)


class AmbiguousRunError(LookupError):
    """Several projects have independently recorded this run ID."""

    def __init__(self, run_id, projects):
        self.projects = sorted(projects, key=lambda value: (value is not None, value or ""))
        choices = ", ".join(repr(p) if p is not None else "unassigned (empty project)" for p in self.projects)
        super().__init__(f"Run {run_id!r} exists in multiple projects. Available projects are {choices}.")


def run_project(record, store_project):
    """An explicit assignment takes precedence over the location of the database."""
    assigned = record.get("project")
    return (store_project if assigned is None else assigned) or None


def prefer_run_store(project, store_project):
    """Prefer a project's dedicated database to a shared mirror of the same run."""
    if store_project is None:
        return 0
    return 2 if project == store_project else 1


def find_stored_run(
    run_id,
    stores,
    *,
    project=None,
    start_time=None,
    run_file_id=None,
    remote_job_id=None,
    summary_only=False,
    source_store=None,
    allow_previous_project=False,
):
    """Resolve a run by project and optional worker identity. An empty project selects unassigned runs."""
    from flowyml.utils.run_logs import scope_run_files

    matches = {}
    copies = 0
    for store_project, store in stores:
        if source_store is not None and store is not source_store:
            if store.get_run_status(run_id) is not None:
                copies += 1
            continue
        run = store.get_run_header(run_id) if summary_only else store.load_run(run_id)
        if run is None:
            continue
        copies += 1
        if store_project is None:
            store_project = store_project_name(store)
        owner = run_project(run, store_project)
        rank = prefer_run_store(owner, store_project)
        if owner not in matches or rank > matches[owner][0]:
            matches[owner] = rank, run, store

    # Verify the attempt on the authoritative copy. A stale shared mirror may still reference a replaced worker.
    qualified = {}
    for owner, (_, run, store) in matches.items():
        if project is not None and (owner or "") != project:
            if not (
                allow_previous_project
                and run_file_id
                and start_time
                and project in run.get("_previous_run_projects", ())
            ):
                continue
        if start_time is not None and run.get("start_time") != start_time:
            continue
        if run_file_id is not None and run.get("run_file_id") != run_file_id:
            continue
        if remote_job_id is not None:
            from flowyml.ui.backend.cloud_providers import cloud_metadata

            if cloud_metadata(run).get("remote_job_id") != remote_job_id:
                continue
        qualified[owner] = run, store
    if not qualified:
        return None, None
    if len(qualified) > 1:
        raise AmbiguousRunError(run_id, qualified)
    owner, (run, store) = qualified.popitem()
    run = {**run, "project": owner}
    if not summary_only:
        run = scope_run_files(run, store, allow_legacy=copies == 1)
    return run, store


def move_project_runs(stores, transfers):
    """Move each selected run and its physical mirrors, checking every destination before writing."""
    stores = list(stores)
    destinations = {}
    for run_id, source, destination in transfers:
        source, destination = source or None, destination or None
        if source == destination:
            continue
        key = (run_id, destination)
        if key in destinations and destinations[key] != source:
            raise RunProjectConflictError(
                f"Multiple source projects would assign run {run_id!r} to the same destination",
            )
        destinations[key] = source
    if not destinations:
        return
    with stores[0][1].run_dispatch("project", {run_id for run_id, _ in destinations}), ExitStack() as transactions:
        changes = {}
        for (run_id, destination), source in destinations.items():
            found = False
            for store_project, store in stores:
                row = store.load_run(run_id)
                if row is None:
                    continue
                owner = run_project(row, store_project)
                if owner == destination:
                    raise RunProjectConflictError(f"The destination project already has a run with ID {run_id!r}")
                if owner == source:
                    found = True
                    changes.setdefault(store, []).append((run_id, destination or "", owner, store_project, row))
            if not found:
                raise KeyError(run_id)
        for store in sorted(changes, key=lambda s: str(s.engine.url)):
            connection = transactions.enter_context(store.engine.begin())
            for run_id, destination, owner, store_project, row in sorted(changes[store], key=lambda change: change[0]):
                store.update_run_project(
                    run_id,
                    destination,
                    connection=connection,
                    source_project=owner,
                    store_project=store_project,
                    previous=row,
                )
