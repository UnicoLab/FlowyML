from flowyml.ui.backend import dependencies
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from flowyml.storage.run_stores import move_project_runs, run_start_timestamp
from flowyml.storage.sql import RunProjectConflictError
from flowyml.utils.run_logs import public_run_record
from flowyml.ui.backend.project_scope import ProjectRecords
from flowyml.ui.backend.dependencies import get_store


router = APIRouter()


def _iter_metadata_stores():
    return dependencies.iter_metadata_stores()


#: Upper bound on any client-supplied page size. Without it a request such as
#: `?limit=100000000` makes the server materialise an unbounded result set.
MAX_PAGE_SIZE = 1000


def _run_order(run):
    return run_start_timestamp(run.get("start_time") or run.get("created_at")), run["run_id"]


def _pipeline_groups(project):
    groups = {}
    for run, _ in ProjectRecords(_iter_metadata_stores()).runs(project):
        if run.get("pipeline_name"):
            groups.setdefault((run["project"], run["pipeline_name"]), []).append(run)
    return groups


def _pipeline_runs(name, project):
    runs = [r for r, _ in ProjectRecords(_iter_metadata_stores()).runs(project, name)]
    return sorted(runs, key=_run_order, reverse=True)


def _pipeline_stats(runs):
    durations = [run["duration"] for run in runs if run.get("duration") is not None]
    return {
        "total_runs": len(runs),
        "success_rate": sum(run.get("status") == "completed" for run in runs) / len(runs) if runs else 0,
        "avg_duration": sum(durations) / len(durations) if durations else 0,
    }


@router.get("/")
async def list_pipelines(
    project: str | None = None,
    limit: int = Query(100, ge=1, le=MAX_PAGE_SIZE),
):
    """List all unique pipelines with details, optionally filtered by project."""
    try:
        pipelines = []
        for (owner, name), runs in _pipeline_groups(project).items():
            last_run = max(runs, key=_run_order)
            pipelines.append(
                {
                    "name": name,
                    "project": owner,
                    "run_count": len(runs),
                    "created": last_run.get("start_time") or last_run.get("created_at"),
                    "version": (last_run.get("git_sha") or "1.0")[:7],
                    "status": last_run.get("status") or "unknown",
                    "last_run_id": last_run["run_id"],
                },
            )
        pipelines.sort(key=lambda p: (run_start_timestamp(p["created"]), p["last_run_id"]), reverse=True)
        return {"pipelines": pipelines[:limit]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{pipeline_name}/runs")
def list_pipeline_runs(pipeline_name: str, limit: int = Query(10, ge=1, le=MAX_PAGE_SIZE), project: str | None = None):
    """List recent runs for a pipeline across its stores."""
    return {"runs": [public_run_record(run) for run in _pipeline_runs(pipeline_name, project)[:limit]]}


@router.get("/stats")
def get_all_pipelines_stats(project: str | None = None):
    """Get statistics for the same project/pipeline groups as the explorer."""
    stats = [
        {"name": name, "project": owner, **_pipeline_stats(runs)}
        for (owner, name), runs in _pipeline_groups(project).items()
    ]
    return {"total_pipelines": len(stats), "total_runs": sum(s["total_runs"] for s in stats), "pipelines": stats}


@router.get("/{pipeline_name}/stats")
def get_pipeline_stats(pipeline_name: str, project: str | None = None):
    runs = _pipeline_runs(pipeline_name, project)
    if project is not None and not runs:
        raise HTTPException(404, detail="Pipeline not found")
    return {**_pipeline_stats(runs), "last_run": public_run_record(runs[0]) if runs else None}


class ProjectUpdate(BaseModel):
    project_name: str
    source_project: str | None = None


@router.put("/{pipeline_name}/project")
async def update_pipeline_project(pipeline_name: str, update: ProjectUpdate, project: str | None = None):
    """Update the project for a pipeline."""
    try:
        records = ProjectRecords(_iter_metadata_stores())
        source = (update.source_project or "") if "source_project" in update.model_fields_set else project
        matches = list(records.runs(source, pipeline_name, copies=True))
        if not matches:
            raise HTTPException(404, detail="Pipeline not found")
        if len({run["project"] for run, _ in matches}) > 1:
            raise HTTPException(
                409,
                detail="The pipeline name is used in multiple projects. Specify its source project.",
            )
        move_project_runs(
            records.stores,
            {(run["run_id"], run["project"], update.project_name or None) for run, _ in matches},
        )
        return {"status": "success", "project": update.project_name}
    except HTTPException:
        raise
    except KeyError as exc:
        raise HTTPException(404, detail="Pipeline run no longer exists in its original project.") from exc
    except RunProjectConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class PipelineDefinitionCreate(BaseModel):
    pipeline_name: str
    definition: dict


@router.post("/")
async def save_pipeline_definition(data: PipelineDefinitionCreate):
    """Save a pipeline definition."""
    try:
        store = get_store()
        store.save_pipeline_definition(data.pipeline_name, data.definition)
        return {"status": "success", "pipeline_name": data.pipeline_name}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
