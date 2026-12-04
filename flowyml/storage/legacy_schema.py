"""Compatibility for databases installed from the first Alembic revision."""

import json
from contextlib import contextmanager
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_PENDING = "flowyml_001_metadata_backfill"


@contextmanager
def schema_transaction(engine):
    """Keep SQLite batch copies atomic without firing cascades on the old parent table."""
    with engine.connect() as conn:
        sqlite = conn.dialect.name == "sqlite"
        enforced = sqlite and bool(conn.exec_driver_sql("PRAGMA foreign_keys").scalar())
        if sqlite:
            if enforced:
                conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.commit()
        try:
            with conn.begin():
                if sqlite:
                    conn.exec_driver_sql("BEGIN IMMEDIATE")
                yield conn
                if enforced and conn.exec_driver_sql("PRAGMA foreign_key_check").first():
                    raise ValueError("Foreign-key integrity check failed after SQLite schema migration")
        finally:
            if enforced:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def _legacy_table(name):
    """Revision 001's pre-alteration columns for SQLite's offline batch copy."""
    spec = {
        "runs": (
            "run_id",
            "pipeline_name status started_at ended_at parent_run_id experiment_id project",
            "parameters metadata",
            "",
            "",
            {"pipeline_name", "status"},
        ),
        "artifacts": (
            "artifact_id",
            "run_id name artifact_type path uri created_at project",
            "metadata",
            "",
            "",
            {"name"},
        ),
        # The primary key is renamed before the batch copy, preserving its values.
        "traces": (
            "event_id",
            "run_id parent_trace_id name trace_type started_at ended_at status model project created_at",
            "inputs outputs metadata error",
            "prompt_tokens completion_tokens total_tokens",
            "cost",
            {"name"},
        ),
    }
    key, strings, texts, integers, floats, required = spec[name]
    columns = [sa.Column(key, sa.String(), primary_key=True)]
    for fields, typ in ((strings, sa.String), (texts, sa.Text), (integers, sa.Integer), (floats, sa.Float)):
        columns.extend(sa.Column(field, typ(), nullable=field not in required) for field in fields.split())
    return sa.Table(name, sa.MetaData(), *columns)


def change_legacy_tables(operations, names, *, offline=False):
    """Add SDK columns in place and keep the original fields and foreign-key targets."""

    def batch(name):
        return operations.batch_alter_table(name, copy_from=_legacy_table(name) if offline else None)

    if "runs" in names:
        with batch("runs") as table:
            table.alter_column("pipeline_name", existing_type=sa.String(), nullable=True)
            table.alter_column("status", existing_type=sa.String(), nullable=True)
            table.add_column(sa.Column("start_time", sa.String()))
            table.add_column(sa.Column("end_time", sa.String()))
            table.add_column(sa.Column("duration", sa.Float()))
            table.add_column(sa.Column("created_at", sa.String(), server_default=sa.func.current_timestamp()))
        operations.execute(
            "UPDATE runs SET start_time = started_at, end_time = ended_at, "
            "created_at = COALESCE(started_at, ended_at, created_at)",
        )
    if "artifacts" in names:
        with batch("artifacts") as table:
            table.alter_column("name", existing_type=sa.String(), nullable=True)
            table.add_column(sa.Column("type", sa.String()))
        operations.execute("UPDATE artifacts SET type = artifact_type, path = COALESCE(path, uri)")
    if "traces" in names:
        operations.execute("ALTER TABLE traces RENAME COLUMN trace_id TO event_id")
        with batch("traces") as table:
            table.alter_column("name", existing_type=sa.String(), nullable=True)
            table.add_column(sa.Column("trace_id", sa.String()))
            table.add_column(sa.Column("parent_id", sa.String()))
            table.add_column(sa.Column("event_type", sa.String()))
            table.add_column(sa.Column("start_time", sa.Float()))
            table.add_column(sa.Column("end_time", sa.Float()))
            table.add_column(sa.Column("duration", sa.Float()))
        operations.execute(
            "UPDATE traces SET trace_id = event_id, parent_id = parent_trace_id, event_type = trace_type",
        )
    if names:
        pending = operations.create_table(_PENDING, sa.Column("table_name", sa.String(), primary_key=True))
        operations.bulk_insert(pending, [{"table_name": name} for name in sorted(names)])


