"""Terminal entry points with a streaming fallback for small installs and redirected jobs."""

import os
import sys


def run_with_display(job, inputs, cache_dir, on_event=None, *, context=None):
    interactive = (
        sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty() and os.environ.get("TERM") != "dumb"
    )
    if interactive:
        try:
            from ._tui import JobApp
        except ModuleNotFoundError as exc:
            if exc.name != "textual":
                raise
            print(
                "Live step log · Install flowyml-light[tui] for the interactive inspector.",
                file=sys.stderr,
            )
        else:
            app = JobApp(job, inputs, cache_dir, on_event, context=context)
            app.run()
            if app.failure is not None:
                raise app.failure
            if app.outcome is None:
                raise KeyboardInterrupt
            return app.outcome

    def show(event):
        prefix = f"{event.name}  {event.status}"
        detail = event.detail.splitlines()[-1] if event.detail else ""
        print(
            f"{prefix}  {event.duration_seconds:.3f}s  {detail}".rstrip(),
            file=sys.stderr,
            flush=True,
        )
        if on_event:
            on_event(event)

    return job.run(inputs, cache_dir=cache_dir, on_event=show, context=context)
