from fastapi import APIRouter, HTTPException
from flowyml.ui.backend.dependencies import iter_metadata_stores
from flowyml.ui.backend.project_scope import ProjectRecords

router = APIRouter()


@router.get("/")
def get_global_stats(project: str | None = None):
    """Get global statistics."""
    try:
        return ProjectRecords(iter_metadata_stores()).statistics(project)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
