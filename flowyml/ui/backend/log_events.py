"""Incremental, run-scoped storage for paginated cloud log APIs."""

import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from enum import IntEnum
from itertools import islice
from pathlib import Path

from filelock import FileLock

from flowyml.utils.config import get_config


class LogPhase(IntEnum):
    """Values also serve as persisted read watermarks in cloud-logs.sqlite."""

    LIVE = 0
    SETTLING = 1
    FINISHED = 2


LOG_SETTLE_SECONDS = 20


def observe_log_status(run, end_time=None, *, children_pending=False):
    """Keep the first known terminal time across clients and status polls."""
    from flowyml.ui.backend.cloud_providers import TERMINAL

    now = time.time()
    if run.get("status") not in TERMINAL:
        run["cloud_last_active_at"] = now
        run.pop("cloud_terminal_observed_at", None)
        run.pop("cloud_children_pending", None)
    else:
        children_finished = run.get("cloud_children_pending") and not children_pending
        run["cloud_children_pending"] = children_pending
        if not children_finished and "cloud_terminal_observed_at" in run:
            return
        observed = now
        last_active = run.pop("cloud_last_active_at", None)
        watching = last_active is not None and now - last_active <= LOG_SETTLE_SECONDS
        if end_time and not watching and not children_finished:
            try:
                ended = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
                if ended.tzinfo is None:
                    ended = ended.replace(tzinfo=timezone.utc)
                observed = min(observed, ended.timestamp())
            except (TypeError, ValueError, OverflowError):
                pass
        run["cloud_terminal_observed_at"] = observed


def log_phase(run):
    from flowyml.ui.backend.cloud_providers import TERMINAL

    if run.get("status") not in TERMINAL:
        return LogPhase.LIVE
    if run.get("remote_job_id"):
        observed = run.get("cloud_terminal_observed_at")
        if run.get("cloud_children_pending") or (observed is not None and time.time() < observed + LOG_SETTLE_SECONDS):
            return LogPhase.SETTLING
    return LogPhase.FINISHED


def read_events(run, stream, fetch):
    """Deduplicate overlapping provider pages and replay events in timestamp order.

    Each reader asks for a short overlap to include delayed events. A fresh
    terminal read reconciles the complete history, including late arrivals.
    """
    from flowyml.utils.run_logs import run_files_directory

    path = run_files_directory(get_config().runs_dir, run) / "cloud-logs.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS events (stream TEXT, id TEXT, stamp INTEGER, line TEXT, PRIMARY KEY(stream, id))",
        )
        db.execute("CREATE INDEX IF NOT EXISTS events_by_time ON events(stream, stamp)")
        db.execute("CREATE TABLE IF NOT EXISTS reads (stream TEXT PRIMARY KEY, refreshed REAL, terminal INTEGER)")
        last = db.execute("SELECT refreshed, terminal FROM reads WHERE stream = ?", (stream,)).fetchone()
        now = time.time()
        phase = log_phase(run)
        if not last or phase != last[1] or now - last[0] >= (60 if phase == LogPhase.FINISHED else 2):
            # Keep network I/O out of the SQLite write transaction.
            # Reconcile the entire history at completion even if a backfilled event
            # carries a worker timestamp older than the ordinary overlap.
            since = None if not last or phase != last[1] or phase == LogPhase.FINISHED else int((last[0] - 60) * 1000)
            events = iter(fetch(since, int(now * 1000)))
            while batch := list(islice(events, 512)):
                # Provider pages can be very large. Only advance the watermark after all
                # pages have arrived. Replaying a partial transfer is idempotent.
                with db:
                    db.executemany(
                        "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?)",
                        ((stream, uid, stamp, line) for uid, stamp, line in batch),
                    )
            with db:
                db.execute(
                    "INSERT INTO reads VALUES (?, ?, ?) ON CONFLICT(stream) DO UPDATE SET "
                    "refreshed = excluded.refreshed, terminal = excluded.terminal WHERE excluded.refreshed >= reads.refreshed",
                    (stream, now, phase),
                )
        lines = db.execute("SELECT line FROM events WHERE stream = ? ORDER BY stamp, rowid", (stream,))
        return "".join(line.rstrip("\n") + "\n" for (line,) in lines)


def utc_from_ms(stamp):
    return datetime.fromtimestamp(stamp / 1000, tz=timezone.utc)


def read_growing_log(path, download):
    """Tail an Azure blob by byte offset and replace the cache when the worker log rotates.

    download(offset) returns bytes and whether the service honored that offset.
    A range past EOF returns (None, True), causing a full reread.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + ".lock"):
        size = path.stat().st_size if path.is_file() else 0
        # Compare an overlap before appending. Azure can replace stdout at the same path.
        offset = max(size - 4096, 0)
        data, partial = download(offset)
        if partial and offset and data is not None:
            with path.open("rb") as current:
                current.seek(offset)
                overlap = current.read()
            if data.startswith(overlap):
                if len(data) > len(overlap):
                    with path.open("ab") as current:
                        current.write(data[len(overlap) :])
                return path.read_text(errors="replace")
        if partial and offset:
            data, _ = download(0)
        if data is None:
            raise OSError("Azure ML returned no log content")
        if size != len(data) or not path.is_file() or path.read_bytes() != data:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    handle.write(data)
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        return data.decode("utf-8", errors="replace")
