"""
AI Context Router - Provides comprehensive context for the AI assistant.

This endpoint aggregates run details, logs, metrics, and step code to provide
rich context for the in-browser AI assistant.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from flowyml.ui.backend import dependencies
from flowyml.storage.run_stores import AmbiguousRunError, find_stored_run
from flowyml.ui.backend.cloud_providers import cloud_metadata
from flowyml.ui.backend.run_logs import local_log_files
import json

router = APIRouter(prefix="/api/ai", tags=["ai"])


class AIContextRequest(BaseModel):
    """Request model for AI context."""

    page_type: str  # 'run', 'pipeline', 'experiment', 'asset'
    resource_id: str  # run_id, pipeline_name, etc.
    project: str | None = None
    include_logs: bool = True
    include_code: bool = True
    include_metrics: bool = True
    max_log_lines: int = Field(default=100, ge=1, le=5000)


class AIContextResponse(BaseModel):
    """Response model with comprehensive AI context."""

    page_type: str
    resource_id: str
    summary: dict
    details: dict
    suggestions: list[str] = []


def _duration(value):
    return f"{value:.2f}s" if isinstance(value, (int, float)) else None


def _summarize_run(
    run: dict,
    include_logs: bool = True,
    include_code: bool = True,
    max_log_lines: int = Field(default=100, ge=1, le=5000),
) -> dict:
    """Generate a comprehensive summary of a run for AI context."""
    steps_info = []
    failed_steps = []

    steps = cloud_metadata(run).get("steps") or {}
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except Exception:
            steps = {}

    if isinstance(steps, dict):
        for name, step_data in steps.items():
            if not isinstance(step_data, dict):
                continue
            status = step_data.get("status") or (
                "failed" if step_data.get("error") else "success" if step_data.get("success") else "pending"
            )
            step_summary = {
                "name": name,
                "status": status,
                "duration": _duration(step_data.get("duration")),
                "cached": status == "cached" or bool(step_data.get("cached")),
            }

            # Include error details for failed steps
            if step_data.get("error"):
                step_summary["error"] = str(step_data["error"])[:500]  # Truncate long errors
            if status == "failed" or step_data.get("error"):
                failed_steps.append(name)

            # Include source code if requested
            if include_code and step_data.get("source_code"):
                step_summary["source_code"] = step_data["source_code"][:2000]  # Limit code size

            # Include inputs/outputs
            step_summary["inputs"] = (step_data.get("inputs") or [])[:5]
            step_summary["outputs"] = (step_data.get("outputs") or [])[:5]

            steps_info.append(step_summary)

    summary = {
        "run_id": str(run.get("run_id")),
        "pipeline_name": run.get("pipeline_name"),
        "project": run.get("project"),
        "status": run.get("status"),
        "duration": _duration(run.get("duration")),
        "start_time": run.get("start_time"),
        "end_time": run.get("end_time"),
        "total_steps": len(steps_info),
        "successful_steps": sum(s["status"] in {"completed", "succeeded", "success", "cached"} for s in steps_info),
        "failed_steps": len(failed_steps),
        "cached_steps": len([s for s in steps_info if s["cached"]]),
        "steps": steps_info,
        "failed_step_names": failed_steps,
        "context_params": run.get("context") or {},
        "environment": run.get("environment") or {},
    }

    return summary


def _get_run_logs(run, max_lines=100):
    from collections import deque

    logs = {}
    for step, path in local_log_files(run).items():
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                logs[step] = [
                    {"message": line.rstrip(), "level": "INFO"} for line in deque(stream, maxlen=max(0, max_lines))
                ]
        except FileNotFoundError:
            continue
    return logs


def _get_run_metrics(store, run_id):
    metrics = []
    db_metrics = store.get_metrics(run_id)
    if db_metrics:
        for m in db_metrics[:50]:
            metrics.append(
                {
                    "name": m.get("name"),
                    "value": m.get("value"),
                    "step": m.get("step"),
                },
            )

    return metrics


def _generate_suggestions(summary: dict) -> list[str]:
    """Generate AI-friendly suggestions based on run data."""
    suggestions = []

    if summary.get("failed_steps", 0) > 0:
        suggestions.append(
            f"Analyze the {summary['failed_steps']} failed step(s) and suggest fixes",
        )

    if summary.get("cached_steps", 0) == 0 and summary.get("total_steps", 0) > 3:
        suggestions.append("Consider enabling caching for frequently-run steps")

    duration_str = summary.get("duration")
    if duration_str:
        try:
            duration = float(duration_str.replace("s", ""))
            if duration > 300:
                suggestions.append(
                    "The run took over 5 minutes - consider optimization opportunities",
                )
        except (ValueError, AttributeError):
            pass

    return suggestions


@router.post("/context", response_model=AIContextResponse)
async def get_ai_context(request: AIContextRequest, project: str | None = None):
    """
    Get comprehensive AI context for a specific page/resource.

    This endpoint aggregates all relevant information that the AI assistant
    might need to provide helpful, context-aware responses.
    """
    if request.page_type == "run":
        # Fetch run data
        if project is not None and request.project is not None and project != request.project:
            raise HTTPException(422, detail="Conflicting project in query and AI context request")
        try:
            run, store = find_stored_run(
                request.resource_id,
                dependencies.iter_metadata_stores(),
                project=project if project is not None else request.project,
            )
        except AmbiguousRunError as exc:
            raise HTTPException(409, detail=str(exc)) from exc

        if not run:
            raise HTTPException(status_code=404, detail="Run not found")

        # Generate comprehensive summary
        summary = _summarize_run(
            run,
            include_logs=request.include_logs,
            include_code=request.include_code,
            max_log_lines=request.max_log_lines,
        )

        # Fetch additional data
        details = {}

        if request.include_logs:
            details["logs"] = _get_run_logs(run, request.max_log_lines)

        if request.include_metrics:
            details["metrics"] = _get_run_metrics(store, request.resource_id)

        # Generate suggestions
        suggestions = _generate_suggestions(summary)

        return AIContextResponse(
            page_type=request.page_type,
            resource_id=request.resource_id,
            summary=summary,
            details=details,
            suggestions=suggestions,
        )

    # Add more page types as needed
    raise HTTPException(status_code=400, detail=f"Unsupported page type: {request.page_type}")


@router.get("/context/{page_type}/{resource_id}")
async def get_resource_ai_context(
    page_type: str,
    resource_id: str,
    project: str | None = None,
    include_logs: bool = True,
    include_code: bool = True,
    include_metrics: bool = True,
):
    """Convenience GET form of :func:`get_ai_context`.

    Accepts any ``page_type`` so that an unsupported one yields the same
    explanatory 400 as the POST endpoint. Previously this route was hardcoded
    to ``/context/run/{run_id}``, so the UI - which builds the URL from a
    generic ``pageType`` - got an unexplained routing 404 for every other page.
    """
    return await get_ai_context(
        AIContextRequest(
            page_type=page_type,
            resource_id=resource_id,
            project=project,
            include_logs=include_logs,
            include_code=include_code,
            include_metrics=include_metrics,
        ),
    )
