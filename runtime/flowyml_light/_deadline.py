"""Per-attempt time limits without leaving a timed-out function running in a worker."""

import signal
import sys
import threading
import time
from contextlib import contextmanager


@contextmanager
def deadline(seconds, name):
    if seconds is None:
        yield
        return
    end = time.monotonic() + seconds

    def expired(*_):
        raise TimeoutError(f"Step {name!r} exceeded its {seconds:g}s timeout")

    timer = (
        hasattr(signal, "setitimer")
        and threading.current_thread() is threading.main_thread()
        and signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    )
    trace = sys.gettrace()

    def check(frame, event, arg):
        if time.monotonic() >= end:
            expired()
        return check

    if timer:
        handler = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, seconds)
    elif trace is None:
        sys.settrace(check)
    try:
        yield
        if time.monotonic() >= end:
            expired()
    finally:
        if timer:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, handler)
        elif trace is None:
            sys.settrace(None)
