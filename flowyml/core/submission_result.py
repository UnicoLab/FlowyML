"""Submission result for async pipeline execution."""

import math
import time
from collections.abc import Callable
from concurrent.futures import Future, wait
from contextvars import copy_context
from threading import TIMEOUT_MAX, Lock, Thread
from typing import Any

from flowyml.core.execution_status import TERMINAL_RUN_STATES, UNSUCCESSFUL_RUN_STATES
from flowyml.ui.backend.provider_errors import FollowReadErrors


class SubmissionResult:
    """A submitted job that callers can wait for and reconnect to in this process."""

    def __init__(
        self,
        job_id: str,
        wait_for_completion: Callable[[], None] | None = None,
        metadata: dict[str, Any] | None = None,
        *,
        poll_status: Callable[[], str] | None = None,
        poll_interval: float = 5,
    ):
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be finite and positive")
        self.job_id = job_id
        self._native_wait = wait_for_completion
        self.metadata = metadata or {}
        self._poll_status = poll_status
        self._poll_interval = poll_interval
        self._lock = Lock()
        self._reading: tuple[Future[str], bool] | None = None

    @property
    def wait_for_completion(self) -> Callable[[], None] | None:
        """The native blocking wait, or the shared status waiter for polling providers."""
        if self._native_wait is not None:
            return self._native_wait
        return self.wait if self._poll_status is not None else None

    @wait_for_completion.setter
    def wait_for_completion(self, callback: Callable[[], None] | None) -> None:
        self._native_wait = callback

    def _timeout(self):
        return TimeoutError(f"Timed out waiting for job {self.job_id}")

    def _observation(self, deadline: float | None) -> tuple[Future[str], bool]:
        with self._lock:
            if self._reading is not None:
                return self._reading
            if deadline is not None and time.monotonic() >= deadline:
                raise self._timeout()
            polling = self._poll_status is not None and (deadline is not None or self._native_wait is None)
            future: Future[str] = Future()
            self._reading = future, polling

        def observe():
            try:
                if polling:
                    state = self._poll_status()
                    if not isinstance(state, str) or not state:
                        raise ValueError(f"Invalid status for job {self.job_id}: {state!r}")
                else:
                    self._native_wait()
                    state = "completed"
            except BaseException as exc:
                future.set_exception(exc)
            else:
                future.set_result(state)

        if deadline is None:
            observe()
        else:
            # One outstanding read per handle, even if a transport outlives its caller.
            try:
                Thread(target=copy_context().run, args=(observe,), daemon=True).start()
            except BaseException as exc:
                future.set_exception(exc)
        return future, polling

    def _release(self, future):
        with self._lock:
            if self._reading is not None and self._reading[0] is future:
                self._reading = None

    def wait(self, timeout: float | None = None) -> None:
        """Wait for success, raising RuntimeError for a failed or cancelled job.

        A finite timeout is a local deadline in seconds. Zero checks for a known
        result. A timed-out job keeps running and the handle can be waited on again.
        """
        if self._native_wait is None and self._poll_status is None:
            raise RuntimeError(f"Cannot wait for job {self.job_id}: no wait function provided")
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError("timeout must be finite and nonnegative")
        deadline = time.monotonic() + timeout if timeout is not None else None
        failures = FollowReadErrors(True)
        while True:
            future, polling = self._observation(deadline)
            if deadline is not None and not future.done():
                remaining = min(TIMEOUT_MAX, max(0.0, deadline - time.monotonic()))
                if not wait((future,), timeout=remaining).done:
                    raise self._timeout()
            try:
                state = future.result()
            except BaseException as exc:
                if future.done():
                    self._release(future)
                if not polling or not isinstance(exc, Exception):
                    raise
                failures.failed("status", exc)
            else:
                if state.lower() in UNSUCCESSFUL_RUN_STATES:
                    raise RuntimeError(f"Job {self.job_id} ended with status {state}")
                if state.lower() in TERMINAL_RUN_STATES:
                    return
                self._release(future)
                failures.succeeded("status")
            delay = self._poll_interval
            if deadline is not None:
                delay = min(delay, deadline - time.monotonic())
                if delay <= 0:
                    raise self._timeout()
            time.sleep(delay)
