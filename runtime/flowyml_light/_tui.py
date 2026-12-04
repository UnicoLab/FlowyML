"""Optional Textual inspector for a running local Python job."""

import time
from pathlib import Path

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import DataTable, Footer, Header, RichLog, Static

COLORS = {
    "running": "bold cyan",
    "completed": "green",
    "cached": "magenta",
    "retrying": "yellow",
    "failed": "bold red",
    "skipped": "dim",
    "pending": "dim",
}


def _preview(value):
    if isinstance(value, dict):
        names = list(value)[:5]
        fields = [f"{k}={value[k]}" if type(value[k]) in (int, float, bool) else str(k) for k in names]
        return f"{len(value)} keys · " + ", ".join(fields)[:100]
    if isinstance(value, (list, tuple, str, bytes)):
        return f"{type(value).__name__} · {len(value)} items"
    if value is None or type(value) in (bool, int, float):
        return str(value)
    return type(value).__name__


class JobApp(App):
    TITLE = "FlowyML Light"
    BINDINGS = [("r", "rerun", "Run again"), ("q", "close_job", "Close")]
    CSS = """
    Screen { background: $surface; }
    Header { background: $primary-darken-2; }
    #progress { height: 3; content-align: left middle; padding: 0 2; background: $panel; }
    #body { height: 3fr; }
    #steps { width: 3fr; height: 1fr; min-width: 24; border: round $primary; }
    #ports { width: 2fr; min-width: 20; border: round $secondary; padding: 0 1; }
    #log { height: 1fr; min-height: 4; border: round $primary-darken-2; }
    """

    def __init__(self, job, inputs, cache_dir, observer=None, *, context=None):
        super().__init__()
        self.job = job
        self.job_inputs = inputs
        self.cache_dir = cache_dir
        self.job_context = context
        self.observer = observer
        self.ordered = [node.step for node in job.dag.topological_sort()]
        self.outcome = None
        self.failure = None
        self.latest = {}
        self.artifacts = dict(inputs)
        self.started = {}
        self.busy = False
        self.sub_title = job.name

    def compose(self) -> ComposeResult:
        yield Header(icon="≈")
        yield Static(id="progress")
        with Horizontal(id="body"):
            yield DataTable(id="steps", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="ports"):
                yield Static(id="detail", markup=False)
        yield RichLog(id="log", wrap=True, max_lines=500, markup=False)
        yield Footer()

    def on_mount(self):
        table = self.query_one(DataTable)
        table.border_title = "Steps"
        self.query_one("#ports").border_title = "Step inspector"
        self.query_one(RichLog).border_title = "Run log"
        for column, width in (("Step", None), ("Status", 10), ("Time", 8), ("Retries", 7)):
            table.add_column(column, key=column, width=width)
        for item in self.ordered:
            table.add_row(Text(item.name), "pending", "—", "0", key=item.name)
        table.focus()
        self.begin_capture_print(self)
        self.set_interval(0.25, self._tick)
        self.action_rerun()

    def action_rerun(self):
        if self.busy:
            return
        self.busy = True
        self.outcome = self.failure = None
        self.latest.clear()
        self.artifacts = dict(self.job_inputs)
        self.started.clear()
        table = self.query_one(DataTable)
        for item in self.ordered:
            table.update_cell(item.name, "Status", "pending")
            table.update_cell(item.name, "Time", "—")
            table.update_cell(item.name, "Retries", "0")
        self.query_one(RichLog).clear()
        self._refresh_detail()
        self._execute()

    @work(thread=True)
    def _execute(self):
        def observe(event):
            self.call_from_thread(self._update_step, event)
            if self.observer:
                self.observer(event)

        try:
            result = self.job.run(self.job_inputs, cache_dir=self.cache_dir, on_event=observe, context=self.job_context)
        except BaseException as exc:
            self.call_from_thread(self._finished, None, exc)
        else:
            self.call_from_thread(self._finished, result, None)

    def _finished(self, result, error):
        self.outcome, self.failure, self.busy = result, error, False
        self._tick()
        self._refresh_detail()

    def _update_step(self, event):
        self.latest[event.name] = event
        self.artifacts.update(event.outputs)
        self.started.setdefault(event.name, time.monotonic() - event.duration_seconds)
        table = self.query_one(DataTable)
        table.update_cell(event.name, "Status", Text(event.status, style=COLORS[event.status]))
        table.update_cell(event.name, "Retries", str(event.retries))
        table.update_cell(event.name, "Time", f"{event.duration_seconds:.2f}s")
        log = Text(f"{event.name}  {event.status}", style=COLORS[event.status])
        if event.detail:
            log.append("\n" + event.detail)
        self.query_one(RichLog).write(log)
        self._tick()
        self._refresh_detail()

    def _tick(self):
        complete = sum(e.status in {"completed", "cached", "skipped"} for e in self.latest.values())
        cached = sum(e.cached for e in self.latest.values())
        state = "Running" if self.busy else ("Failed" if self.failure else "Finished")
        self.query_one("#progress", Static).update(
            Text(f"{state}    {complete}/{len(self.ordered)} steps    {cached} cached"),
        )
        for name, event in self.latest.items():
            if self.busy and event.status in ("running", "retrying"):
                self.query_one(DataTable).update_cell(
                    name,
                    "Time",
                    f"{time.monotonic() - self.started[name]:.2f}s",
                )

    @on(DataTable.RowHighlighted)
    def _refresh_detail(self):
        if not self.ordered:
            return
        item = self.ordered[self.query_one(DataTable).cursor_row]
        lines = [item.name, f"Retries {item.retry} · Cache {'on' if item.cache else 'off'}"]
        if item.timeout is not None:
            lines.append(f"Timeout {item.timeout:g}s")
        if code := getattr(item.func, "__code__", None):
            lines.append(f"{Path(code.co_filename).name}:{code.co_firstlineno}")
        for label, ports in (("Outputs", item.outputs), ("Inputs", item.inputs)):
            lines.extend(["", label])
            if not ports:
                lines.append("  —")
            for port in ports:
                kind = port.kind + (f" · {port.python_type.__name__}" if port.python_type else "")
                lines.append(f"  {port.name}   {kind}")
                if port.description:
                    lines.append("  " + port.description)
                if port.name in self.artifacts:
                    lines.append("  " + _preview(self.artifacts[port.name]))
        keys = self.job.context.keys() | (set(self.job_context.keys()) if self.job_context is not None else set())
        if params := item.context_parameters(keys):
            lines.extend(["", "Context", "  " + ", ".join(params)])
        if item.tags:
            lines.extend(["", "Tags", "  " + ", ".join(f"{k}={v}" for k, v in item.tags.items())])
        if item.resources or item.execution_group:
            lines.extend(
                [
                    "",
                    f"Resources {item.resources or 'local'} · Group {item.execution_group or 'default'}",
                ],
            )
        if (event := self.latest.get(item.name)) and event.detail:
            lines.extend(["", event.detail])
        self.query_one("#detail", Static).update(Text("\n".join(lines)))

    def on_print(self, event: events.Print):
        if event.text.rstrip():
            self.query_one(RichLog).write(Text(event.text.rstrip()))

    def action_close_job(self):
        if self.busy:
            self.notify("The job is still running.")
        else:
            self.exit()

    async def action_quit(self):
        self.action_close_job()
