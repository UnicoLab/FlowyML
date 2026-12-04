"""Pipeline scheduling and automation."""

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from filelock import FileLock, Timeout

from sqlalchemy import (
    create_engine,
    MetaData,
    Table,
    Column,
    String,
    Integer,
    Float,
    Text,
    Boolean,
    DateTime,
    ForeignKey,
    select,
    insert,
    literal,
    update,
    delete,
    func,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL

from flowyml.core.scheduler_config import SchedulerConfig

logger = logging.getLogger(__name__)

# Optional dependencies
try:
    from croniter import croniter
except ImportError:
    croniter = None


@dataclass
class Schedule:
    """Represents a pipeline schedule."""

    pipeline_name: str
    schedule_type: str  # 'cron', 'interval', 'daily', 'hourly'
    schedule_value: str  # cron expression or interval in seconds
    pipeline_func: Callable | None
    context: dict[str, Any] | None = None
    enabled: bool = True
    last_run: datetime | None = None
    next_run: datetime | None = None
    timezone: str = "UTC"
    target: dict | None = None
    callback_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "pipeline_name": self.pipeline_name,
            "schedule_type": self.schedule_type,
            "schedule_value": self.schedule_value,
            "context": self.context,
            "enabled": self.enabled,
            "last_run": self.last_run.isoformat() if self.last_run else None,
            "next_run": self.next_run.isoformat() if self.next_run else None,
            "timezone": self.timezone,
            "target": self.target,
            "callback_id": self.callback_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], pipeline_func: Callable | None = None) -> "Schedule":
        """Create from dictionary."""
        from flowyml.core.schedule_target import ScheduledPipeline

        target = data.get("target")
        if target:
            pipeline_func = ScheduledPipeline(**target)

        def timestamp(key):
            value = data.get(key)
            if value is None:
                return None
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=ZoneInfo(data.get("timezone") or "UTC"))
            return moment

        return cls(
            pipeline_name=data["pipeline_name"],
            schedule_type=data["schedule_type"],
            schedule_value=data["schedule_value"],
            pipeline_func=pipeline_func,
            context=data.get("context"),
            enabled=data.get("enabled", True),
            last_run=timestamp("last_run"),
            next_run=timestamp("next_run"),
            timezone=data.get("timezone", "UTC"),
            target=target,
            callback_id=data.get("callback_id"),
        )


@dataclass
class ScheduleExecution:
    """Record of schedule execution."""

    schedule_name: str
    started_at: datetime
    completed_at: datetime | None = None
    success: bool | None = None
    error: str | None = None
    duration_seconds: float | None = None
    run_id: str | None = None  # Pipeline run_id if available


class SchedulerMetrics:
    """Track scheduler metrics."""

    def __init__(self):
        self.total_runs = 0
        self.successful_runs = 0
        self.failed_runs = 0
        self.avg_duration_seconds = 0.0
        self.last_heartbeat = datetime.now()

    def update(self, execution: ScheduleExecution):
        """Update metrics with new execution."""
        self.total_runs += 1
        if execution.success is True:
            self.successful_runs += 1
        elif execution.success is False:
            self.failed_runs += 1

        if execution.duration_seconds is not None:
            # Moving average
            alpha = 0.1
            self.avg_duration_seconds = alpha * execution.duration_seconds + (1 - alpha) * self.avg_duration_seconds

    def to_dict(self) -> dict:
        """Convert to dictionary."""
        return {
            "total_runs": self.total_runs,
            "successful_runs": self.successful_runs,
            "failed_runs": self.failed_runs,
            "success_rate": self.successful_runs / max(self.successful_runs + self.failed_runs, 1),
            "avg_duration_seconds": self.avg_duration_seconds,
            "last_heartbeat": self.last_heartbeat.isoformat(),
        }


def _history_timestamp(moment):
    # SQLite's DATETIME binder discards offsets. An explicit ISO string retains
    # UTC, while the existing DATETIME reader still accepts earlier local times.
    return literal(moment.astimezone(timezone.utc).isoformat(sep=" "), type_=String) if moment else None


