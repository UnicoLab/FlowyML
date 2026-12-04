"""Experiment tracking CLI commands."""

from typing import Any
import json


def list_experiments_cmd(
    limit: int = 10,
    pipeline: str | None = None,
    project: str | None = None,
) -> list[dict[str, Any]]:
    """List stored experiments and historical file-only experiments."""
    from flowyml.ui.backend.dependencies import iter_metadata_stores
    from flowyml.ui.backend.project_scope import ProjectRecords
    from flowyml.utils.config import get_config

    records = ProjectRecords(iter_metadata_stores())
    experiments = {(row["project"], row["experiment_id"]): row for row in records.experiments(project, pipeline)}
    for path in get_config().experiments_dir.glob("*.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(row, dict) or not row.get("name"):
            continue
        owner = row.get("project") or None
        if project is not None and owner != (project or None) or pipeline and row.get("pipeline_name") != pipeline:
            continue
        experiments.setdefault((owner, row.get("experiment_id") or row["name"]), row)
    return sorted(experiments.values(), key=lambda row: str(row.get("created_at") or ""), reverse=True)[:limit]


def _experiment_run(run_id, project):
    from flowyml.storage.run_stores import find_stored_run
    from flowyml.tracking.runs import Run
    from flowyml.ui.backend.dependencies import iter_metadata_stores

    row, store = find_stored_run(run_id, iter_metadata_stores(), project=project)
    if row is not None:
        tracked = Run.load(run_id, file_record=row)
    elif project is None:
        tracked = Run.load(run_id)
    else:
        tracked = None
    if row is None and tracked is None:
        raise FileNotFoundError(f"Run {run_id!r} was not found")
    record = tracked.metadata.to_dict() if tracked else {}
    row = row or {}
    metrics = {m["name"]: m["value"] for m in store.get_metrics(run_id)} if store else {}
    return {
        "run_id": run_id,
        "project": row.get("project"),
        "status": row.get("status") or record.get("status"),
        "start_time": row.get("start_time") or record.get("started_at"),
        "duration": row.get("duration")
        if row.get("duration") is not None
        else (tracked.get_duration() if tracked else None),
        "metrics": {**metrics, **(record.get("metrics") or {}), **(row.get("metrics") or {})},
        "parameters": {**(record.get("parameters") or {}), **(row.get("parameters") or {})},
    }


def _duration(run):
    value = run["duration"]
    return f"{value:.2f}s" if value is not None else "N/A"


def compare_runs(run_ids: list[str], projects: tuple[str, ...] = ()) -> str:
    """Compare selected runs. A single project applies to every run."""
    if len(projects) > 1 and len(projects) != len(run_ids):
        raise ValueError("Supply one --project for all runs or one per run ID in order")
    if len(projects) <= 1:
        projects = (projects or (None,)) * len(run_ids)
    runs = [_experiment_run(run_id, project) for run_id, project in zip(run_ids, projects, strict=True)]
    headers = [f"{r['run_id']} ({r['project']})" if r["project"] else r["run_id"] for r in runs]
    lines = ["Run Comparison", f"{'Metric':<30} " + "  ".join(headers)]
    for group in ("metrics", "parameters"):
        names = sorted({key for run in runs for key in run[group]})
        if group == "parameters" and names:
            lines.append("\nParameters")
        for key in names:
            values = [run[group].get(key, "-") for run in runs]
            cells = [f"{v:>12.4f}" if isinstance(v, float) else f"{str(v):>12}" for v in values]
            lines.append(f"{key:<30} " + " ".join(cells))
    lines.append(f"{'Duration':<30} " + " ".join(f"{_duration(run):>12}" for run in runs))
    return "\n".join(lines)


def export_experiment(run_id: str, export_format: str = "html", *, project: str | None = None) -> str:
    """Export a selected experiment run as HTML, JSON or Markdown."""
    from flowyml.utils.config import get_config

    run = _experiment_run(run_id, project)
    if export_format == "json":
        extension, content = "json", json.dumps(run, indent=2, ensure_ascii=False)
    elif export_format == "markdown":
        extension, content = "md", generate_markdown_report(run)
    elif export_format == "html":
        extension, content = "html", generate_html_report(run)
    else:
        raise ValueError(f"Unknown format: {export_format}")
    output_dir = get_config().experiments_dir.parent / "exports"
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{run_id}.{extension}"
    output.write_text(content, encoding="utf-8")
    return str(output)


def generate_markdown_report(run) -> str:
    lines = [
        f"# Run {run['run_id']}",
        f"Status: {run['status']}",
        f"Duration: {_duration(run)}",
        f"Started: {run['start_time']}",
    ]
    for field in ("metrics", "parameters"):
        if run[field]:
            lines.extend([f"## {field.title()}", *(f"- **{k}** {v}" for k, v in run[field].items())])
    return "\n\n".join(lines)


def generate_html_report(run) -> str:
    from html import escape

    name = escape(run["run_id"])
    lines = [
        f'<!doctype html><html><head><meta charset="utf-8"><title>Run {name}</title></head><body>',
        f"<h1>Run {name}</h1>",
        f"<p>Status: {escape(str(run['status']))}</p>",
        f"<p>Duration: {_duration(run)}</p>",
        f"<p>Started: {escape(str(run['start_time']))}</p>",
    ]
    for field in ("metrics", "parameters"):
        if run[field]:
            lines.append(f"<h2>{field.title()}</h2><table><tr><th>Name</th><th>Value</th></tr>")
            lines.extend(f"<tr><td>{escape(str(k))}</td><td>{escape(str(v))}</td></tr>" for k, v in run[field].items())
            lines.append("</table>")
    return "\n".join([*lines, "</body></html>"])
