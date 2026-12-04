"""SQLAlchemy-based metadata storage backend."""

import json
import logging
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime
from functools import cached_property
from hashlib import blake2b
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

from filelock import FileLock

# Python 3.11+ has UTC, but Python 3.10 doesn't
try:
    from datetime import UTC
except ImportError:
    from datetime import timezone

    UTC = timezone.utc

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    bindparam,
    create_engine,
    delete,
    false,
    func,
    insert,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool, QueuePool

from flowyml.core.execution_status import STOPPING_RUN_STATES, TERMINAL_RUN_STATES
from flowyml.storage.metadata import MetadataStore

logger = logging.getLogger(__name__)


def _run_lock_key(operation: str, run_id: str) -> int:
    digest = blake2b(f"flowyml:{operation}:{run_id}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def upgrade_metric_summaries(conn) -> None:
    """Distinguish run summaries from worker observations in an existing metrics table."""
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("LOCK TABLE metrics IN ACCESS EXCLUSIVE MODE")
    elif conn.dialect.name == "sqlite":
        # Acquire a write transaction before inspecting the schema, including under Alembic.
        conn.exec_driver_sql("UPDATE metrics SET step = step WHERE 1 = 0")
    if "is_summary" not in {column["name"] for column in inspect(conn).get_columns("metrics")}:
        conn.exec_driver_sql("ALTER TABLE metrics ADD COLUMN is_summary BOOLEAN DEFAULT FALSE")
        conn.exec_driver_sql("CREATE INDEX ix_metrics_run_origin ON metrics (is_summary, run_id, id)")
        conn.exec_driver_sql("UPDATE metrics SET is_summary = NULL")
    elif not conn.execute(text("SELECT 1 FROM metrics WHERE is_summary IS NULL LIMIT 1")).first():
        return
    for run_id, metadata in conn.execute(text("SELECT run_id, metadata FROM runs WHERE metadata IS NOT NULL")):
        try:
            summary = {k: float(v) for k, v in json.loads(metadata).get("metrics", {}).items()}
        except (AttributeError, TypeError, ValueError):
            continue
        if not summary:
            continue
        # The old writer deleted all metrics and inserted its complete step-zero batch before
        # any later observations. Incomplete or ambiguous batches stay available as history.
        rows = conn.execute(
            text(
                "SELECT id, name, value, step FROM metrics WHERE run_id = :run AND is_summary IS NULL "
                "ORDER BY id LIMIT :count",
            ),
            {"run": run_id, "count": len(summary)},
        ).all()
        if {row.name: row.value for row in rows if row.step == 0} == summary:
            conn.execute(text("UPDATE metrics SET is_summary = TRUE WHERE id = :id"), [{"id": row.id} for row in rows])
    conn.exec_driver_sql("UPDATE metrics SET is_summary = FALSE WHERE is_summary IS NULL")


class RunProjectConflictError(ValueError):
    """The run ID in this database already belongs to a different project."""


class SQLMetadataStore(MetadataStore):
    """SQLAlchemy-based metadata storage supporting SQLite and PostgreSQL."""

    def __init__(self, db_path: str | Path = ".flowyml/metadata.db", db_url: str | URL | None = None):
        """Initialize SQL metadata store.

        Args:
            db_path: Path to SQLite database file OR database URL (backward compatible)
            db_url: Explicit database URL (takes precedence if provided)
                   (e.g., sqlite:///path/to/db, postgresql://user:pass@host/db)
        """
        location = str(db_path)
        if db_url is not None or "://" in location or location.startswith("sqlite:"):
            url = make_url(db_url if db_url is not None else location)
            self.db_path = Path(url.database) if url.get_backend_name() == "sqlite" and url.database else None
        else:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            # A literal '?' in a filename must not become a URL query separator.
            url = URL.create("sqlite", database=str(self.db_path.resolve()))

        self.db_url = url.render_as_string(hide_password=False)
        self._init_db(url)

    def _init_db(self, url: URL) -> None:
        """Initialize database schema."""
        # Configure engine
        connect_args = {}
        pool_options = {}
        if url.get_backend_name() == "sqlite":
            connect_args = {"check_same_thread": False}
            if url.database in (None, "", ":memory:", "file::memory:") or url.query.get("mode") == "memory":
                # Retain the in-memory database while giving each transaction exclusive use
                # of its connection. File databases can serve concurrent readers from a pool.
                pool_options = {"poolclass": QueuePool, "pool_size": 1, "max_overflow": 0}

        self.engine = create_engine(
            url,
            connect_args=connect_args,
            **pool_options,
        )

        self.metadata = MetaData()

        # Define tables
        self.runs = Table(
            "runs",
            self.metadata,
            Column("run_id", String, primary_key=True),
            Column("pipeline_name", String),
            Column("status", String),
            Column("start_time", String),
            Column("end_time", String),
            Column("duration", Float),
            Column("metadata", Text),
            Column("project", String),
            Column("created_at", String, server_default=func.current_timestamp()),
        )

        self.step_heartbeats = Table(
            "step_heartbeats",
            self.metadata,
            Column("run_id", String, ForeignKey("runs.run_id", ondelete="CASCADE"), primary_key=True),
            Column("step_name", String, primary_key=True),
            Column("run_start", String, nullable=False),
            Column("last_heartbeat", Float, nullable=False),
            Column("metrics", Text),
        )

        self.artifacts = Table(
            "artifacts",
            self.metadata,
            Column("artifact_id", String, primary_key=True),
            Column("name", String),
            Column("type", String),
            Column("run_id", String, ForeignKey("runs.run_id")),
            Column("path", String),
            Column("metadata", Text),
            Column("project", String),
            Column("created_at", String, server_default=func.current_timestamp()),
        )

        self.metrics = Table(
            "metrics",
            self.metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("run_id", String, ForeignKey("runs.run_id")),
            Column("name", String),
            Column("value", Float),
            Column("step", Integer),
            Column("timestamp", String, default=func.current_timestamp(), server_default=func.current_timestamp()),
            Column("is_summary", Boolean, server_default=false()),
            Index("ix_metrics_run_origin", "is_summary", "run_id", "id"),
        )

        self.model_metrics = Table(
            "model_metrics",
            self.metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("project", String),
            Column("model_name", String),
            Column("run_id", String),
            Column("metric_name", String),
            Column("metric_value", Float),
            Column("environment", String),
            Column("tags", Text),
            Column("created_at", String, server_default=func.current_timestamp()),
        )

        self.model_metric_observations = Table(
            "model_metric_observations",
            self.metadata,
            Column("metric_id", Integer, ForeignKey("model_metrics.id", ondelete="CASCADE"), primary_key=True),
            Column("observation_id", String, nullable=False),
        )

        self.parameters = Table(
            "parameters",
            self.metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("run_id", String, ForeignKey("runs.run_id")),
            Column("name", String),
            Column("value", Text),
        )

        self.experiments = Table(
            "experiments",
            self.metadata,
            Column("experiment_id", String, primary_key=True),
            Column("name", String),
            Column("description", Text),
            Column("tags", Text),
            Column("project", String),
            Column("created_at", String, server_default=func.current_timestamp()),
        )

        self.experiment_runs = Table(
            "experiment_runs",
            self.metadata,
            Column(
                "experiment_id",
                String,
                ForeignKey("experiments.experiment_id"),
                primary_key=True,
            ),
            Column("run_id", String, ForeignKey("runs.run_id"), primary_key=True),
            Column("metrics", Text),
            Column("parameters", Text),
            Column("timestamp", String, server_default=func.current_timestamp()),
        )

        self.traces = Table(
            "traces",
            self.metadata,
            Column("event_id", String, primary_key=True),
            Column("trace_id", String),
            Column("parent_id", String),
            Column("event_type", String),
            Column("name", String),
            Column("inputs", Text),
            Column("outputs", Text),
            Column("start_time", Float),
            Column("end_time", Float),
            Column("duration", Float),
            Column("status", String),
            Column("error", Text),
            Column("metadata", Text),
            Column("prompt_tokens", Integer),
            Column("completion_tokens", Integer),
            Column("total_tokens", Integer),
            Column("cost", Float),
            Column("model", String),
            Column("project", String),
            Column("created_at", String, server_default=func.current_timestamp()),
        )

        self.pipeline_definitions = Table(
            "pipeline_definitions",
            self.metadata,
            Column("pipeline_name", String, primary_key=True),
            Column("definition", Text, nullable=False),
            Column("created_at", String, nullable=False),
            Column("updated_at", String, nullable=False),
        )

        # Projects table for proper project storage
        self.projects = Table(
            "projects",
            self.metadata,
            Column("name", String, primary_key=True),
            Column("description", Text),
            Column("tags", Text),  # JSON
            Column("created_at", String, server_default=func.current_timestamp()),
            Column("updated_at", String),
        )

        # Model registry table for versioned model management
        self.model_versions = Table(
            "model_versions",
            self.metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("name", String, nullable=False),
            Column("version", String, nullable=False),
            Column("stage", String, nullable=False),  # development, staging, production, archived
            Column("framework", String, nullable=False),
            Column("model_path", String, nullable=False),
            Column("metrics", Text),  # JSON
            Column("tags", Text),  # JSON
            Column("schema", Text),  # JSON - model input/output schema
            Column("description", Text),
            Column("author", String),
            Column("parent_version", String),
            Column("created_at", String, server_default=func.current_timestamp()),
            Column("updated_at", String),
        )

        # Pipeline templates for reusable pipeline configurations
        self.pipeline_templates = Table(
            "pipeline_templates",
            self.metadata,
            Column("template_id", String, primary_key=True),
            Column("name", String, nullable=False),
            Column("description", Text),
            Column("definition", Text, nullable=False),  # JSON pipeline config
            Column("tags", Text),  # JSON
            Column("author", String),
            Column("category", String),  # e.g., "training", "inference", "data-processing"
            Column("is_public", Integer, default=0),  # 0=private, 1=public
            Column("created_at", String, server_default=func.current_timestamp()),
            Column("updated_at", String),
        )

        from flowyml.storage.legacy_schema import needs_legacy_upgrade, schema_transaction, upgrade_legacy_tables

        if needs_legacy_upgrade(inspect(self.engine)):
            with schema_transaction(self.engine) as conn:
                upgrade_legacy_tables(conn)

        # Create tables
        self.metadata.create_all(self.engine)

        # Handle migrations (add missing columns if tables existed)
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        """Add missing columns if needed."""
        inspector = inspect(self.engine)

        missing_origin = "is_summary" not in {col["name"] for col in inspector.get_columns("metrics")}
        with self.engine.connect() as conn:
            # SQL-only migrations leave pre-upgrade rows unclassified for the next store opening.
            pending_origin = (
                missing_origin
                or conn.execute(
                    select(self.metrics.c.id).where(self.metrics.c.is_summary.is_(None)).limit(1),
                ).first()
            )
        if pending_origin:
            with self.engine.begin() as conn:
                upgrade_metric_summaries(conn)

        # Check runs.project
        columns = [c["name"] for c in inspector.get_columns("runs")]
        if "project" not in columns:
            with self.engine.connect() as conn:
                conn.execute(text("ALTER TABLE runs ADD COLUMN project VARCHAR"))
                conn.commit()

        # Check artifacts.project
        columns = [c["name"] for c in inspector.get_columns("artifacts")]
        if "project" not in columns:
            with self.engine.connect() as conn:
                conn.execute(text("ALTER TABLE artifacts ADD COLUMN project VARCHAR"))
                conn.commit()

        # Check experiments.project
        columns = [c["name"] for c in inspector.get_columns("experiments")]
        if "project" not in columns:
            with self.engine.connect() as conn:
                conn.execute(text("ALTER TABLE experiments ADD COLUMN project VARCHAR"))
                conn.commit()

        # Check traces.project
        columns = [c["name"] for c in inspector.get_columns("traces")]
        if "project" not in columns:
            with self.engine.connect() as conn:
                conn.execute(text("ALTER TABLE traces ADD COLUMN project VARCHAR"))
                conn.commit()

    def _run_for_update(self, conn, run_id, *columns):
        """Serialize short run writes, including the first insert for a new ID."""
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("UPDATE runs SET status = status WHERE 1 = 0")
        elif conn.dialect.name == "postgresql":
            # Separate project schemas on the same server can hold independent copies of one ID.
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:key # 'runs'::regclass::oid::bigint)"),
                {"key": _run_lock_key("write", run_id)},
            )
        return conn.execute(
            select(self.runs.c.status, self.runs.c.start_time, *columns)
            .where(self.runs.c.run_id == run_id)
            .with_for_update(),
        ).first()

    def get_run_header(self, run_id: str) -> dict | None:
        """Read the fields a worker needs to find its owning attempt."""
        columns = self.runs.c
        query = select(columns.run_id, columns.project, columns.status, columns.start_time).where(
            columns.run_id == run_id,
        )
        with self.engine.connect() as conn:
            row = conn.execute(query).mappings().first()
            return dict(row) if row is not None else None

    def get_run_status(
        self,
        run_id: str,
        *,
        start_time: str | None = None,
        run_file_id: str | None = None,
    ) -> str | None:
        """Read control state only if the requested attempt still owns this ID."""
        columns = [self.runs.c.status]
        if run_file_id is not None:
            columns.append(self.runs.c.metadata)
        query = select(*columns).where(self.runs.c.run_id == run_id)
        if start_time is not None:
            query = query.where(self.runs.c.start_time == start_time)
        with self.engine.connect() as conn:
            row = conn.execute(query).first()
            if row is None or run_file_id is not None and json.loads(row.metadata).get("run_file_id") != run_file_id:
                return None
            return row.status or "unknown"

    @cached_property
    def _assignment_locks(self):
        # Assignment scans need a data connection from this store while the advisory lock is held.
        return create_engine(self.engine.url, poolclass=NullPool)

    @contextmanager
    def run_dispatch(self, purpose, run_ids):
        """Order concurrent project assignments and provider requests across server processes."""
        keys = sorted({_run_lock_key(purpose, run_id) for run_id in run_ids})
        if self.engine.dialect.name == "postgresql":
            engine = self._assignment_locks if purpose == "project" else self.engine
            with engine.begin() as conn:
                for key in keys:
                    if purpose == "project":
                        if not conn.scalar(select(func.pg_try_advisory_xact_lock(key))):
                            raise RunProjectConflictError(
                                "A concurrent request is assigning this run. Retry the request.",
                            )
                    else:
                        conn.execute(select(func.pg_advisory_xact_lock(key)))
                yield conn
        else:
            directory = self.db_path.resolve().parent if self.db_path and self.db_path.is_file() else Path(gettempdir())
            with ExitStack() as locks:
                for key in keys:
                    locks.enter_context(FileLock(directory / f".flowyml-{purpose}-{key}.lock"))
                yield None

    def request_stop(
        self,
        run_id: str,
        *,
        before_stop: Callable[[dict], None] | None = None,
        validate_attempt: Callable[[dict], None] | None = None,
    ) -> tuple[str, bool]:
        """Mark an active run as stopping once its optional provider request succeeds."""
        dispatch = self.run_dispatch("stop", (run_id,)) if before_stop else nullcontext(None)
        with dispatch as reserved:
            if before_stop:
                with nullcontext(reserved) if reserved is not None else self.engine.connect() as reader:
                    prior = reader.scalar(select(self.runs.c.metadata).where(self.runs.c.run_id == run_id))
                if prior is None:
                    raise KeyError(run_id)
                record = json.loads(prior)
                if validate_attempt:
                    validate_attempt(record)
                status = record.get("status") or "unknown"
                if status.lower() in TERMINAL_RUN_STATES | STOPPING_RUN_STATES:
                    return status, False
                before_stop(record)
            with nullcontext(reserved) if reserved is not None else self.engine.begin() as writer:
                row = self._run_for_update(writer, run_id, self.runs.c.metadata)
                if row is None:
                    raise KeyError(run_id)
                record = json.loads(row.metadata)
                if validate_attempt:
                    validate_attempt(record)
                status = row.status or "unknown"
                if status.lower() in TERMINAL_RUN_STATES | STOPPING_RUN_STATES:
                    return status, False
                record["status"] = "stopping"
                writer.execute(
                    update(self.runs)
                    .where(self.runs.c.run_id == run_id)
                    .values(
                        status="stopping",
                        metadata=json.dumps(record),
                    ),
                )
                return "stopping", True

    def check_run_project(self, run_id, project):
        """Check an explicitly requested ID before dispatching an SDK job."""
        from flowyml.storage.run_stores import run_project, store_project_name

        row = self.get_run_header(run_id)
        if row is not None:
            location = store_project_name(self)
            if run_project(row, location) != run_project({"project": project}, location):
                raise RunProjectConflictError(
                    f"Run {run_id!r} in this metadata store belongs to another project. Choose another run ID.",
                )

    def save_run(self, run_id: str, metadata: dict) -> None:
        """Save run metadata, preserving project ownership for identified SDK executions."""
        if metadata.get("run_file_id") and "project" in metadata:
            from flowyml.storage.run_stores import run_project, store_project_name

            location = store_project_name(self)
            self.save_project_run(run_id, metadata, project=run_project(metadata, location), store_project=location)
        else:
            self._write_run(run_id, metadata)

    def save_run_for_attempt(self, run_id: str, metadata: dict, *, matches=None, artifacts=()) -> bool:
        """Commit progress and any discovered assets while this attempt owns the run ID."""
        return self._write_run(run_id, metadata, match_attempt=True, matches=matches, artifacts=artifacts)

    def save_project_run(self, run_id, metadata, *, project, store_project, match_attempt=False):
        """Apply an API write only while the project owns this primary key."""
        return self._write_run(
            run_id,
            metadata,
            match_attempt=match_attempt,
            project_guard=(project, store_project),
        )

    def _write_run(
        self,
        run_id: str,
        metadata: dict,
        *,
        match_attempt: bool = False,
        matches=None,
        artifacts=(),
        project_guard=None,
    ) -> bool:
        with self.engine.connect() as conn:
            token = metadata.get("run_file_id")
            existing = self._run_for_update(conn, run_id, self.runs.c.metadata, self.runs.c.project)
            previous = json.loads(existing.metadata) if existing else {}
            start_time = metadata.get("start_time")
            if project_guard is not None and existing:
                project, store_project = project_guard
                owner = existing.project if existing.project is not None else store_project
                if (owner or "") != (project or ""):
                    moved_worker = (
                        match_attempt
                        and token
                        and start_time
                        and (project or "") in previous.get("_previous_run_projects", ())
                    )
                    if not moved_worker:
                        raise RunProjectConflictError(
                            f"Run {run_id!r} in this metadata store belongs to another project",
                        )
            if match_attempt:
                if existing is None:
                    return False
                current = matches(previous) if matches else existing.start_time == start_time
                if not current or (token and token != previous.get("run_file_id")):
                    return False
            new_attempt = existing and (
                (start_time and existing.start_time != start_time)
                or (token and previous.get("run_file_id") and token != previous["run_file_id"])
            )
            if new_attempt:
                conn.execute(delete(self.step_heartbeats).where(self.step_heartbeats.c.run_id == run_id))

            # Ensure run_id is included in metadata for consistency
            metadata_with_id = {**metadata, "run_id": run_id}
            metadata_with_id.pop("_previous_run_projects", None)
            if existing and not new_attempt and "_previous_run_projects" in previous:
                metadata_with_id["project"] = existing.project
                metadata_with_id["_previous_run_projects"] = previous["_previous_run_projects"]
            status = metadata.get("status")
            if (
                existing
                and not new_attempt
                and (existing.status or "").lower() in STOPPING_RUN_STATES
                and (status or "").lower() not in TERMINAL_RUN_STATES
            ):
                metadata_with_id["status"] = status = "stopping"

            values = {
                "run_id": run_id,
                "pipeline_name": metadata.get("pipeline_name"),
                "status": status,
                "start_time": start_time,
                "end_time": metadata.get("end_time"),
                "duration": metadata.get("duration"),
                "metadata": json.dumps(metadata_with_id),
                "project": metadata_with_id.get("project"),
            }

            if existing:
                conn.execute(
                    update(self.runs).where(self.runs.c.run_id == run_id).values(**values),
                )
            else:
                conn.execute(insert(self.runs).values(**values))

            # Save parameters
            if "parameters" in metadata:
                conn.execute(delete(self.parameters).where(self.parameters.c.run_id == run_id))
                if metadata["parameters"]:
                    conn.execute(
                        insert(self.parameters),
                        [
                            {"run_id": run_id, "name": k, "value": json.dumps(v)}
                            for k, v in metadata["parameters"].items()
                        ],
                    )

            if "metrics" in metadata:
                self._save_summary_metrics(conn, run_id, metadata["metrics"] or {})

            for record in artifacts:
                self._write_artifact(conn, record["artifact_id"], record)
            conn.commit()
            return True

    def record_step_heartbeat(
        self,
        run_id: str,
        step_name: str,
        metrics: dict | None,
        run_start_time: str | None = None,
        *,
        run_file_id: str | None = None,
    ) -> str | None:
        """Save the latest sample for this attempt and return its worker instruction."""
        table = self.step_heartbeats
        with self.engine.begin() as conn:
            columns = (self.runs.c.metadata,) if run_file_id is not None else ()
            row = self._run_for_update(conn, run_id, *columns)
            if row is None:
                return None
            if run_file_id is not None and json.loads(row.metadata).get("run_file_id") != run_file_id:
                return "stop"
            state = (row.status or "").lower()
            if (
                run_start_time is not None
                and run_start_time != row.start_time
                or state in STOPPING_RUN_STATES
                or state in {"stopped", "cancelled", "canceled"}
            ):
                return "stop"
            if state not in TERMINAL_RUN_STATES:
                values = {"last_heartbeat": time.time(), "run_start": row.start_time or ""}
                if metrics is not None:
                    values["metrics"] = json.dumps(metrics)
                saved = conn.execute(
                    update(table).where(table.c.run_id == run_id, table.c.step_name == step_name).values(**values),
                )
                if not saved.rowcount:
                    conn.execute(insert(table).values(run_id=run_id, step_name=step_name, **values))
        return "continue"

    def get_step_heartbeats(self, run_id: str, start_time: str | None) -> dict:
        table = self.step_heartbeats
        query = select(table).where(table.c.run_id == run_id, table.c.run_start == (start_time or ""))
        with self.engine.connect() as conn:
            return {
                row.step_name: (row.last_heartbeat, json.loads(row.metrics) if row.metrics else {})
                for row in conn.execute(query)
            }

    def _save_summary_metrics(self, conn, run_id, metrics) -> None:
        """Replace only the run summary. Each worker observation has its own row."""
        columns = self.metrics.c
        desired = {name: float(value) for name, value in metrics.items() if value is not None}
        saved = conn.execute(
            select(columns.id, columns.name, columns.value).where(
                columns.run_id == run_id,
                columns.is_summary.is_(True),
            ),
        ).all()
        removed = []
        changed = []
        for row in saved:
            if row.name not in desired:
                removed.append(row.id)
                continue
            value = desired.pop(row.name)
            if row.value != value:
                changed.append({"metric_id": row.id, "new_value": value})
        if removed:
            conn.execute(
                delete(self.metrics).where(columns.id == bindparam("metric_id")),
                [{"metric_id": i} for i in removed],
            )
        if changed:
            conn.execute(
                update(self.metrics)
                .where(columns.id == bindparam("metric_id"))
                .values(value=bindparam("new_value"), timestamp=func.current_timestamp()),
                changed,
            )
        if desired:
            conn.execute(
                insert(self.metrics),
                [{"run_id": run_id, "name": k, "value": v, "step": 0, "is_summary": True} for k, v in desired.items()],
            )

    def load_run(self, run_id: str) -> dict | None:
        """Load run metadata."""
        with self.engine.connect() as conn:
            stmt = select(self.runs.c.metadata).where(self.runs.c.run_id == run_id)
            row = conn.execute(stmt).fetchone()
            if row:
                data = json.loads(row[0])
                # Ensure run_id is always included in the returned dict
                data["run_id"] = run_id
                return data
            return None

    def update_run_project(
        self,
        run_id: str,
        project_name: str,
        *,
        connection=None,
        source_project=None,
        store_project=None,
        previous=None,
    ) -> None:
        """Reassign this attempt while retaining the identities used by active workers."""
        with nullcontext(connection) if connection is not None else self.engine.begin() as conn:
            row = self._run_for_update(conn, run_id, self.runs.c.project, self.runs.c.metadata)
            if row is None:
                raise KeyError(run_id)
            record = json.loads(row.metadata)
            owner = row.project if row.project is not None else store_project
            if previous is not None and (
                (owner or None) != source_project
                or row.start_time != previous.get("start_time")
                or record.get("run_file_id") != previous.get("run_file_id")
            ):
                raise RunProjectConflictError(f"Run {run_id!r} changed during project assignment")
            if (owner or "") == project_name:
                return
            history = record.setdefault("_previous_run_projects", [])
            if (owner or "") not in history:
                history.append(owner or "")
            record["project"] = project_name
            conn.execute(
                update(self.runs)
                .where(self.runs.c.run_id == run_id)
                .values(
                    metadata=json.dumps(record),
                    project=project_name,
                ),
            )

    def update_artifact_project(self, artifact_id: str, project_name: str) -> None:
        """Assign an artifact to a project in both metadata representations."""
        self._assign_project(self.artifacts, self.artifacts.c.artifact_id == artifact_id, project_name)

    def _assign_project(self, table, condition, project_name):
        with self.engine.begin() as conn:
            conn.execute(update(table).where(condition).values(project=project_name))
            raw = conn.execute(select(table.c.metadata).where(condition)).scalar_one_or_none()
            if raw is not None:
                metadata = json.loads(raw)
                metadata["project"] = project_name
                conn.execute(update(table).where(condition).values(metadata=json.dumps(metadata)))

    def list_runs(self, limit: int | None = None) -> list[dict]:
        """List all runs."""
        with self.engine.connect() as conn:
            stmt = select(self.runs.c.run_id, self.runs.c.metadata).order_by(
                self.runs.c.created_at.desc(),
            )
            if limit:
                stmt = stmt.limit(limit)

            rows = conn.execute(stmt).fetchall()
            runs = []
            for row in rows:
                data = json.loads(row[1])
                # Ensure run_id is always included in the returned dict
                data["run_id"] = row[0]
                runs.append(data)
            return runs

    def iter_run_summaries(self):
        """Read history columns without loading step source code or artifact metadata."""
        columns = self.runs.c
        query = select(
            columns.run_id,
            columns.pipeline_name,
            columns.project,
            columns.status,
            func.coalesce(func.nullif(columns.start_time, ""), columns.created_at).label("start_time"),
        )
        with self.engine.connect() as conn:
            for row in conn.execute(query).mappings():
                yield dict(row)

    def list_pipelines(self, project: str = None) -> list[str]:
        """List all unique pipeline names."""
        with self.engine.connect() as conn:
            stmt = select(self.runs.c.pipeline_name).distinct().order_by(self.runs.c.pipeline_name)
            if project:
                stmt = stmt.where(self.runs.c.project == project)

            rows = conn.execute(stmt).fetchall()
            return [row[0] for row in rows if row[0]]

    def save_artifact(self, artifact_id: str, metadata: dict) -> None:
        """Save artifact metadata."""
        with self.engine.begin() as conn:
            self._write_artifact(conn, artifact_id, metadata)

    def _write_artifact(self, conn, artifact_id: str, metadata: dict) -> None:
        stmt = select(self.artifacts).where(self.artifacts.c.artifact_id == artifact_id)
        existing = conn.execute(stmt).fetchone()

        values = {
            "artifact_id": artifact_id,
            "name": metadata.get("name"),
            "type": metadata.get("type"),
            "run_id": metadata.get("run_id"),
            "path": metadata.get("path"),
            "metadata": json.dumps(metadata),
            "project": metadata.get("project"),
        }

        if existing:
            conn.execute(
                update(self.artifacts).where(self.artifacts.c.artifact_id == artifact_id).values(**values),
            )
        else:
            conn.execute(insert(self.artifacts).values(**values))

    def load_artifact(self, artifact_id: str) -> dict | None:
        """Load artifact metadata.

        ``artifact_id`` is always present in the result. It lives in its own
        column, and callers that wrote metadata without repeating it there
        (anything created through ``POST /api/assets/``, for example) would
        otherwise get back a record the UI cannot address, since download and
        content URLs are built from that field.
        """
        with self.engine.connect() as conn:
            stmt = select(self.artifacts.c.metadata).where(
                self.artifacts.c.artifact_id == artifact_id,
            )
            row = conn.execute(stmt).fetchone()
            if row:
                data = json.loads(row[0])
                data.setdefault("artifact_id", artifact_id)
                return data
            return None

    def delete_artifact(self, artifact_id: str) -> None:
        """Delete artifact metadata."""
        with self.engine.connect() as conn:
            conn.execute(delete(self.artifacts).where(self.artifacts.c.artifact_id == artifact_id))
            conn.commit()

    def delete_artifact_revision(self, conn, asset, *, store_project):
        """Check the selected payload and effective owner before deleting a dashboard copy."""
        from flowyml.storage.run_stores import run_project

        producer = self._run_for_update(conn, asset.get("run_id"), self.runs.c.project)
        inherited = (
            run_project(producer._mapping, store_project) if producer else asset.get("run_project", store_project)
        )
        c = self.artifacts.c
        by_id = c.artifact_id == asset["artifact_id"]
        row = conn.execute(select(c.run_id, c.project, c.path).where(by_id).with_for_update()).mappings().first()
        if (
            row is None
            or row["run_id"] != asset.get("run_id")
            or row["path"] != asset.get("path")
            or run_project(row, inherited) != asset["project"]
        ):
            return False
        conn.execute(delete(self.artifacts).where(by_id))
        return True

    def list_assets(self, limit: int | None = None, **filters) -> list[dict]:
        """List assets with optional filters.

        Each result carries its ``artifact_id``, projected from the column
        rather than trusted to be duplicated inside the metadata JSON - the
        same treatment :meth:`query` gives ``run_id``.
        """
        with self.engine.connect() as conn:
            stmt = select(self.artifacts.c.artifact_id, self.artifacts.c.metadata)

            for key, value in filters.items():
                if value is not None and hasattr(self.artifacts.c, key):
                    stmt = stmt.where(getattr(self.artifacts.c, key) == value)

            stmt = stmt.order_by(self.artifacts.c.created_at.desc())

            if limit:
                stmt = stmt.limit(limit)

            assets = []
            for artifact_id, raw_metadata in conn.execute(stmt).fetchall():
                data = json.loads(raw_metadata)
                data.setdefault("artifact_id", artifact_id)
                assets.append(data)
            return assets

    def query(self, **filters) -> list[dict]:
        """Query runs with filters."""
        with self.engine.connect() as conn:
            stmt = select(self.runs.c.run_id, self.runs.c.metadata)

            for key, value in filters.items():
                if hasattr(self.runs.c, key):
                    stmt = stmt.where(getattr(self.runs.c, key) == value)

            stmt = stmt.order_by(self.runs.c.created_at.desc())
            rows = conn.execute(stmt).fetchall()
            runs = []
            for row in rows:
                data = json.loads(row[1])
                # Ensure run_id is always included in the returned dict
                data["run_id"] = row[0]
                runs.append(data)
            return runs

    def save_worker_output(
        self,
        run_id,
        *,
        project,
        store_project,
        start_time=None,
        run_file_id=None,
        metric=None,
        artifact=None,
        require_existing=False,
    ):
        """Publish a worker output only while this transaction still owns its producer."""
        from flowyml.storage.run_stores import run_project

        with self.engine.begin() as conn:
            columns = [self.runs.c.project]
            if run_file_id is not None:
                columns.append(self.runs.c.metadata)
            row = self._run_for_update(conn, run_id, *columns)
            if row is None or run_project(row._mapping, store_project) != project:
                return False
            if start_time is not None and row.start_time != start_time:
                return False
            if run_file_id is not None and json.loads(row.metadata).get("run_file_id") != run_file_id:
                return False
            if artifact is not None:
                key, metadata = artifact
                c = self.artifacts.c
                previous = conn.execute(select(c.run_id, c.project).where(c.artifact_id == key)).mappings().first()
                if require_existing and previous is None:
                    return False
                if previous is not None and (previous["run_id"] != run_id or run_project(previous, project) != project):
                    return False
                self._write_artifact(conn, key, metadata)
            else:
                conn.execute(insert(self.metrics).values(run_id=run_id, **metric))
        return True

    def save_metric(self, run_id: str, name: str, value: float, step: int = 0) -> None:
        """Save a single metric value."""
        with self.engine.connect() as conn:
            conn.execute(
                insert(self.metrics).values(
                    run_id=run_id,
                    name=name,
                    value=value,
                    step=step,
                ),
            )
            conn.commit()

    def get_metrics(self, run_id: str, name: str | None = None, *, include_summary: bool = True) -> list[dict]:
        """Get metrics by step, with run summaries first among step-zero observations."""
        with self.engine.connect() as conn:
            stmt = select(
                self.metrics.c.name,
                self.metrics.c.value,
                self.metrics.c.step,
                self.metrics.c.timestamp,
            ).where(self.metrics.c.run_id == run_id)

            if name:
                stmt = stmt.where(self.metrics.c.name == name)

            if not include_summary:
                stmt = stmt.where(self.metrics.c.is_summary.is_(False))
            stmt = stmt.order_by(self.metrics.c.step, self.metrics.c.is_summary.desc(), self.metrics.c.id)
            rows = conn.execute(stmt).fetchall()

            return [{"name": row[0], "value": row[1], "step": row[2], "timestamp": str(row[3])} for row in rows]

    def log_model_metrics(
        self,
        project: str,
        model_name: str,
        metrics: dict[str, float],
        run_id: str | None = None,
        environment: str | None = None,
        tags: dict | None = None,
        *,
        observation_id: str | None = None,
    ) -> None:
        """Log production model metrics."""
        if not metrics:
            return

        observation_id = observation_id or uuid4().hex
        with self.engine.begin() as conn:
            tags_json = json.dumps(tags or {})

            values_list = []
            for metric_name, value in metrics.items():
                try:
                    metric_value = float(value)
                    values_list.append(
                        {
                            "project": project,
                            "model_name": model_name,
                            "run_id": run_id,
                            "metric_name": metric_name,
                            "metric_value": metric_value,
                            "environment": environment,
                            "tags": tags_json,
                        },
                    )
                except (TypeError, ValueError):
                    continue

            if values_list:
                stmt = insert(self.model_metrics)
                if self.engine.dialect.insert_executemany_returning:
                    ids = conn.execute(stmt.returning(self.model_metrics.c.id), values_list).scalars().all()
                else:
                    ids = [conn.execute(stmt, row).inserted_primary_key[0] for row in values_list]
                conn.execute(
                    insert(self.model_metric_observations),
                    [{"metric_id": mid, "observation_id": observation_id} for mid in ids],
                )

    def list_model_metrics(
        self,
        project: str | None = None,
        model_name: str | None = None,
        limit: int | None = 100,
        *,
        include_observation_id: bool = False,
    ) -> list[dict]:
        """List logged model metrics."""
        with self.engine.connect() as conn:
            stmt = select(
                self.model_metrics.c.project,
                self.model_metrics.c.model_name,
                self.model_metrics.c.run_id,
                self.model_metrics.c.metric_name,
                self.model_metrics.c.metric_value,
                self.model_metrics.c.environment,
                self.model_metrics.c.tags,
                self.model_metrics.c.created_at,
            )

            if include_observation_id:
                observations = self.model_metric_observations
                stmt = stmt.add_columns(observations.c.observation_id).outerjoin(
                    observations,
                    self.model_metrics.c.id == observations.c.metric_id,
                )
            if project:
                stmt = stmt.where(self.model_metrics.c.project == project)
            if model_name:
                stmt = stmt.where(self.model_metrics.c.model_name == model_name)

            stmt = stmt.order_by(self.model_metrics.c.created_at.desc()).limit(limit)
            rows = conn.execute(stmt).fetchall()

            results = []
            for row in rows:
                results.append(
                    {
                        "project": row[0],
                        "model_name": row[1],
                        "run_id": row[2],
                        "metric_name": row[3],
                        "metric_value": row[4],
                        "environment": row[5],
                        "tags": json.loads(row[6]) if row[6] else {},
                        "created_at": str(row[7]),
                        **({"observation_id": row[8]} if include_observation_id else {}),
                    },
                )
            return results

    def save_experiment(
        self,
        experiment_id: str,
        name: str,
        description: str = "",
        tags: dict = None,
        project: str | None = None,
    ) -> None:
        """Save experiment metadata."""
        with self.engine.connect() as conn:
            stmt = select(self.experiments).where(self.experiments.c.experiment_id == experiment_id)
            existing = conn.execute(stmt).fetchone()

            values = {
                "experiment_id": experiment_id,
                "name": name,
                "description": description,
                "tags": json.dumps(tags or {}),
            }

            if project is not None:
                values["project"] = project

            if existing:
                conn.execute(
                    update(self.experiments).where(self.experiments.c.experiment_id == experiment_id).values(**values),
                )
            else:
                conn.execute(insert(self.experiments).values(**values))

            conn.commit()

    def log_experiment_run(
        self,
        experiment_id: str,
        run_id: str,
        metrics: dict = None,
        parameters: dict = None,
    ) -> None:
        """Log a run to an experiment."""
        with self.engine.connect() as conn:
            # Check if exists (composite primary key)
            stmt = select(self.experiment_runs).where(
                (self.experiment_runs.c.experiment_id == experiment_id) & (self.experiment_runs.c.run_id == run_id),
            )
            existing = conn.execute(stmt).fetchone()

            values = {
                "experiment_id": experiment_id,
                "run_id": run_id,
                "metrics": json.dumps(metrics or {}),
                "parameters": json.dumps(parameters or {}),
            }

            if existing:
                conn.execute(
                    update(self.experiment_runs)
                    .where(
                        (self.experiment_runs.c.experiment_id == experiment_id)
                        & (self.experiment_runs.c.run_id == run_id),
                    )
                    .values(**values),
                )
            else:
                conn.execute(insert(self.experiment_runs).values(**values))

            conn.commit()

    def list_experiments(self) -> list[dict]:
        """List all experiments."""
        with self.engine.connect() as conn:
            stmt = select(
                self.experiments.c.experiment_id,
                self.experiments.c.name,
                self.experiments.c.description,
                self.experiments.c.tags,
                self.experiments.c.created_at,
                self.experiments.c.project,
            ).order_by(self.experiments.c.created_at.desc())

            rows = conn.execute(stmt).fetchall()

            experiments = []
            for row in rows:
                # Count runs
                count_stmt = (
                    select(func.count())
                    .select_from(self.experiment_runs)
                    .where(
                        self.experiment_runs.c.experiment_id == row[0],
                    )
                )
                run_count = conn.execute(count_stmt).scalar()

                experiments.append(
                    {
                        "experiment_id": row[0],
                        "name": row[1],
                        "description": row[2],
                        "tags": json.loads(row[3]),
                        "created_at": str(row[4]),
                        "project": row[5],
                        "run_count": run_count,
                    },
                )
            return experiments

    def list_experiment_runs(self, experiment_id: str) -> list[dict]:
        """List all runs in an experiment."""
        with self.engine.connect() as conn:
            stmt = (
                select(
                    self.experiment_runs.c.run_id,
                    self.experiment_runs.c.metrics,
                    self.experiment_runs.c.parameters,
                    self.experiment_runs.c.timestamp,
                )
                .where(
                    self.experiment_runs.c.experiment_id == experiment_id,
                )
                .order_by(self.experiment_runs.c.timestamp.desc())
            )

            rows = conn.execute(stmt).fetchall()
            return [
                {
                    "run_id": row[0],
                    "metrics": json.loads(row[1]) if row[1] else {},
                    "parameters": json.loads(row[2]) if row[2] else {},
                    "created_at": str(row[3]),
                }
                for row in rows
            ]

    def update_experiment_project(self, experiment_name: str, project_name: str) -> None:
        """Update the project for an experiment."""
        with self.engine.connect() as conn:
            conn.execute(
                update(self.experiments).where(self.experiments.c.name == experiment_name).values(project=project_name),
            )
            conn.commit()

    def get_experiment(self, experiment_id: str) -> dict | None:
        """Get experiment details."""
        with self.engine.connect() as conn:
            stmt = select(
                self.experiments.c.experiment_id,
                self.experiments.c.name,
                self.experiments.c.description,
                self.experiments.c.tags,
                self.experiments.c.created_at,
                self.experiments.c.project,
            ).where(self.experiments.c.experiment_id == experiment_id)

            row = conn.execute(stmt).fetchone()
            if not row:
                return None

            return {
                "experiment_id": row[0],
                "name": row[1],
                "description": row[2],
                "tags": json.loads(row[3]),
                "created_at": str(row[4]),
                "project": row[5],
            }

    def save_trace_event(self, event: dict) -> None:
        """Save a trace event."""
        with self.engine.connect() as conn:
            stmt = select(self.traces).where(self.traces.c.event_id == event["event_id"])
            existing = conn.execute(stmt).fetchone()

            values = {
                "event_id": event["event_id"],
                "trace_id": event.get("trace_id"),
                "parent_id": event.get("parent_id"),
                "event_type": event.get("event_type"),
                "name": event.get("name"),
                "inputs": json.dumps(event.get("inputs")),
                "outputs": json.dumps(event.get("outputs")),
                "start_time": event.get("start_time"),
                "end_time": event.get("end_time"),
                "duration": event.get("duration"),
                "status": event.get("status"),
                "error": json.dumps(event.get("error")),
                "metadata": json.dumps(event.get("metadata")),
                "prompt_tokens": event.get("prompt_tokens"),
                "completion_tokens": event.get("completion_tokens"),
                "total_tokens": event.get("total_tokens"),
                "cost": event.get("cost"),
                "model": event.get("model"),
                "project": event.get("project"),
            }

            if existing:
                conn.execute(
                    update(self.traces).where(self.traces.c.event_id == event["event_id"]).values(**values),
                )
            else:
                conn.execute(insert(self.traces).values(**values))

            conn.commit()

    def save_pipeline_definition(self, pipeline_name: str, definition: dict) -> None:
        """Save pipeline definition."""
        now = datetime.now(UTC).isoformat()
        with self.engine.connect() as conn:
            stmt = select(self.pipeline_definitions).where(
                self.pipeline_definitions.c.pipeline_name == pipeline_name,
            )
            existing = conn.execute(stmt).fetchone()

            values = {
                "pipeline_name": pipeline_name,
                "definition": json.dumps(definition),
                "updated_at": now,
            }

            if existing:
                conn.execute(
                    update(self.pipeline_definitions)
                    .where(self.pipeline_definitions.c.pipeline_name == pipeline_name)
                    .values(**values),
                )
            else:
                values["created_at"] = now
                conn.execute(insert(self.pipeline_definitions).values(**values))

            conn.commit()

    def get_trace(self, trace_id: str) -> list[dict]:
        """Get all events for a trace."""
        with self.engine.connect() as conn:
            stmt = select(self.traces).where(self.traces.c.trace_id == trace_id).order_by(self.traces.c.start_time)
            rows = conn.execute(stmt).fetchall()

            events = []
            for row in rows:
                event = {
                    "event_id": row.event_id,
                    "trace_id": row.trace_id,
                    "parent_id": row.parent_id,
                    "event_type": row.event_type,
                    "name": row.name,
                    "inputs": json.loads(row.inputs) if row.inputs else {},
                    "outputs": json.loads(row.outputs) if row.outputs else {},
                    "start_time": row.start_time,
                    "end_time": row.end_time,
                    "duration": row.duration,
                    "status": row.status,
                    "error": json.loads(row.error) if row.error else None,
                    "metadata": json.loads(row.metadata) if row.metadata else {},
                    "prompt_tokens": row.prompt_tokens,
                    "completion_tokens": row.completion_tokens,
                    "total_tokens": row.total_tokens,
                    "cost": row.cost,
                    "model": row.model,
                    "project": row.project,
                }
                events.append(event)
            return events

    def list_traces(
        self,
        limit: int = 50,
        trace_id: str | None = None,
        event_type: str | None = None,
        project: str | None = None,
    ) -> list[dict]:
        """List traces with optional filters."""
        with self.engine.connect() as conn:
            stmt = select(self.traces)

            if trace_id:
                stmt = stmt.where(self.traces.c.trace_id == trace_id)
            if event_type:
                stmt = stmt.where(self.traces.c.event_type == event_type)
            if project:
                stmt = stmt.where(self.traces.c.project == project)

            stmt = stmt.order_by(self.traces.c.start_time.desc()).limit(limit)
            rows = conn.execute(stmt).fetchall()

            traces = []
            for row in rows:
                trace = {
                    "event_id": row.event_id,
                    "trace_id": row.trace_id,
                    "parent_id": row.parent_id,
                    "event_type": row.event_type,
                    "name": row.name,
                    "inputs": json.loads(row.inputs) if row.inputs else {},
                    "outputs": json.loads(row.outputs) if row.outputs else {},
                    "start_time": row.start_time,
                    "end_time": row.end_time,
                    "duration": row.duration,
                    "status": row.status,
                    "error": json.loads(row.error) if row.error else None,
                    "metadata": json.loads(row.metadata) if row.metadata else {},
                    "prompt_tokens": row.prompt_tokens,
                    "completion_tokens": row.completion_tokens,
                    "total_tokens": row.total_tokens,
                    "cost": row.cost,
                    "model": row.model,
                    "project": row.project,
                    "created_at": row.created_at,
                }
                traces.append(trace)
            return traces

    def get_pipeline_definition(self, pipeline_name: str) -> dict | None:
        """Get pipeline definition."""
        with self.engine.connect() as conn:
            stmt = select(self.pipeline_definitions.c.definition).where(
                self.pipeline_definitions.c.pipeline_name == pipeline_name,
            )
            row = conn.execute(stmt).fetchone()
            if row:
                return json.loads(row[0])
            return None

    def get_orchestrator_metrics(self, days: int = 30) -> dict:
        """Get orchestrator-level performance metrics for the last N days."""
        from datetime import datetime, timedelta

        cutoff = (datetime.now() - timedelta(days=days)).isoformat()

        with self.engine.connect() as conn:
            # Total runs
            total_runs = conn.execute(
                select(func.count()).select_from(self.runs).where(self.runs.c.created_at >= cutoff),
            ).scalar()

            # Status distribution
            status_stmt = (
                select(
                    self.runs.c.status,
                    func.count(),
                )
                .where(self.runs.c.created_at >= cutoff)
                .group_by(self.runs.c.status)
            )
            status_rows = conn.execute(status_stmt).fetchall()
            status_counts = {row[0]: row[1] for row in status_rows if row[0]}

            # Average duration
            avg_duration = (
                conn.execute(
                    select(func.avg(self.runs.c.duration)).where(
                        (self.runs.c.created_at >= cutoff) & (self.runs.c.duration.isnot(None)),
                    ),
                ).scalar()
                or 0
            )

            completed = status_counts.get("completed", 0)
            success_rate = completed / total_runs if total_runs > 0 else 0

            return {
                "total_runs": total_runs,
                "success_rate": success_rate,
                "avg_duration_seconds": avg_duration,
                "status_distribution": status_counts,
                "period_days": days,
            }

    def get_cache_metrics(self, days: int = 30) -> dict:
        """Get cache performance metrics for the last N days."""
        from datetime import datetime, timedelta

        cutoff = (datetime.now() - timedelta(days=days)).isoformat()

        with self.engine.connect() as conn:
            stmt = select(self.runs.c.metadata).where(self.runs.c.created_at >= cutoff)
            rows = conn.execute(stmt).fetchall()

            total_steps, cached_steps = 0, 0
            for row in rows:
                if not row[0]:
                    continue
                try:
                    metadata = json.loads(row[0])
                    for step_data in metadata.get("steps", {}).values():
                        total_steps += 1
                        if step_data.get("cached"):
                            cached_steps += 1
                except Exception:
                    continue

            cache_hit_rate = cached_steps / total_steps if total_steps > 0 else 0

            return {
                "total_steps": total_steps,
                "cached_steps": cached_steps,
                "cache_hit_rate": cache_hit_rate,
                "period_days": days,
            }

    def get_statistics(self, project: str | None = None) -> dict:
        """Get global statistics."""
        with self.engine.connect() as conn:
            # 1. Total runs
            runs_stmt = select(func.count()).select_from(self.runs)
            if project:
                runs_stmt = runs_stmt.where(self.runs.c.project == project)
            total_runs = conn.execute(runs_stmt).scalar() or 0

            # 2. Total pipelines (unique names)
            pipelines_stmt = select(func.count(func.distinct(self.runs.c.pipeline_name)))
            if project:
                pipelines_stmt = pipelines_stmt.where(self.runs.c.project == project)
            total_pipelines = conn.execute(pipelines_stmt).scalar() or 0

            # 3. Total artifacts
            artifacts_stmt = select(func.count()).select_from(self.artifacts)
            if project:
                artifacts_stmt = artifacts_stmt.where(self.artifacts.c.project == project)
            total_artifacts = conn.execute(artifacts_stmt).scalar() or 0

            # 4. Total experiments
            experiments_stmt = select(func.count()).select_from(self.experiments)
            if project:
                experiments_stmt = experiments_stmt.where(self.experiments.c.project == project)
            total_experiments = conn.execute(experiments_stmt).scalar() or 0

            # 5. Total models
            models_stmt = select(func.count(func.distinct(self.model_metrics.c.model_name)))
            if project:
                models_stmt = models_stmt.where(self.model_metrics.c.project == project)
            total_models = conn.execute(models_stmt).scalar() or 0

            # 6. Status counts (completed vs failed)
            status_stmt = select(self.runs.c.status, func.count()).group_by(self.runs.c.status)
            if project:
                status_stmt = status_stmt.where(self.runs.c.project == project)

            status_rows = conn.execute(status_stmt).fetchall()
            status_map = {row[0]: row[1] for row in status_rows if row[0]}

            completed_runs = status_map.get("completed", 0)
            failed_runs = status_map.get("failed", 0)

            # 7. Avg duration (only completed runs)
            dur_stmt = select(func.avg(self.runs.c.duration)).where(
                self.runs.c.status == "completed",
            )
            if project:
                dur_stmt = dur_stmt.where(self.runs.c.project == project)

            avg_duration = conn.execute(dur_stmt).scalar() or 0.0

            return {
                # Frontend-friendly keys
                "pipelines": total_pipelines,
                "runs": total_runs,
                "artifacts": total_artifacts,
                "completed_runs": completed_runs,
                "failed_runs": failed_runs,
                "avg_duration": avg_duration,
                # Backward compatibility
                "total_runs": total_runs,
                "total_pipelines": total_pipelines,
                "total_experiments": total_experiments,
                "total_models": total_models,
            }

    # ==================== Project CRUD ====================

    def save_project(self, name: str, description: str = "", tags: dict = None) -> None:
        """Save or update a project."""
        now = datetime.now(UTC).isoformat()
        with self.engine.connect() as conn:
            stmt = select(self.projects).where(self.projects.c.name == name)
            existing = conn.execute(stmt).fetchone()

            values = {
                "name": name,
                "description": description,
                "tags": json.dumps(tags or {}),
                "updated_at": now,
            }

            if existing:
                conn.execute(
                    update(self.projects).where(self.projects.c.name == name).values(**values),
                )
            else:
                values["created_at"] = now
                conn.execute(insert(self.projects).values(**values))

            conn.commit()

    def get_project(self, name: str) -> dict | None:
        """Get a project by name."""
        with self.engine.connect() as conn:
            stmt = select(self.projects).where(self.projects.c.name == name)
            row = conn.execute(stmt).fetchone()
            if row:
                return {
                    "name": row.name,
                    "description": row.description,
                    "tags": json.loads(row.tags) if row.tags else {},
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }
            return None

    def list_projects(self) -> list[dict]:
        """List all projects."""
        with self.engine.connect() as conn:
            stmt = select(self.projects).order_by(self.projects.c.created_at.desc())
            rows = conn.execute(stmt).fetchall()
            return [
                {
                    "name": row.name,
                    "description": row.description,
                    "tags": json.loads(row.tags) if row.tags else {},
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }
                for row in rows
            ]

    def delete_project(self, name: str) -> None:
        """Delete a project."""
        with self.engine.connect() as conn:
            conn.execute(delete(self.projects).where(self.projects.c.name == name))
            conn.commit()

    # ========== Model Registry Methods ==========

    def save_model_version(
        self,
        name: str,
        version: str,
        stage: str,
        framework: str,
        model_path: str,
        metrics: dict | None = None,
        tags: dict | None = None,
        schema: dict | None = None,
        description: str = "",
        author: str | None = None,
        parent_version: str | None = None,
    ) -> int:
        """Save a model version to the registry.

        Returns:
            The ID of the saved model version.
        """
        now = datetime.now(UTC).isoformat()
        with self.engine.connect() as conn:
            # Check if version already exists
            stmt = select(self.model_versions).where(
                (self.model_versions.c.name == name) & (self.model_versions.c.version == version),
            )
            existing = conn.execute(stmt).fetchone()

            values = {
                "name": name,
                "version": version,
                "stage": stage,
                "framework": framework,
                "model_path": model_path,
                "metrics": json.dumps(metrics or {}),
                "tags": json.dumps(tags or {}),
                "schema": json.dumps(schema or {}),
                "description": description,
                "author": author,
                "parent_version": parent_version,
                "updated_at": now,
            }

            if existing:
                conn.execute(
                    update(self.model_versions)
                    .where(
                        (self.model_versions.c.name == name) & (self.model_versions.c.version == version),
                    )
                    .values(**values),
                )
                conn.commit()
                return existing.id
            else:
                result = conn.execute(insert(self.model_versions).values(**values))
                conn.commit()
                return result.lastrowid

    def get_model_version(self, name: str, version: str) -> dict | None:
        """Get a specific model version."""
        with self.engine.connect() as conn:
            stmt = select(self.model_versions).where(
                (self.model_versions.c.name == name) & (self.model_versions.c.version == version),
            )
            row = conn.execute(stmt).fetchone()
            if row:
                return self._row_to_model_version(row)
            return None

    def _row_to_model_version(self, row) -> dict:
        """Convert a row to a model version dict."""
        return {
            "id": row.id,
            "name": row.name,
            "version": row.version,
            "stage": row.stage,
            "framework": row.framework,
            "model_path": row.model_path,
            "metrics": json.loads(row.metrics) if row.metrics else {},
            "tags": json.loads(row.tags) if row.tags else {},
            "schema": json.loads(row.schema) if row.schema else {},
            "description": row.description,
            "author": row.author,
            "parent_version": row.parent_version,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def list_model_versions(self, name: str | None = None, stage: str | None = None) -> list[dict]:
        """List model versions with optional filters."""
        with self.engine.connect() as conn:
            stmt = select(self.model_versions)

            if name:
                stmt = stmt.where(self.model_versions.c.name == name)
            if stage:
                stmt = stmt.where(self.model_versions.c.stage == stage)

            stmt = stmt.order_by(self.model_versions.c.created_at.desc())
            rows = conn.execute(stmt).fetchall()
            return [self._row_to_model_version(row) for row in rows]

    def list_registered_models(self) -> list[str]:
        """List all unique model names in the registry."""
        with self.engine.connect() as conn:
            stmt = select(self.model_versions.c.name).distinct()
            rows = conn.execute(stmt).fetchall()
            return [row[0] for row in rows]

    def promote_model(self, name: str, version: str, to_stage: str) -> bool:
        """Promote a model version to a different stage."""
        now = datetime.now(UTC).isoformat()
        with self.engine.connect() as conn:
            stmt = (
                update(self.model_versions)
                .where(
                    (self.model_versions.c.name == name) & (self.model_versions.c.version == version),
                )
                .values(stage=to_stage, updated_at=now)
            )
            result = conn.execute(stmt)
            conn.commit()
            return result.rowcount > 0

    def delete_model_version(self, name: str, version: str) -> bool:
        """Delete a model version from the registry."""
        with self.engine.connect() as conn:
            stmt = delete(self.model_versions).where(
                (self.model_versions.c.name == name) & (self.model_versions.c.version == version),
            )
            result = conn.execute(stmt)
            conn.commit()
            return result.rowcount > 0

    def get_latest_model_version(self, name: str, stage: str | None = None) -> dict | None:
        """Get the latest version of a model, optionally filtered by stage."""
        with self.engine.connect() as conn:
            stmt = select(self.model_versions).where(self.model_versions.c.name == name)

            if stage:
                stmt = stmt.where(self.model_versions.c.stage == stage)

            stmt = stmt.order_by(self.model_versions.c.created_at.desc()).limit(1)
            row = conn.execute(stmt).fetchone()
            if row:
                return self._row_to_model_version(row)
            return None

    # ========== Pipeline Template Methods ==========

    def save_pipeline_template(
        self,
        template_id: str,
        name: str,
        definition: dict,
        description: str = "",
        tags: list[str] | None = None,
        author: str | None = None,
        category: str | None = None,
        is_public: bool = False,
    ) -> None:
        """Save a pipeline template."""
        now = datetime.now(UTC).isoformat()
        with self.engine.connect() as conn:
            stmt = select(self.pipeline_templates).where(
                self.pipeline_templates.c.template_id == template_id,
            )
            existing = conn.execute(stmt).fetchone()

            values = {
                "template_id": template_id,
                "name": name,
                "description": description,
                "definition": json.dumps(definition),
                "tags": json.dumps(tags or []),
                "author": author,
                "category": category,
                "is_public": 1 if is_public else 0,
                "updated_at": now,
            }

            if existing:
                conn.execute(
                    update(self.pipeline_templates)
                    .where(self.pipeline_templates.c.template_id == template_id)
                    .values(**values),
                )
            else:
                conn.execute(insert(self.pipeline_templates).values(**values))

            conn.commit()

    def get_pipeline_template(self, template_id: str) -> dict | None:
        """Get a pipeline template by ID."""
        with self.engine.connect() as conn:
            stmt = select(self.pipeline_templates).where(
                self.pipeline_templates.c.template_id == template_id,
            )
            row = conn.execute(stmt).fetchone()
            if row:
                return self._row_to_template(row)
            return None

    def _row_to_template(self, row) -> dict:
        """Convert a row to a template dict."""
        return {
            "template_id": row.template_id,
            "name": row.name,
            "description": row.description,
            "definition": json.loads(row.definition) if row.definition else {},
            "tags": json.loads(row.tags) if row.tags else [],
            "author": row.author,
            "category": row.category,
            "is_public": bool(row.is_public),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def list_pipeline_templates(
        self,
        category: str | None = None,
        include_public: bool = True,
        author: str | None = None,
    ) -> list[dict]:
        """List pipeline templates with optional filters."""
        with self.engine.connect() as conn:
            stmt = select(self.pipeline_templates)

            if category:
                stmt = stmt.where(self.pipeline_templates.c.category == category)
            if author:
                stmt = stmt.where(self.pipeline_templates.c.author == author)
            if not include_public:
                stmt = stmt.where(self.pipeline_templates.c.is_public == 0)

            stmt = stmt.order_by(self.pipeline_templates.c.created_at.desc())
            rows = conn.execute(stmt).fetchall()
            return [self._row_to_template(row) for row in rows]

    def delete_pipeline_template(self, template_id: str) -> bool:
        """Delete a pipeline template."""
        with self.engine.connect() as conn:
            stmt = delete(self.pipeline_templates).where(
                self.pipeline_templates.c.template_id == template_id,
            )
            result = conn.execute(stmt)
            conn.commit()
            return result.rowcount > 0