class SchedulerPersistence:
    """Persist schedules to SQLite database using SQLAlchemy."""

    def __init__(self, db_path: str | None = None):
        path = Path(db_path or ".flowyml_scheduler.db").resolve()
        self.db_path = str(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db_url = URL.create("sqlite", database=self.db_path)
        with FileLock(self.db_path + ".schema.lock"):
            prefix, separator, _ = self.db_path.partition("?")
            if separator and not path.exists() and Path(prefix).is_file():
                logger.warning(
                    "Using scheduler database %s. Older versions could store schedules from multiple project paths "
                    "in %s. Review that file before recreating missing schedules.",
                    path,
                    prefix,
                )
            self._init_db()

    def _init_db(self):
        """Initialize database schema using SQLAlchemy."""
        # Create engine
        self.engine = create_engine(
            self.db_url,
            connect_args={"check_same_thread": False},
        )

        self.metadata = MetaData()

        # Define schedules table
        self.schedules = Table(
            "schedules",
            self.metadata,
            Column("name", String, primary_key=True),
            Column("data", Text, nullable=False),
            Column("updated_at", DateTime, server_default=func.current_timestamp()),
        )

        # Define executions table
        self.executions = Table(
            "executions",
            self.metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("schedule_name", String, ForeignKey("schedules.name"), nullable=False),
            Column("started_at", DateTime, nullable=False),
            Column("completed_at", DateTime, nullable=True),
            Column("success", Boolean, nullable=True),
            Column("error", Text, nullable=True),
            Column("duration_seconds", Float, nullable=True),
            Column("run_id", String, nullable=True),
        )

        # Create all tables
        self.metadata.create_all(self.engine)

    def save_schedule(self, schedule: Schedule, *, preserve_cadence=False) -> None:
        """Save schedule to database using SQLAlchemy."""
        with self.engine.begin() as conn:
            if preserve_cadence:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                stored = conn.execute(
                    select(self.schedules.c.data).where(self.schedules.c.name == schedule.pipeline_name),
                ).scalar_one_or_none()
                if stored is not None:
                    previous = Schedule.from_dict(json.loads(stored))
                    fields = ("schedule_type", "schedule_value", "timezone", "target", "context")
                    if all(getattr(schedule, field) == getattr(previous, field) for field in fields):
                        schedule.enabled = previous.enabled
                        schedule.last_run = previous.last_run
                        schedule.next_run = previous.next_run or schedule.next_run
            data = json.dumps(schedule.to_dict())
            statement = sqlite_insert(self.schedules).values(name=schedule.pipeline_name, data=data)
            conn.execute(
                statement.on_conflict_do_update(
                    index_elements=[self.schedules.c.name],
                    set_={"data": data, "updated_at": func.current_timestamp()},
                ),
            )

    def load_schedules(self, pipeline_funcs: dict[str, Callable]) -> dict[str, Schedule]:
        schedules = {}
        for data in self.list_all_schedules():
            name = data["name"]
            try:
                binding = pipeline_funcs.get(data.get("callback_id")) or pipeline_funcs.get(name)
                schedules[name] = Schedule.from_dict(data, binding)
            except (TypeError, ValueError, KeyError) as exc:
                logger.error("Could not read schedule %s: %s", name, exc)
        return schedules

    def load_schedule(self, name: str) -> Schedule | None:
        with self.engine.connect() as conn:
            stored = conn.execute(
                select(self.schedules.c.data).where(self.schedules.c.name == name),
            ).scalar_one_or_none()
        return Schedule.from_dict(json.loads(stored)) if stored is not None else None

    def set_enabled(self, name, enabled):
        # Serialize with claims and with other controls. Change only the requested
        # fields so pausing in another process preserves the target and history.
        with self.engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            condition = self.schedules.c.name == name
            stored = conn.execute(select(self.schedules.c.data).where(condition)).scalar_one_or_none()
            if stored is None:
                raise KeyError(name)
            item = Schedule.from_dict(json.loads(stored))
            if enabled and not item.enabled:
                item.next_run = _next_occurrence(item)
            item.enabled = enabled
            conn.execute(
                update(self.schedules)
                .where(condition)
                .values(data=json.dumps(item.to_dict()), updated_at=func.current_timestamp()),
            )
            return item

    def claim(self, schedule, execution, *, due_only):
        """Reserve an occurrence and record its start in the same transaction."""
        with self.engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            condition = self.schedules.c.name == schedule.pipeline_name
            stored = conn.execute(select(self.schedules.c.data).where(condition)).scalar_one_or_none()
            if stored is None:
                return None
            current = Schedule.from_dict(json.loads(stored), schedule.pipeline_func)
            if not current.enabled or current.to_dict() != schedule.to_dict():
                return None
            if due_only and (not current.next_run or current.next_run > execution.started_at):
                return None
            current.last_run = execution.started_at
            current.next_run = _next_occurrence(current, execution.started_at)
            conn.execute(
                update(self.schedules)
                .where(condition)
                .values(data=json.dumps(current.to_dict()), updated_at=func.current_timestamp()),
            )
            record = conn.execute(
                insert(self.executions).values(
                    schedule_name=current.pipeline_name,
                    started_at=_history_timestamp(execution.started_at),
                    success=None,
                ),
            )
            schedule.last_run, schedule.next_run = current.last_run, current.next_run
            return record.inserted_primary_key[0]

    def finish(self, record, execution):
        with self.engine.begin() as conn:
            conn.execute(
                update(self.executions)
                .where(self.executions.c.id == record)
                .values(
                    completed_at=_history_timestamp(execution.completed_at),
                    success=execution.success,
                    error=execution.error,
                    duration_seconds=execution.duration_seconds,
                    run_id=execution.run_id,
                ),
            )

    def unfinished_schedules(self):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    select(self.executions.c.schedule_name)
                    .where(
                        self.executions.c.completed_at.is_(None),
                    )
                    .distinct(),
                )
                .scalars()
                .all()
            )

    def interrupt_unfinished(self, name):
        with self.engine.begin() as conn:
            conn.execute(
                update(self.executions)
                .where(
                    self.executions.c.schedule_name == name,
                    self.executions.c.completed_at.is_(None),
                )
                .values(
                    completed_at=_history_timestamp(datetime.now(timezone.utc)),
                    success=False,
                    error="Scheduler exited before recording the result",
                ),
            )

    def delete_schedule(self, name: str) -> None:
        """Delete schedule from database using SQLAlchemy."""
        with self.engine.connect() as conn:
            # Delete executions first (foreign key constraint)
            stmt = delete(self.executions).where(self.executions.c.schedule_name == name)
            conn.execute(stmt)

            # Delete schedule
            stmt = delete(self.schedules).where(self.schedules.c.name == name)
            conn.execute(stmt)
            conn.commit()

    def save_execution(self, execution: ScheduleExecution) -> None:
        """Save execution record using SQLAlchemy."""
        with self.engine.connect() as conn:
            stmt = insert(self.executions).values(
                schedule_name=execution.schedule_name,
                started_at=_history_timestamp(execution.started_at),
                completed_at=_history_timestamp(execution.completed_at),
                success=execution.success,
                error=execution.error,
                duration_seconds=execution.duration_seconds,
                run_id=execution.run_id,
            )
            conn.execute(stmt)
            conn.commit()

    def list_all_schedules(self) -> list[dict[str, Any]]:
        """List all schedules from database without requiring pipeline functions.

        This is useful for displaying schedules in the UI regardless of whether
        the pipeline code is loaded.
        """
        schedules = []
        with self.engine.connect() as conn:
            stmt = select(self.schedules.c.name, self.schedules.c.data, self.schedules.c.updated_at)
            result = conn.execute(stmt)
            for row in result:
                try:
                    data = json.loads(row.data)
                    data["name"] = row.name
                    if row.updated_at:
                        data["updated_at"] = (
                            row.updated_at.isoformat() if isinstance(row.updated_at, datetime) else str(row.updated_at)
                        )
                    schedules.append(data)
                except Exception as e:
                    logger.error(f"Failed to parse schedule {row.name}: {e}")
        return schedules

    def get_history(self, schedule_name: str, limit: int = 50) -> list[dict[str, Any]]:
        """Get execution history for a schedule using SQLAlchemy."""
        history = []
        with self.engine.connect() as conn:
            stmt = (
                select(
                    self.executions.c.started_at,
                    self.executions.c.completed_at,
                    self.executions.c.success,
                    self.executions.c.error,
                    self.executions.c.duration_seconds,
                    self.executions.c.run_id,
                )
                .where(self.executions.c.schedule_name == schedule_name)
                .order_by(self.executions.c.started_at.desc())
                .limit(limit)
            )
            result = conn.execute(stmt)
            for row in result:
                # Handle datetime conversion
                started_at = row.started_at
                if isinstance(started_at, datetime):
                    started_at = started_at.astimezone(timezone.utc).isoformat()
                elif started_at is not None:
                    started_at = str(started_at)

                completed_at = row.completed_at
                if isinstance(completed_at, datetime):
                    completed_at = completed_at.astimezone(timezone.utc).isoformat()
                elif completed_at is not None:
                    completed_at = str(completed_at)

                history.append(
                    {
                        "started_at": started_at,
                        "completed_at": completed_at,
                        "success": row.success,
                        "status": (
                            "running"
                            if row.completed_at is None
                            else "submitted"
                            if row.success is None
                            else "completed"
                            if row.success
                            else "failed"
                        ),
                        "error": row.error,
                        "duration_seconds": row.duration_seconds,
                        "run_id": row.run_id,
                    },
                )
        return history


