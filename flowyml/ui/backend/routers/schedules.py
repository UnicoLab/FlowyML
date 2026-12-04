from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from flowyml.core.schedule_target import ScheduledPipeline
from flowyml.core.scheduler import PipelineScheduler
from flowyml.registry.pipeline_registry import pipeline_registry


_scheduler = None
_scheduler_lock = Lock()


def get_scheduler():
    global _scheduler
    with _scheduler_lock:
        if _scheduler is None:
            _scheduler = PipelineScheduler()
        _scheduler.start()
        return _scheduler


@asynccontextmanager
async def _lifespan(app):
    global _scheduler
    service = get_scheduler()
    try:
        yield
    finally:
        with _scheduler_lock:
            service.stop()
            if _scheduler is service:
                _scheduler = None


router = APIRouter(lifespan=_lifespan)


class ScheduleRequest(BaseModel):
    name: str = Field(min_length=1)
    pipeline_name: str = Field(min_length=1)
    schedule_type: Literal["daily", "hourly", "interval", "cron"]
    hour: int = Field(default=0, ge=0, le=23)
    minute: int = Field(default=0, ge=0, le=59)
    interval_seconds: int = Field(default=0, ge=0)
    cron_expression: str | None = None
    timezone: str = "UTC"
    project_name: str | None = None
    stack: str | None = None


@router.get("/")
def list_schedules(project: str | None = None):
    result = []
    for item in get_scheduler().list_schedules():
        target = item.target or {}
        if project and target.get("project") != project:
            continue
        result.append({**item.to_dict(), "name": item.pipeline_name, "runnable": item.pipeline_func is not None})
    return result


@router.get("/health")
def get_scheduler_health():
    return get_scheduler().health_check()


@router.post("/")
def create_schedule(schedule: ScheduleRequest):
    try:
        target = ScheduledPipeline.resolve(
            schedule.pipeline_name,
            factory=pipeline_registry.get(schedule.pipeline_name),
            stack=schedule.stack,
            project=schedule.project_name,
        )
        value = {
            "daily": f"{schedule.hour:02d}:{schedule.minute:02d}",
            "hourly": str(schedule.minute),
            "interval": str(schedule.interval_seconds),
            "cron": schedule.cron_expression,
        }[schedule.schedule_type]
        if not value:
            raise ValueError("A cron expression is required")
        get_scheduler().register(schedule.name, target, schedule.schedule_type, value, schedule.timezone)
    except FileNotFoundError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except ImportError as exc:
        raise HTTPException(501, detail=str(exc)) from exc
    return {"status": "success", "message": f"Scheduled '{schedule.name}'"}


@router.delete("/{schedule_name}")
def delete_schedule(schedule_name: str):
    scheduler = get_scheduler()
    if not any(item.pipeline_name == schedule_name for item in scheduler.list_schedules()):
        raise HTTPException(404, detail="Schedule not found")
    scheduler.unschedule(schedule_name)
    return {"status": "success"}


def _set_enabled(name, enabled):
    scheduler = get_scheduler()
    try:
        (scheduler.enable if enabled else scheduler.disable)(name)
    except KeyError as exc:
        raise HTTPException(404, detail="Schedule not found") from exc
    return {"status": "success"}


@router.post("/{schedule_name}/enable")
def enable_schedule(schedule_name: str):
    return _set_enabled(schedule_name, True)


@router.post("/{schedule_name}/disable")
def disable_schedule(schedule_name: str):
    return _set_enabled(schedule_name, False)


@router.get("/{schedule_name}/history")
def get_schedule_history(schedule_name: str, limit: int = Query(default=50, ge=1, le=1000)):
    return get_scheduler().get_history(schedule_name, limit)


@router.get("/registered-pipelines")
def list_registered_pipelines(project: str | None = None):
    from flowyml.ui.backend.dependencies import iter_metadata_stores
    from flowyml.utils.config import get_config

    if project and (Path(project).name != project or project in {".", ".."}):
        raise HTTPException(422, detail="Invalid project name")
    folders = [Path.cwd() / "pipelines"]
    if project:
        folders.insert(0, get_config().projects_dir / project / "pipelines")
    candidates = set(pipeline_registry.list_pipelines())
    for directory in folders:
        candidates.update(path.stem for path in directory.glob("*.py") if not path.stem.startswith("_"))

    def executable(name):
        try:
            ScheduledPipeline.resolve(name, factory=pipeline_registry.get(name), project=project)
            return True
        except (ValueError, FileNotFoundError):
            return False

    registered = sorted(name for name in candidates if executable(name))
    historical = set()
    for owner, store in iter_metadata_stores():
        if project is None or owner in {None, project}:
            historical.update(store.list_pipelines(project=None if project == owner else project))
    return {
        "registered": registered,
        "templates": [],
        "metadata": sorted(name for name in historical.difference(registered) if executable(name)),
    }
