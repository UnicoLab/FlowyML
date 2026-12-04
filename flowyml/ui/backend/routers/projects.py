from collections import Counter
import json

from fastapi import APIRouter, HTTPException, Depends, Query
from flowyml.core.project import ProjectManager
from flowyml.utils.config import get_config
from flowyml.utils.run_logs import public_run_record
from pydantic import BaseModel
from sqlalchemy import func, select, union_all
from flowyml.storage.run_stores import prefer_run_store, run_project, run_start_timestamp
from flowyml.ui.backend.dependencies import iter_metadata_stores
from flowyml.ui.backend.project_scope import ProjectRecords

router = APIRouter()

#: Upper bound on any client-supplied page size. Without it a request such as
#: `?limit=100000000` makes the server materialise an unbounded result set.
MAX_PAGE_SIZE = 1000


def get_projects_manager() -> ProjectManager:
    """Instantiate a ProjectManager bound to the current config."""
    config = get_config()
    return ProjectManager(str(config.projects_dir))


def _project_catalog(manager, stores):
    explicit = {entry["name"]: entry for entry in manager.list_projects()}
    discovered = {}
    for _, store in stores:
        sources = (store.runs, store.artifacts, store.experiments, store.model_metrics, store.traces)
        stmt = union_all(
            *(
                select(table.c.project, func.min(table.c.created_at).label("created_at"))
                .where(table.c.project.is_not(None))
                .group_by(table.c.project)
                for table in sources
            ),
        )
        with store.engine.connect() as conn:
            for name, created in conn.execute(stmt):
                if not name or name in explicit:
                    continue
                if name not in discovered or (
                    created and (not discovered[name]["created_at"] or created < discovered[name]["created_at"])
                ):
                    discovered[name] = {
                        "name": name,
                        "description": "Discovered from project metadata",
                        "created_at": created,
                        "pipelines": [],
                        "tags": {},
                        "discovered": True,
                    }
    return {**explicit, **discovered}


@router.get("/")
def list_projects(manager: ProjectManager = Depends(get_projects_manager)):
    """List named projects and projects recorded in any configured metadata store."""
    return {"projects": list(_project_catalog(manager, iter_metadata_stores()).values())}


class ProjectCreate(BaseModel):
    name: str
    description: str = ""


@router.post("/")
async def create_project(
    project: ProjectCreate,
    manager: ProjectManager = Depends(get_projects_manager),
):
    """Create a new project."""
    created_project = manager.create_project(project.name, project.description)
    return {
        "name": created_project.name,
        "description": created_project.description,
        "created": True,
    }


@router.get("/{project_name}")
def get_project(project_name: str, manager: ProjectManager = Depends(get_projects_manager)):
    """Get project metadata and totals across its stores."""
    records = ProjectRecords(iter_metadata_stores())
    metadata = _project_catalog(manager, records.stores).get(project_name)
    if metadata is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return {
        **metadata,
        "metadata": metadata,
        "pipelines": metadata.get("pipelines", []),
        "stats": {**records.statistics(project_name), "project_name": project_name},
    }


@router.get("/{project_name}/runs")
async def get_project_runs(
    project_name: str,
    pipeline_name: str | None = None,
    limit: int = Query(100, ge=1, le=MAX_PAGE_SIZE),
    manager: ProjectManager = Depends(get_projects_manager),
):
    """Get runs for a project."""
    records = ProjectRecords(iter_metadata_stores())
    if project_name not in _project_catalog(manager, records.stores):
        raise HTTPException(status_code=404, detail="Project not found")
    runs = [r for r, _ in records.runs(project_name, pipeline_name)]
    runs.sort(
        key=lambda r: (run_start_timestamp(r.get("start_time") or r.get("created_at")), r["run_id"]),
        reverse=True,
    )
    return [public_run_record(run) for run in runs[:limit]]


@router.get("/{project_name}/artifacts")
async def get_project_artifacts(
    project_name: str,
    artifact_type: str | None = None,
    limit: int = Query(100, ge=1, le=MAX_PAGE_SIZE),
    manager: ProjectManager = Depends(get_projects_manager),
):
    """Get artifacts for a project."""
    records = ProjectRecords(iter_metadata_stores())
    if project_name not in _project_catalog(manager, records.stores):
        raise HTTPException(status_code=404, detail="Project not found")
    return records.assets(project_name, type=artifact_type)[:limit]


@router.get("/{project_name}/metrics")
async def get_project_metrics(
    project_name: str,
    model_name: str | None = None,
    limit: int = Query(100, ge=1, le=MAX_PAGE_SIZE),
    manager: ProjectManager = Depends(get_projects_manager),
):
    """Get logged metrics for a project (from model_metrics table and Metrics artifacts)."""
    records = ProjectRecords(iter_metadata_stores())
    metrics = []
    seen = {}
    legacy_primary = Counter()
    for index, (store_project, store) in enumerate(records.stores):
        for metric in store.list_model_metrics(model_name=model_name, limit=None, include_observation_id=True):
            producer = records.producer(store, metric.get("run_id"), metric.get("project"))
            owner = run_project(metric, producer[0] if producer else store_project)
            if owner != project_name:
                continue
            observation = metric.pop("observation_id")
            if observation:
                key = (observation, metric["metric_name"])
                rank = prefer_run_store(owner, store_project)
                if key in seen:
                    old_rank, position = seen[key]
                    if rank > old_rank:
                        metrics[position] = {**metric, "project": owner}
                        seen[key] = rank, position
                    continue
                seen[key] = rank, len(metrics)
            elif index == 0 or store_project == project_name:
                # Earlier API writes mirrored identical rows to the primary and project
                # stores. Pair only these two sources, one row at a time; repeated
                # observations in a source retain their multiplicity.
                key = json.dumps(metric, sort_keys=True)
                if index == 0:
                    legacy_primary[key] += 1
                elif legacy_primary[key]:
                    legacy_primary[key] -= 1
                    continue
            metrics.append({**metric, "project": owner})

    for asset in records.assets(project_name):
        name = asset.get("name") or "evaluation"
        if str(asset.get("type")).lower() != "metrics" or (model_name and name != model_name):
            continue
        for key, value in (asset.get("properties") or {}).items():
            if isinstance(value, (int, float)) and key != "samples":
                metrics.append(
                    {
                        "project": project_name,
                        "model_name": name,
                        "run_id": asset.get("run_id"),
                        "metric_name": key,
                        "metric_value": value,
                        "environment": "evaluation",
                        "tags": {"source": "artifact"},
                        "created_at": asset.get("created_at"),
                    },
                )
    metrics.sort(key=lambda m: run_start_timestamp(m.get("created_at")), reverse=True)
    return {"project": project_name, "metrics": metrics[:limit]}


@router.delete("/{project_name}")
async def delete_project(
    project_name: str,
    manager: ProjectManager = Depends(get_projects_manager),
):
    """Delete a project."""
    manager.delete_project(project_name, confirm=True)
    return {"deleted": True}