def _next_occurrence(schedule, after=None):
    try:
        zone = ZoneInfo(schedule.timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown schedule timezone {schedule.timezone!r}") from exc
    now = (after or datetime.now(timezone.utc)).astimezone(zone)
    value = schedule.schedule_value
    if schedule.schedule_type == "interval":
        seconds = int(value)
        if seconds < 1:
            raise ValueError("Schedule interval must be at least one second")
        return (now.astimezone(timezone.utc) + timedelta(seconds=seconds)).astimezone(zone)
    if schedule.schedule_type == "cron":
        if croniter is None:
            raise ImportError("croniter is required for cron schedules")
        return croniter(value, now).get_next(datetime)
    if schedule.schedule_type == "daily":
        hour, minute = map(int, value.split(":"))
        candidate = now.replace(tzinfo=None, hour=hour, minute=minute, second=0, microsecond=0)
        period = timedelta(days=1)
    elif schedule.schedule_type == "hourly":
        candidate = now.replace(tzinfo=None, minute=int(value), second=0, microsecond=0)
        period = timedelta(hours=1)
    else:
        raise ValueError(f"Unknown schedule type {schedule.schedule_type!r}")
    # Execute a repeated local wall time once, and skip times removed by a DST transition.
    while True:
        occurrence = candidate.replace(tzinfo=zone, fold=0)
        utc = occurrence.astimezone(timezone.utc)
        if utc > now.astimezone(timezone.utc) and utc.astimezone(zone).replace(tzinfo=None) == candidate:
            return occurrence
        candidate += period


class DistributedLock:
    """Hold ownership throughout a local execution, including a long-running callback."""

    def __init__(self, backend: str = "file", redis_url: str | None = None, directory=None):
        self.backend = backend
        self.directory = Path(directory or ".flowyml/scheduler-locks").resolve()
        self._held = {}
        self._mutex = threading.Lock()
        self._redis = None
        if backend == "redis":
            if not redis_url:
                raise ValueError("Redis scheduling requires a Redis URL")
            import redis

            self._redis = redis.from_url(redis_url)
        elif backend != "file":
            raise ValueError(f"Unknown scheduler lock backend {backend!r}")

    def acquire(self, schedule_name: str, timeout: int = 60) -> bool:
        with self._mutex:
            if schedule_name in self._held:
                return False
            if self._redis is not None:
                lock = self._redis.lock(f"flowyml:scheduler:lock:{schedule_name}", timeout=timeout, thread_local=False)
                if not lock.acquire(blocking=False):
                    return False
            else:
                self.directory.mkdir(parents=True, exist_ok=True)
                name = hashlib.sha256(schedule_name.encode()).hexdigest()
                lock = FileLock(self.directory / f"{name}.lock", thread_local=False)
                try:
                    lock.acquire(timeout=0)
                except Timeout:
                    return False
            self._held[schedule_name] = lock
            return True

    def release(self, schedule_name: str) -> None:
        with self._mutex:
            lock = self._held.pop(schedule_name, None)
            if lock is not None:
                lock.release()


class PipelineScheduler:
    """Schedule pipelines to run automatically.

    Enhanced scheduler with persistence, distributed locking, and cron support.
    """

    def __init__(
        self,
        config: SchedulerConfig | None = None,
        on_success: Callable | None = None,
        on_failure: Callable | None = None,
    ):
        self.config = config or SchedulerConfig.from_env()
        self.schedules: dict[str, Schedule] = {}
        self.running = False
        self._thread = None
        self.on_success = on_success
        self.on_failure = on_failure
        self.metrics = SchedulerMetrics()

        # Persistence
        self._persistence = None
        if self.config.persist_schedules:
            self._persistence = SchedulerPersistence(self.config.db_path)

        directory = Path(self._persistence.db_path).resolve() if self._persistence else None
        self._lock = DistributedLock(
            self.config.lock_backend if self.config.distributed else "file",
            self.config.redis_url,
            directory.with_name(directory.name + ".locks") if directory else None,
        )
        self._pipeline_funcs: dict[str, Callable] = {}
        self._mutex = threading.RLock()
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._stopped.set()
        self._active = set()

    def schedule_daily(self, name, pipeline_func, hour=0, minute=0, timezone=None, context=None) -> Schedule:
        return self.register(name, pipeline_func, "daily", f"{hour:02d}:{minute:02d}", timezone, context)

    def schedule_interval(
        self,
        name,
        pipeline_func,
        hours=0,
        minutes=0,
        seconds=0,
        timezone=None,
        context=None,
    ) -> Schedule:
        return self.register(
            name,
            pipeline_func,
            "interval",
            str(hours * 3600 + minutes * 60 + seconds),
            timezone,
            context,
        )

    def schedule_hourly(self, name, pipeline_func, minute=0, timezone=None, context=None) -> Schedule:
        return self.register(name, pipeline_func, "hourly", str(minute), timezone, context)

    def schedule_cron(self, name, pipeline_func, cron_expression, timezone=None, context=None) -> Schedule:
        return self.register(name, pipeline_func, "cron", cron_expression, timezone, context)

    def register(self, name, pipeline_func, schedule_type, value, timezone=None, context=None) -> Schedule:
        from flowyml.core.schedule_target import ScheduledPipeline

        if not isinstance(name, str) or not name.strip() or name in {".", ".."} or "/" in name:
            raise ValueError("Schedule name must be a nonempty name without a slash")
        if not callable(pipeline_func):
            raise TypeError("Schedule requires an executable callable")
        target = asdict(pipeline_func) if isinstance(pipeline_func, ScheduledPipeline) else None
        schedule = Schedule(
            name,
            schedule_type,
            str(value),
            pipeline_func,
            context,
            timezone=timezone or self.config.timezone,
            target=target,
        )
        schedule.next_run = _next_occurrence(schedule)
        with self._mutex:
            existing = self.schedules.get(name)
            if existing and existing.callback_id:
                self._pipeline_funcs.pop(existing.callback_id, None)
            if target is None:
                # A declaration from another process can replace a callback with
                # the same schedule name. Keep the callable bound to its generation.
                schedule.callback_id = uuid4().hex
            if self._persistence:
                self._persistence.save_schedule(schedule, preserve_cadence=True)
            if schedule.callback_id:
                self._pipeline_funcs[schedule.callback_id] = pipeline_func
            self.schedules[name] = schedule
        return schedule

    def unschedule(self, name: str) -> None:
        with self._mutex:
            if self._persistence:
                self._persistence.delete_schedule(name)
            item = self.schedules.pop(name, None)
            if item and item.callback_id:
                self._pipeline_funcs.pop(item.callback_id, None)

    def clear(self) -> None:
        with self._mutex:
            if self._persistence:
                with self._persistence.engine.begin() as conn:
                    conn.execute(delete(self._persistence.executions))
                    conn.execute(delete(self._persistence.schedules))
            self.schedules.clear()
            self._pipeline_funcs.clear()

    def _set_enabled(self, name, enabled):
        with self._mutex:
            if self._persistence:
                item = self._persistence.set_enabled(name, enabled)
                if item.pipeline_func is None:
                    item.pipeline_func = self._pipeline_funcs.get(item.callback_id)
                self.schedules[name] = item
            else:
                item = self.schedules[name]
                if enabled and not item.enabled:
                    item.next_run = _next_occurrence(item)
                item.enabled = enabled

    def enable(self, name: str) -> None:
        self._set_enabled(name, True)

    def disable(self, name: str) -> None:
        self._set_enabled(name, False)

    def _run_pipeline(self, schedule: Schedule, *, due_only=False) -> None:
        name = schedule.pipeline_name
        locked = self.config.distributed or self._persistence is not None
        acquired = False
        try:
            if schedule.pipeline_func is None:
                return
            if locked:
                acquired = self._lock.acquire(name)
                if not acquired:
                    return
            execution = ScheduleExecution(schedule_name=name, started_at=datetime.now(timezone.utc))
            if self._persistence:
                record = self._persistence.claim(schedule, execution, due_only=due_only)
                if record is None:
                    return
            else:
                with self._mutex:
                    if not schedule.enabled or self.schedules.get(name) is not schedule:
                        return
                    schedule.last_run = execution.started_at
                    schedule.next_run = _next_occurrence(schedule, execution.started_at)
            failure = None
            try:
                result = schedule.pipeline_func()
                from flowyml.core.pipeline import PipelineResult

                if isinstance(result, PipelineResult):
                    result = {
                        "status": result.state,
                        "run_id": result.run_id,
                        "error": next((step.error for step in result.step_results.values() if step.error), None),
                    }
                if isinstance(result, dict) and ("status" in result or "state" in result):
                    state = str(result.get("status") or result.get("state")).lower()
                    execution.run_id = result.get("run_id")
                    if state in {"submitted", "queued", "pending", "provisioning", "running"}:
                        execution.success = None
                    else:
                        execution.success = state in {"success", "succeeded", "completed", "cached"}
                        if not execution.success:
                            execution.error = str(result.get("error") or f"Pipeline reported {state}")
                else:
                    execution.success = True if result is None else bool(result)
                    if not execution.success:
                        execution.error = "Scheduled callable reported failure"
            except Exception as exc:
                logger.exception("Schedule %s failed", name)
                failure = exc
                execution.error = str(exc) or type(exc).__name__
                execution.success = False
            execution.completed_at = datetime.now(timezone.utc)
            execution.duration_seconds = (execution.completed_at - execution.started_at).total_seconds()
            if self._persistence:
                self._persistence.finish(record, execution)
            with self._mutex:
                self.metrics.update(execution)
            if execution.success is True and self.on_success:
                self.on_success(schedule, execution)
            elif execution.success is False and self.on_failure:
                self.on_failure(schedule, execution, failure or RuntimeError(execution.error))
        finally:
            if acquired:
                self._lock.release(name)

    def get_history(self, schedule_name: str, limit: int = 50) -> list[dict[str, Any]]:
        return self._persistence.get_history(schedule_name, limit) if self._persistence else []

    def _worker(self, schedule):
        try:
            self._run_pipeline(schedule, due_only=True)
        except Exception:
            logger.exception("Could not process schedule %s", schedule.pipeline_name)
        finally:
            with self._mutex:
                self._active.discard(schedule.pipeline_name)

    def _tick(self):
        if self._persistence:
            for name in self._persistence.unfinished_schedules():
                if self._lock.acquire(name):
                    try:
                        self._persistence.interrupt_unfinished(name)
                    finally:
                        self._lock.release(name)
        with self._mutex:
            now = datetime.now(timezone.utc)
            self.metrics.last_heartbeat = now
            for schedule in self.list_schedules():
                name = schedule.pipeline_name
                if len(self._active) >= self.config.max_concurrent_runs:
                    break
                if (
                    schedule.enabled
                    and schedule.pipeline_func
                    and name not in self._active
                    and schedule.next_run
                    and schedule.next_run <= now
                ):
                    self._active.add(name)
                    try:
                        threading.Thread(target=self._worker, args=(schedule,), daemon=False).start()
                    except Exception:
                        self._active.discard(name)
                        raise

    def _scheduler_loop(self):
        try:
            while not self._wake.is_set():
                try:
                    self._tick()
                except Exception:
                    logger.exception("Scheduler poll failed")
                self._wake.wait(self.config.check_interval_seconds)
        finally:
            with self._mutex:
                self.running = False
                self._stopped.set()

    def start(self, blocking: bool = False) -> None:
        with self._mutex:
            if self.running:
                return
            self._wake.clear()
            self._stopped.clear()
            self.running = True
            if not blocking:
                self._thread = threading.Thread(target=self._scheduler_loop, daemon=True)
                self._thread.start()
                return
            self._thread = threading.current_thread()
        self._scheduler_loop()

    def stop(self) -> None:
        with self._mutex:
            self._wake.set()
        if self._thread is not threading.current_thread():
            self._stopped.wait()

    def list_schedules(self) -> list[Schedule]:
        with self._mutex:
            if self._persistence:
                self.schedules = self._persistence.load_schedules(self._pipeline_funcs)
            return list(self.schedules.values())

    def health_check(self) -> dict[str, Any]:
        schedules = self.list_schedules()
        upcoming = [s for s in schedules if s.enabled and s.next_run and s.pipeline_func]
        return {
            "status": "running" if self.running else "stopped",
            "num_schedules": len(schedules),
            "enabled_schedules": sum(s.enabled for s in schedules),
            "metrics": self.metrics.to_dict(),
            "next_runs": [
                {"name": s.pipeline_name, "next_run": s.next_run.isoformat()}
                for s in sorted(upcoming, key=lambda x: x.next_run)[:5]
            ],
        }
