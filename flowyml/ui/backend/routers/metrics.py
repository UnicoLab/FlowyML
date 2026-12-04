"""Model metrics logging API endpoints."""

from fastapi import APIRouter, HTTPException, Depends, Security, Query
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from typing import Any
from uuid import uuid4

from flowyml.ui.backend.auth import verify_api_token, security
from flowyml.ui.backend.dependencies import get_store
from flowyml.ui.backend.project_scope import worker_run, write_selector
from flowyml.storage.run_stores import available_run_stores
from flowyml.storage.metadata import SQLiteMetadataStore
from flowyml.core.project import ProjectManager
from flowyml.utils.config import get_config

router = APIRouter()


def require_permission(permission: str):
    """Create dependency enforcing a given permission."""

    async def _verify(credentials: HTTPAuthorizationCredentials = Security(security)):
        return await verify_api_token(credentials, required_permission=permission)

    return _verify


def get_project_manager() -> ProjectManager:
    """Get a project manager rooted at configured projects dir."""
    config = get_config()
    return ProjectManager(str(config.projects_dir))


def get_global_store():
    """Metadata store for shared metrics.

    Delegates to ``get_store()`` so ``FLOWYML_DATABASE_URL`` is honoured.
    Building a store from ``config.metadata_db`` pinned this to a local SQLite
    file, so logged model metrics went somewhere the rest of the API never read.
    """
    return get_store()


class MetricsLogRequest(BaseModel):
    """Payload for logging production model metrics."""

    project: str = Field(..., description="Project identifier")
    model_name: str = Field(..., description="Name of the model emitting metrics")
    metrics: dict[str, float] = Field(..., description="Dictionary of metric_name -> value")
    run_id: str | None = Field(None, description="Related run identifier (optional)")
    environment: str | None = Field(None, description="Environment label (e.g., prod, staging)")
    tags: dict[str, Any] | None = Field(default_factory=dict, description="Optional metadata tags")


class MetricLog(BaseModel):
    run_id: str
    name: str
    value: float
    step: int = 0
    project: str | None = None
    start_time: str | None = None
    run_file_id: str | None = None


@router.post("/")
def log_metric(
    metric: MetricLog,
    project: str | None = None,
    start_time: str | None = None,
    run_file_id: str | None = None,
):
    """Log a worker observation in its producing run's store."""
    project = write_selector("project", project, metric.project)
    start_time = write_selector("start_time", start_time, metric.start_time)
    run_file_id = write_selector("run_file_id", run_file_id, metric.run_file_id)
    primary = get_global_store()
    stores = list(available_run_stores(primary))
    run, store = worker_run(stores, metric.run_id, project, start_time, run_file_id)
    if run is None:
        if project is not None:
            raise HTTPException(404, detail="Run not found")
        # Older clients can publish a metric before registering the run.
        primary.save_metric(metric.run_id, metric.name, metric.value, metric.step)
    else:
        store_project = next(p for p, s in stores if s is store)
        if not store.save_worker_output(
            metric.run_id,
            project=run["project"],
            store_project=store_project,
            start_time=run["start_time"],
            run_file_id=run_file_id,
            metric={"name": metric.name, "value": metric.value, "step": metric.step},
        ):
            raise HTTPException(409, detail="The producing run changed before the metric was saved.")
    return {"status": "success"}


@router.post("/log")
async def log_model_metrics(
    payload: MetricsLogRequest,
    token_data: dict = Depends(require_permission("write")),
):
    """Log production metrics for a model.

    Requires tokens with the `write` permission. Project-scoped tokens
    may only submit metrics for their project.
    """
    if token_data.get("project") and token_data["project"] != payload.project:
        raise HTTPException(
            status_code=403,
            detail=f"Token is scoped to project '{token_data['project']}'",
        )

    if not payload.metrics:
        raise HTTPException(status_code=400, detail="metrics dictionary cannot be empty")

    numeric_metrics = {}
    for name, value in payload.metrics.items():
        try:
            numeric_metrics[name] = float(value)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400,
                detail=f"Metric '{name}' must be numeric.",
            )

    project_manager = get_project_manager()
    project = project_manager.get_project(payload.project)
    if not project:
        project = project_manager.create_project(payload.project)

    shared_store = get_global_store()
    stores = [shared_store]
    if project.metadata_store.engine.url != shared_store.engine.url:
        stores.append(project.metadata_store)
    observation_id = uuid4().hex
    for store in stores:
        store.log_model_metrics(
            project=payload.project,
            model_name=payload.model_name,
            metrics=numeric_metrics,
            run_id=payload.run_id,
            environment=payload.environment,
            tags=payload.tags,
            observation_id=observation_id,
        )

    return {
        "project": payload.project,
        "model_name": payload.model_name,
        "logged_metrics": list(numeric_metrics.keys()),
        "message": "Metrics logged successfully",
    }


@router.get("")
async def list_model_metrics(
    project: str | None = Query(default=None, description="Filter by project"),
    model_name: str | None = Query(default=None, description="Filter by model"),
    limit: int = Query(default=100, ge=1, le=500),
    token_data: dict = Depends(require_permission("read")),
):
    """Retrieve the latest logged model metrics."""
    if token_data.get("project"):
        if project and token_data["project"] != project:
            raise HTTPException(
                status_code=403,
                detail=f"Token is scoped to project '{token_data['project']}'",
            )
        project = token_data["project"]

    store: SQLiteMetadataStore
    if project:
        project_manager = get_project_manager()
        project_obj = project_manager.get_project(project)
        if not project_obj:
            raise HTTPException(status_code=404, detail=f"Project '{project}' not found")
        store = project_obj.metadata_store
    else:
        store = get_global_store()

    records = store.list_model_metrics(project=project, model_name=model_name, limit=limit)
    return {"metrics": records}


@router.get("/observability/orchestrator")
async def get_orchestrator_metrics():
    """Get orchestrator-level performance metrics."""
    store = get_store()
    return store.get_orchestrator_metrics(days=30)


@router.get("/observability/cache")
async def get_cache_metrics():
    """Get cache performance metrics."""
    store = get_store()
    return store.get_cache_metrics(days=30)