def _decoded(value):
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _epoch(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _backfill(conn, name):
    table = sa.Table(name, sa.MetaData(), autoload_with=conn)
    key = {"runs": "run_id", "artifacts": "artifact_id", "traces": "event_id"}[name]
    for row in conn.execute(sa.select(table)).mappings():
        extra = _decoded(row["metadata"])
        metadata = dict(extra) if isinstance(extra, dict) else {"legacy_metadata": extra} if extra is not None else {}
        values = {}
        if name == "runs":
            start, end = _epoch(row["start_time"]), _epoch(row["end_time"])
            duration = metadata.get("duration") if isinstance(metadata.get("duration"), (int, float)) else None
            if duration is None and start is not None and end is not None:
                duration = end - start
            values["duration"] = duration
            attributes = {
                field: row[field]
                for field in (
                    "run_id",
                    "pipeline_name",
                    "status",
                    "project",
                    "start_time",
                    "end_time",
                    "parent_run_id",
                    "experiment_id",
                )
            }
            attributes.update(duration=duration, parameters=_decoded(row["parameters"]))
        elif name == "artifacts":
            attributes = {
                field: row[field] for field in ("artifact_id", "name", "type", "run_id", "path", "project", "uri")
            }
        else:
            start = row["start_time"] if row["start_time"] is not None else _epoch(row["started_at"])
            end = row["end_time"] if row["end_time"] is not None else _epoch(row["ended_at"])
            duration = row["duration"]
            if duration is None and start is not None and end is not None:
                duration = end - start
            values.update(start_time=start, end_time=end, duration=duration)
            attributes = {"run_id": row["run_id"]}
            # The old trace schema accepted plain strings in all three fields.
            for field in ("inputs", "outputs", "error"):
                if row[field] is not None:
                    values[field] = json.dumps(_decoded(row[field]))
        for field, value in attributes.items():
            if value is not None:
                metadata.setdefault(field, value)
        values["metadata"] = json.dumps(metadata)
        conn.execute(sa.update(table).where(table.c[key] == row[key]).values(**values))


def needs_legacy_upgrade(inspector):
    tables = set(inspector.get_table_names())
    if _PENDING in tables:
        return True
    return bool(_legacy_names(inspector, tables))


def _legacy_names(inspector, tables):
    targets = {
        "runs": (
            {"run_id", "started_at", "ended_at", "parameters", "parent_run_id", "experiment_id", "metadata"},
            "start_time",
        ),
        "artifacts": ({"artifact_id", "artifact_type", "uri", "path", "run_id", "metadata"}, "type"),
        "traces": (
            {"trace_id", "parent_trace_id", "trace_type", "started_at", "ended_at", "run_id", "metadata"},
            "event_id",
        ),
    }
    names = set()
    for name in targets.keys() & tables:
        original, current = targets[name]
        columns = {col["name"] for col in inspector.get_columns(name)}
        if original <= columns and current not in columns:
            names.add(name)
    return names


def restore_legacy_trace_key(operations):
    """Make the original writer usable again while retaining grouped SDK events."""
    operations.execute(
        "UPDATE traces SET trace_type = COALESCE(trace_type, event_type), "
        "parent_trace_id = COALESCE(parent_trace_id, parent_id), "
        "started_at = COALESCE(started_at, CAST(start_time AS VARCHAR)), "
        "ended_at = COALESCE(ended_at, CAST(end_time AS VARCHAR))",
    )
    operations.execute("ALTER TABLE traces RENAME COLUMN trace_id TO sdk_trace_id")
    operations.execute("ALTER TABLE traces RENAME COLUMN event_id TO trace_id")


def upgrade_legacy_tables(conn):
    """Upgrade Alembic and SDK-opened databases through the same transaction."""
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())
    if "runs" not in tables:
        return
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("LOCK TABLE runs IN ACCESS EXCLUSIVE MODE")
    elif conn.dialect.name == "sqlite":
        conn.exec_driver_sql("UPDATE runs SET status=status WHERE 1=0")
    inspector = sa.inspect(conn)
    tables = set(inspector.get_table_names())
    names = _legacy_names(inspector, tables)
    if "traces" in names and "sdk_trace_id" in {col["name"] for col in inspector.get_columns("traces")}:
        # A previous downgrade retained SDK grouping and any events sharing the same trace.
        conn.exec_driver_sql("ALTER TABLE traces RENAME COLUMN trace_id TO event_id")
        conn.exec_driver_sql("ALTER TABLE traces RENAME COLUMN sdk_trace_id TO trace_id")
        conn.exec_driver_sql(
            "UPDATE traces SET trace_id = COALESCE(trace_id, event_id), "
            "event_type = COALESCE(event_type, trace_type), parent_id = COALESCE(parent_id, parent_trace_id)",
        )
        if "started_at" in {column["name"] for column in inspector.get_columns("runs")}:
            conn.exec_driver_sql(
                "UPDATE runs SET start_time = COALESCE(start_time, started_at), end_time = COALESCE(end_time, ended_at)",
            )
            _backfill(conn, "runs")
        if "artifacts" in tables and "artifact_type" in {
            column["name"] for column in inspector.get_columns("artifacts")
        }:
            conn.exec_driver_sql(
                "UPDATE artifacts SET type = COALESCE(type, artifact_type), path = COALESCE(path, uri)",
            )
            _backfill(conn, "artifacts")
        _backfill(conn, "traces")
        names.remove("traces")
    if names:
        change_legacy_tables(Operations(MigrationContext.configure(conn)), names)
    if names or _PENDING in tables:
        pending = sa.table(_PENDING, sa.column("table_name"))
        for name in conn.execute(sa.select(pending.c.table_name)).scalars().all():
            _backfill(conn, name)
        conn.exec_driver_sql(f"DROP TABLE {_PENDING}")
