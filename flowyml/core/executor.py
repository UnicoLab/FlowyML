"""Executor Module - Execute pipeline steps with retry and error handling."""

import time
import traceback
import contextlib
from contextvars import ContextVar
from functools import wraps
from urllib.parse import quote, urlencode
import logging
from typing import Any
from dataclasses import dataclass, field
from datetime import datetime

import sys
import threading
import ctypes
import requests
import os
import inspect
import psutil


class StopExecutionError(Exception):
    """Exception raised when execution is stopped externally."""

    pass


# Alias for backwards compatibility
StopExecution = StopExecutionError


_local_stop = ContextVar("flowyml_local_stop", default=None)


class _RunStop:
    def __init__(self, store, run_id, start_time, parent, files):
        self.files = files
        self.store = store
        self.run_id = run_id
        self.start_time = start_time
        self.parent = parent
        self.signal = threading.Event()
        self.nested = threading.Event()
        self.outcomes = {}
        self.on_step_start = None
        self.registered = False
        self.superseded = False

    def save(self, metadata, *, initial=False):
        guarded = callable(getattr(type(self.store), "save_run_for_attempt", None))
        if not initial and guarded:
            if not self.store.save_run_for_attempt(self.run_id, metadata):
                self.superseded = True
                self.signal.set()
                return False
        else:
            self.store.save_run(self.run_id, metadata)
        self.registered = True
        return True

    def owns_attempt(self):
        # Older stores and custom executors can still use dashboard heartbeat cancellation.
        if not self.superseded and callable(getattr(type(self.store), "get_run_status", None)):
            try:
                guarded = self.registered and callable(getattr(type(self.store), "save_run_for_attempt", None))
                from flowyml.storage.remote import RemoteMetadataStore
                from flowyml.storage.sql import SQLMetadataStore

                identity = {}
                if self.files and isinstance(self.store, (SQLMetadataStore, RemoteMetadataStore)):
                    identity["run_file_id"] = self.files.get("run_file_id")
                    if isinstance(self.store, RemoteMetadataStore):
                        identity["project"] = self.files.get("project") or ""
                state = (
                    self.store.get_run_status(self.run_id, start_time=self.start_time, **identity)
                    if guarded
                    else self.store.get_run_status(self.run_id)
                )
                if guarded and state is None:
                    self.superseded = True
                if self.superseded or state in {"stopping", "stopped", "cancelling", "cancelled"}:
                    self.signal.set()
            except Exception:
                logging.getLogger(__name__).debug("Local stop status unavailable for %s", self.run_id)
        return not self.superseded

    def requested(self):
        if not self.signal.is_set():
            self.owns_attempt()
        if self.parent and self.parent.requested():
            self.signal.set()
        return self.signal.is_set()


@contextlib.contextmanager
def local_stop_scope(store, run_id, start_time, *, files=None):
    request = _RunStop(store, run_id, start_time, _local_stop.get(), files)
    if request.parent:
        request.parent.nested.set()
    token = _local_stop.set(request)
    try:
        yield request
    finally:
        _local_stop.reset(token)
        if request.parent:
            request.parent.nested.clear()


def stop_requested():
    request = _local_stop.get()
    return bool(request and request.requested())


def local_attempt(run_id):
    request = _local_stop.get()
    return request if request and request.run_id == run_id else None


def _call_monitored(monitor, function, kwargs):
    if monitor._cancel_requested.is_set():
        raise StopExecution
    return function(**kwargs)


def _record_local_outcome(method):
    @wraps(method)
    def execute(executor, step, *args, **kwargs):
        scope = _local_stop.get()
        if scope is None:
            return method(executor, step, *args, **kwargs)
        started = time.monotonic()
        try:
            if scope.on_step_start:
                scope.on_step_start(step.name)
            result = method(executor, step, *args, **kwargs)
        except KeyboardInterrupt:
            scope.outcomes[step.name] = ExecutionResult(
                step.name,
                success=False,
                stopped=True,
                error="Execution interrupted by user",
                duration_seconds=time.monotonic() - started,
            )
            raise
        scope.outcomes[step.name] = result
        return result

    return execute


def _async_raise(tid, exctype):
    """Raises an exception in the threads with id tid"""
    if not inspect.isclass(exctype):
        raise TypeError("Only types can be raised (not instances)")
    res = ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_long(tid), ctypes.py_object(exctype))
    if res == 0:
        raise ValueError("invalid thread id")
    if res != 1:
        # """if it returns a number greater than one, you're in trouble,
        # and you should call it again with exc=NULL to revert the effect"""
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_long(tid), None)
        raise SystemError("PyThreadState_SetAsyncExc failed")


class _StepStream:
    """Tee writes only from a step's own execution context."""

    def __init__(self, stream):
        from contextvars import ContextVar

        self.stream = stream
        self.capture = ContextVar("flowyml_log_capture", default=None)
        self.users = 0
        # Console logging handlers often bind stderr before a pipeline starts.
        # Route only those streams through the same context-local tee.
        root = logging.getLogger()
        loggers = [root, *root.manager.loggerDict.copy().values()]
        self.handlers = []
        for logger in loggers:
            if isinstance(logger, logging.Logger):
                for handler in logger.handlers:
                    if isinstance(handler, logging.StreamHandler) and vars(handler).get("stream") is stream:
                        handler.setStream(self)
                        self.handlers.append(handler)

    def restore(self):
        for handler in self.handlers:
            if handler.stream is self:
                handler.setStream(self.stream)
        self.handlers.clear()

    def write(self, text):
        target = self.capture.get()
        if target is not None:
            target.write(text)
        return self.stream.write(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


_stream_lock = threading.Lock()


@contextlib.contextmanager
def _capture_streams(capture):
    streams = []
    with _stream_lock:
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if not isinstance(stream, _StepStream):
                stream = _StepStream(stream)
                setattr(sys, name, stream)
            stream.users += 1
            streams.append((name, stream, stream.capture.set(capture)))
    try:
        yield
    finally:
        with _stream_lock:
            for name, stream, token in streams:
                stream.capture.reset(token)
                stream.users -= 1
                if not stream.users:
                    stream.restore()
                    if getattr(sys, name) is stream:
                        setattr(sys, name, stream.stream)


class LogCapture:
    """Context manager to capture stdout/stderr for streaming to the server."""

    def __init__(self):
        self._buffer = []
        self._lock = threading.Lock()

    def write(self, text):
        if text:
            with self._lock:
                self._buffer.append(text)

    def flush(self):
        pass

    def get_and_clear(self) -> list[str]:
        with self._lock:
            lines = self._buffer[:]
            self._buffer.clear()
            return lines


class MonitorThread(threading.Thread):
    """Background thread that sends heartbeats and flushes logs to the server."""

    def __init__(
        self,
        run_id: str,
        step_name: str,
        target_tid: int,
        log_capture: LogCapture | None = None,
        interval: int = 5,
    ):
        super().__init__(daemon=True)
        self.run_id = run_id
        self.step_name = step_name
        self.target_tid = target_tid
        self.log_capture = log_capture
        self.interval = interval
        self._stop_event = threading.Event()
        self._cancel_requested = threading.Event()
        self._run_stop = _local_stop.get()
        self.run_files = self._run_stop.files if self._run_stop else None
        self.callback_fields = {"run_start_time": self._run_stop.start_time} if self._run_stop else {}
        if self.run_files and self.run_files.get("run_file_id"):
            self.callback_fields["run_file_id"] = self.run_files["run_file_id"]
        project = (self.run_files or {}).get("project")
        self.project_query = "?" + urlencode({"project": project}) if project else ""
        self.guard_user_call = False
        # Get UI server URL from configuration (supports env vars, config, centralized deployments)
        try:
            from flowyml.ui.utils import get_ui_server_url

            self.api_url = get_ui_server_url()
        except Exception:
            # Fallback to environment variable or default
            self.api_url = os.getenv("FLOWYML_SERVER_URL", "http://localhost:8080")
        self.step_url = (
            f"{self.api_url.rstrip('/')}/api/runs/{quote(run_id, safe='')}/steps/{quote(step_name, safe='')}"
        )

    def stop(self, error: str | None = None):
        """Stop the monitor thread.

        Args:
            error: Optional error message to send as final log entry
        """
        self._final_error = error
        self._stop_event.set()

    def _flush_logs(self, level: str = "INFO"):
        """Send captured logs to the server."""
        if not self.log_capture:
            return

        lines = self.log_capture.get_and_clear()
        if not lines:
            return
        if self._run_stop and not self._run_stop.owns_attempt():
            return

        content = "".join(lines)
        from flowyml.utils.config import get_config
        from flowyml.utils.run_logs import step_log_path

        with contextlib.suppress(OSError):
            path = step_log_path(get_config().runs_dir, self.run_id, self.step_name, worker=True, run=self.run_files)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(content)
        with contextlib.suppress(Exception):
            requests.post(
                f"{self.step_url}/logs{self.project_query}",
                json={
                    "content": content,
                    "level": level,
                    "timestamp": datetime.now().isoformat(),
                    **self.callback_fields,
                },
                timeout=2,
            )

    def _send_error(self, error: str):
        """Send error message to the server."""
        if self._run_stop and not self._run_stop.owns_attempt():
            return
        with contextlib.suppress(Exception):
            requests.post(
                f"{self.step_url}/logs{self.project_query}",
                json={
                    "content": f"ERROR: {error}",
                    "level": "ERROR",
                    "timestamp": datetime.now().isoformat(),
                    **self.callback_fields,
                },
                timeout=2,
            )

    def _interrupt(self):
        self._cancel_requested.set()
        if self._run_stop:
            self._run_stop.signal.set()
            if self._run_stop.nested.is_set():
                return
        if self._stop_event.is_set():
            return
        if self.guard_user_call:
            # A late heartbeat must never interrupt result persistence, retries or the next
            # step on a reused thread. Nested local pipelines have their own active monitor.
            frame = sys._current_frames().get(self.target_tid)
            while frame is not None and frame.f_code is not _call_monitored.__code__:
                frame = frame.f_back
            if frame is None or frame.f_locals.get("monitor") is not self:
                return
        _async_raise(self.target_tid, StopExecution)

    def run(self):
        process = None
        while not self._stop_event.is_set():
            try:
                if self._run_stop and self._run_stop.requested():
                    self._interrupt()
                    break
                # Collect metrics
                first_sample = process is None
                if first_sample:
                    process = psutil.Process()
                with process.oneshot():
                    cpu_percent = process.cpu_percent(interval=None)
                    memory_info = process.memory_info()
                    memory_mb = memory_info.rss / 1024 / 1024

                # Send heartbeat with metrics
                response = requests.post(
                    f"{self.step_url}/heartbeat{self.project_query}",
                    json={
                        "step_name": self.step_name,
                        "status": "running",
                        **self.callback_fields,
                        "metrics": {
                            **({} if first_sample else {"cpu_percent": cpu_percent}),
                            "memory_mb": memory_mb,
                            "timestamp": datetime.now().isoformat(),
                        },
                    },
                    timeout=2,
                )
                if response.status_code == 200:
                    data = response.json()
                    if data.get("action") == "stop":
                        self._interrupt()
                        break
            except Exception:
                pass  # Ignore heartbeat failures

            # Flush logs
            self._flush_logs()

            self._stop_event.wait(self.interval)

        # Include the traceback in the same durable stream as the worker output.
        if self.log_capture and getattr(self, "_final_error", None):
            self.log_capture.write(f"\n{self._final_error}\n")
        self._flush_logs()

        # Send error if there was one
        if not self.log_capture and getattr(self, "_final_error", None):
            self._send_error(self._final_error)


# Keep HeartbeatThread as an alias for backwards compatibility
HeartbeatThread = MonitorThread


@dataclass
class ExecutionResult:
    """Result of step execution."""

    step_name: str
    success: bool
    output: Any = None
    error: str | None = None
    duration_seconds: float = 0.0
    cached: bool = False
    skipped: bool = False
    artifact_uri: str | None = None
    retries: int = 0
    timestamp: datetime = None
    stopped: bool = False
    artifact_uris: dict[str, str] = field(default_factory=dict)
    telemetry: dict[str, float] = field(default_factory=dict)

    @property
    def status(self):
        if self.skipped:
            return "skipped"
        if self.stopped:
            return "stopped"
        if self.cached:
            return "cached"
        return "completed" if self.success else "failed"

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.now()


def _worker_resources(cpu_start: float, wall_start: float) -> dict[str, float]:
    """Measure the worker process over this execution interval, including retries."""
    cpu = max(0.0, time.process_time() - cpu_start)
    elapsed = time.perf_counter() - wall_start
    result = {"process_cpu_seconds": cpu, "sampled_at": time.time()}
    if elapsed > 0:
        result["average_cpu_percent"] = 100 * cpu / elapsed
    with contextlib.suppress(psutil.Error, OSError):
        result["memory_mb"] = psutil.Process().memory_info().rss / (1024 * 1024)
    return result


def _materialize_step_outputs(step, value, store, run_id, project):
    """Persist each named output, retaining the aggregate URI for existing callers."""
    from flowyml.assets.base import Asset
    from flowyml.core.step import named_outputs
    from flowyml.storage.artifacts import LocalArtifactStore

    uris = {}
    if not run_id or value is None or not callable(getattr(store, "materialize", None)):
        return None, uris
    outputs = named_outputs(step.outputs, value) if step.outputs else {f"{step.name}_output": value}
    local_bundles = getattr(type(store), "materialize", None) is LocalArtifactStore.materialize
    scope = local_attempt(run_id) if local_bundles else None
    attempt = {"run_start_time": scope.start_time} if scope else {}

    def save(name, obj, *, aggregate=False):
        try:
            if aggregate and local_bundles:
                location = store.materialize_aggregate(
                    obj=obj,
                    name=name,
                    run_id=run_id,
                    step_name=step.name,
                    project_name=project,
                    outputs=outputs,
                    uris=uris,
                    **attempt,
                )
            else:
                location = store.materialize(
                    obj=obj,
                    name=name,
                    run_id=run_id,
                    step_name=step.name,
                    project_name=project,
                    **attempt,
                )
            return str(location) if location else None
        except Exception as exc:
            logging.getLogger(__name__).warning("Could not materialize %s.%s: %s", step.name, name, exc)
            return None

    for name, obj in outputs.items():
        if obj is None or isinstance(obj, Asset) and not obj.upload:
            continue
        uri = save(name, obj)
        if uri:
            uris[name] = uri
    if len(step.outputs) <= 1:
        return next(iter(uris.values()), None), uris
    # Keep a multi-output result reloadable in its original shape. Respect
    # individual assets that opted out of storage, including inside the aggregate.
    if any(isinstance(obj, Asset) and not obj.upload for obj in outputs.values()):
        return None, uris
    aggregate = "output"
    while aggregate in outputs:
        aggregate = "_" + aggregate
    return save(aggregate, value, aggregate=True), uris


class Executor:
    """Base executor for running pipeline steps."""

    def execute_step(
        self,
        step,
        inputs: dict[str, Any],
        context_params: dict[str, Any],
        cache_store: Any | None = None,
        artifact_store: Any | None = None,
        run_id: str | None = None,
        project_name: str = "default",
        all_outputs: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        """Execute a single step.

        Args:
            step: Step to execute
            inputs: Input data for the step
            context_params: Parameters from context
            cache_store: Cache store for caching
            artifact_store: Artifact store for logging results
            run_id: Unique ID for this pipeline run
            project_name: Name of the project
            all_outputs: Collection of all step outputs for conditional evaluation

        Returns:
            ExecutionResult with output or error
        """
        raise NotImplementedError

    def execute_step_group(
        self,
        step_group,  # StepGroup
        inputs: dict[str, Any],
        context: Any | None = None,  # Context object for per-step injection
        context_params: dict[str, Any] | None = None,  # Deprecated: use context instead
        cache_store: Any | None = None,
        artifact_store: Any | None = None,
        run_id: str | None = None,
        project_name: str = "default",
    ) -> list[ExecutionResult]:
        """Execute a group of steps together.

        Args:
            step_group: StepGroup to execute
            inputs: Input data available to the group
            context: Context object for per-step parameter injection (preferred)
            context_params: Parameters from context (deprecated, use context instead)
            cache_store: Cache store for caching
            artifact_store: Artifact store for materialization
            run_id: Run identifier
            project_name: Project name

        Returns:
            List of ExecutionResult (one per step)
        """
        raise NotImplementedError


class LocalExecutor(Executor):
    """Local executor - runs steps in the current process."""

    @_record_local_outcome
    def execute_step(
        self,
        step,
        inputs: dict[str, Any],
        context_params: dict[str, Any],
        cache_store: Any | None = None,
        artifact_store: Any | None = None,
        run_id: str | None = None,
        project_name: str = "default",
        all_outputs: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        """Execute step locally with retry, caching, and materialization.

        Args:
            step: Step to execute
            inputs: Input data for the step
            context_params: Parameters from context
            cache_store: Cache store for caching
            artifact_store: Artifact store for logging results
            run_id: Unique ID for this pipeline run
            project_name: Name of the project
            all_outputs: Collection of all step outputs for conditional evaluation

        Returns:
            ExecutionResult with output or error
        """
        start_time = time.time()
        cpu_start, wall_start = time.process_time(), time.perf_counter()
        if stop_requested():
            return ExecutionResult(step_name=step.name, success=False, skipped=True, stopped=True)

        # Check condition
        if step.condition:
            try:
                # Prepare kwargs for condition: inputs + context_params + all_outputs
                sig = inspect.signature(step.condition)
                kwargs = {**context_params}

                # Add all outputs so far (paths like 'data/processed')
                if all_outputs:
                    kwargs.update(all_outputs)
                    # Also flatten dict outputs to allow access to keys like 'quality_score'
                    for val in all_outputs.values():
                        if isinstance(val, dict):
                            kwargs.update({k: v for k, v in val.items() if k not in kwargs})

                # Add direct inputs (might override all_outputs if paths match)
                kwargs.update(inputs)

                # Filter kwargs to only what condition accepts
                cond_kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}

                should_run = step.condition(**cond_kwargs)

                if not should_run:
                    duration = time.time() - start_time
                    return ExecutionResult(
                        step_name=step.name,
                        success=True,
                        output=None,  # Skipped steps produce None
                        duration_seconds=duration,
                        skipped=True,
                    )
            except StopExecution:
                return ExecutionResult(
                    step_name=step.name,
                    success=False,
                    stopped=True,
                    error="Execution stopped by user",
                    duration_seconds=time.time() - start_time,
                )
            except Exception as e:
                # If condition check fails, treat as step failure
                duration = time.time() - start_time
                return ExecutionResult(
                    step_name=step.name,
                    success=False,
                    error=f"Condition check failed: {str(e)}",
                    duration_seconds=duration,
                )

        # Check cache
        cache_key = None
        if cache_store and step.cache:
            cache_key = step.get_cache_key(inputs, context_params=context_params)
            cached_result = cache_store.get(cache_key) if cache_key is not None else None

            if cached_result is not None:
                scope = local_attempt(run_id)
                if scope and not scope.owns_attempt():
                    return ExecutionResult(
                        step_name=step.name,
                        success=False,
                        stopped=True,
                        error="Execution attempt was replaced",
                    )
                artifact_uri, artifact_uris = _materialize_step_outputs(
                    step,
                    cached_result,
                    artifact_store,
                    run_id,
                    project_name,
                )
                duration = time.time() - start_time
                return ExecutionResult(
                    step_name=step.name,
                    success=True,
                    output=cached_result,
                    duration_seconds=duration,
                    cached=True,
                    artifact_uri=artifact_uri,
                    artifact_uris=artifact_uris,
                    telemetry=_worker_resources(cpu_start, wall_start),
                )

        # Execute with retry
        max_retries = step.retry
        last_error = None
        retries = 0

        for attempt in range(max_retries + 1):
            if attempt and stop_requested():
                return ExecutionResult(
                    step_name=step.name,
                    success=False,
                    stopped=True,
                    error="Execution stopped by user",
                    duration_seconds=time.time() - start_time,
                    retries=retries,
                )
            retries = attempt
            try:
                # Prepare arguments
                kwargs = {**inputs, **context_params}

                # Execute step
                monitor_thread = None
                log_capture = None
                failure = None
                try:
                    # Start monitoring thread with log capture if run_id is present
                    if run_id:
                        log_capture = LogCapture()
                        monitor_thread = MonitorThread(
                            run_id=run_id,
                            step_name=step.name,
                            target_tid=threading.get_ident(),
                            log_capture=log_capture,
                        )
                        monitor_thread.guard_user_call = True
                        monitor_thread.start()

                    # Filter kwargs to only what the function accepts
                    func_sig = inspect.signature(step.func)
                    # Handle *args/**kwargs if needed, but for now strict matching is safer for steps
                    filtered_kwargs = {k: v for k, v in kwargs.items() if k in func_sig.parameters}

                    with _capture_streams(log_capture) if log_capture else contextlib.nullcontext():
                        result = (
                            _call_monitored(monitor_thread, step.func, filtered_kwargs)
                            if monitor_thread
                            else step.func(**filtered_kwargs)
                        )
                except StopExecution:
                    duration = time.time() - start_time
                    return ExecutionResult(
                        step_name=step.name,
                        success=False,
                        error="Execution stopped by user",
                        stopped=True,
                        duration_seconds=duration,
                        retries=retries,
                    )
                except Exception:
                    failure = traceback.format_exc()
                    raise
                finally:
                    if monitor_thread:
                        monitor_thread.stop(error=failure)
                        monitor_thread.join()

                attempt_scope = local_attempt(run_id)
                if attempt_scope and not attempt_scope.owns_attempt():
                    return ExecutionResult(
                        step_name=step.name,
                        success=False,
                        stopped=True,
                        error="Execution attempt was replaced",
                        duration_seconds=time.time() - start_time,
                        retries=retries,
                    )

                artifact_uri, artifact_uris = _materialize_step_outputs(
                    step,
                    result,
                    artifact_store,
                    run_id,
                    project_name,
                )

                # Type-based artifact routing
                routing_result = None
                try:
                    from flowyml.core.routing import route_artifact, should_route

                    if should_route(result):
                        # Get return type annotation if available
                        return_type = None
                        try:
                            from flowyml.core.routing import get_step_return_type

                            return_type = get_step_return_type(step.func)
                        except Exception:
                            pass

                        routing_result = route_artifact(
                            output=result,
                            step_name=step.name,
                            run_id=run_id or "local",
                            return_type=return_type,
                            project_name=project_name,
                        )
                        if routing_result and routing_result.store_uri:
                            artifact_uri = routing_result.store_uri
                except ImportError:
                    pass  # Routing module not available
                except Exception:
                    pass  # Routing failed, continue with normal flow

                # Auto-register in artifact catalog for lineage tracking
                try:
                    from flowyml.storage.catalog.manager import ArtifactCatalog

                    catalog = ArtifactCatalog()
                    catalog.register(
                        name=f"{step.name}_output",
                        artifact_type=type(result).__name__,
                        data=result,
                        source_step=step.name,
                        source_pipeline=project_name,
                        source_run_id=run_id or "local",
                    )
                except ImportError:
                    pass  # Catalog not available
                except Exception:
                    pass  # Catalog registration failed, don't block execution

                # Cache result
                if cache_key is not None:
                    cache_store.set_value(
                        cache_key,
                        result,
                        step.name,
                        step.get_code_hash(),
                    )

                duration = time.time() - start_time
                return ExecutionResult(
                    step_name=step.name,
                    success=True,
                    output=result,
                    duration_seconds=duration,
                    retries=retries,
                    artifact_uri=artifact_uri,
                    artifact_uris=artifact_uris,
                    telemetry=_worker_resources(cpu_start, wall_start),
                )

            except Exception as e:
                last_error = str(e)
                error_traceback = traceback.format_exc()

                if attempt < max_retries:
                    # Wait before retry (exponential backoff)
                    wait_time = 2**attempt
                    if _local_stop.get() is None:
                        time.sleep(wait_time)
                    else:
                        for _ in range(wait_time):
                            if stop_requested():
                                break
                            time.sleep(1)
                    continue

                duration = time.time() - start_time
                return ExecutionResult(
                    step_name=step.name,
                    success=False,
                    error=f"{last_error}\n{error_traceback}",
                    duration_seconds=duration,
                    retries=retries,
                    telemetry=_worker_resources(cpu_start, wall_start),
                )

        # Should never reach here
        duration = time.time() - start_time
        return ExecutionResult(
            step_name=step.name,
            success=False,
            error=last_error,
            duration_seconds=duration,
            retries=retries,
        )

    def execute_step_group(
        self,
        step_group,  # StepGroup from step_grouping module
        inputs: dict[str, Any],
        context: Any | None = None,  # Context object for per-step injection
        context_params: dict[str, Any] | None = None,  # Deprecated: use context instead
        cache_store: Any | None = None,
        artifact_store: Any | None = None,
        run_id: str | None = None,
        project_name: str = "default",
    ) -> list[ExecutionResult]:
        """Execute a group of steps together in the same environment.

        For local execution, steps execute sequentially but share the same process.

        Args:
            step_group: StepGroup containing steps to execute
            inputs: Input data available to the group
            context: Context object for per-step parameter injection (preferred)
            context_params: Parameters from context (deprecated, use context instead)
            cache_store: Cache store for caching
            artifact_store: Artifact store for materialization
            run_id: Run identifier
            project_name: Project name

        Returns:
            List of ExecutionResult (one per step in execution order)
        """
        results: list[ExecutionResult] = []
        step_outputs = dict(inputs)  # Copy initial inputs

        # Execute steps in their defined order
        for step_name in step_group.execution_order:
            # Find the step object
            step = next(s for s in step_group.steps if s.name == step_name)

            # Prepare inputs for this step - map input names to function parameters
            step_inputs = {}

            # Get function signature to properly map inputs to parameters
            sig = inspect.signature(step.func)
            params = list(sig.parameters.values())
            # Filter out self/cls
            params = [p for p in params if p.name not in ("self", "cls")]
            assigned_params = set()

            if step.inputs:
                for i, input_name in enumerate(step.inputs):
                    if input_name not in step_outputs:
                        continue

                    val = step_outputs[input_name]

                    # Check if input name matches a parameter directly
                    param_match = next((p for p in params if p.name == input_name), None)

                    if param_match:
                        step_inputs[param_match.name] = val
                        assigned_params.add(param_match.name)
                    elif i < len(params):
                        # Positional fallback - use the parameter at the same position
                        target_param = params[i]
                        if target_param.name not in assigned_params:
                            step_inputs[target_param.name] = val
                            assigned_params.add(target_param.name)

            # Auto-map parameters from available outputs by name
            for param in params:
                if param.name in step_outputs and param.name not in step_inputs:
                    step_inputs[param.name] = step_outputs[param.name]
                    assigned_params.add(param.name)

            # Inject context parameters for this specific step
            if context is not None:
                # Use context object to inject params per step
                step_context_params = context.inject_params(step.func)
            elif context_params is not None:
                # Fallback to provided context_params (backward compatibility)
                step_context_params = context_params
            else:
                step_context_params = {}

            # Execute this step
            result = self.execute_step(
                step=step,
                inputs=step_inputs,
                context_params=step_context_params,
                cache_store=cache_store,
                artifact_store=artifact_store,
                run_id=run_id,
                project_name=project_name,
            )

            results.append(result)

            # If step failed, stop group execution
            if not result.success:
                # Mark remaining steps as skipped
                current_index = step_group.execution_order.index(step_name)
                remaining_steps = step_group.execution_order[current_index + 1 :]

                for remaining_name in remaining_steps:
                    skip_result = ExecutionResult(
                        step_name=remaining_name,
                        success=True,  # Set to True since skipped steps technically don't fail
                        error="Skipped because the run stopped"
                        if result.stopped
                        else "Skipped due to earlier failure in group",
                        skipped=True,
                    )
                    results.append(skip_result)
                break

            # Store outputs for next steps in group
            if not result.skipped and (result.output is not None or step.outputs):
                from flowyml.core.step import named_outputs

                step_outputs.update(named_outputs(step.outputs, result.output))

        return results


class DistributedExecutor(Executor):
    """Distributed executor - runs steps on remote workers.
    (Placeholder for future implementation).
    """

    def __init__(self, worker_pool_size: int = 4):
        self.worker_pool_size = worker_pool_size

    def execute_step(
        self,
        step,
        inputs: dict[str, Any],
        context_params: dict[str, Any],
        cache_store: Any | None = None,
        artifact_store: Any | None = None,
        run_id: str | None = None,
        project_name: str = "default",
        all_outputs: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        """Execute step in distributed manner.

        Args:
            step: Step to execute
            inputs: Input data for the step
            context_params: Parameters from context
            cache_store: Cache store for caching
            artifact_store: Artifact store for logging results
            run_id: Unique ID for this pipeline run
            project_name: Name of the project
            all_outputs: Collection of all step outputs for conditional evaluation

        Returns:
            ExecutionResult with output or error
        """
        # Placeholder - would use Ray, Dask, or similar
        # For now, fall back to local execution
        local_executor = LocalExecutor()
        return local_executor.execute_step(
            step,
            inputs,
            context_params,
            cache_store,
            artifact_store,
            run_id,
            project_name,
            all_outputs,
        )

    def execute_step_group(
        self,
        step_group,  # StepGroup
        inputs: dict[str, Any],
        context: Any | None = None,  # Context object for per-step injection
        context_params: dict[str, Any] | None = None,  # Deprecated: use context instead
        cache_store: Any | None = None,
        artifact_store: Any | None = None,
        run_id: str | None = None,
        project_name: str = "default",
    ) -> list[ExecutionResult]:
        """Execute step group in distributed manner.

        Args:
            step_group: StepGroup to execute
            inputs: Input data available to the group
            context: Context object for per-step parameter injection (preferred)
            context_params: Parameters from context (deprecated, use context instead)
            cache_store: Cache store for caching
            artifact_store: Artifact store for materialization
            run_id: Run identifier
            project_name: Project name

        Returns:
            List of ExecutionResult (one per step)
        """
        # Placeholder - in real implementation, would send entire group to remote worker
        # For now, fall back to local execution
        local_executor = LocalExecutor()
        return local_executor.execute_step_group(
            step_group=step_group,
            inputs=inputs,
            context=context,
            context_params=context_params,
            cache_store=cache_store,
            artifact_store=artifact_store,
            run_id=run_id,
            project_name=project_name,
        )
