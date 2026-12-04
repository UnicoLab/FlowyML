from flowyml.ui.backend import dependencies
from collections import defaultdict
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select


from flowyml.ui.backend.project_scope import ProjectRecords, select_identity


router = APIRouter()


def _iter_metadata_stores():
    return dependencies.iter_metadata_stores()


def _copies(records, experiment_id, project):
    return select_identity(
        records.experiment_rows(project, experiment_id=experiment_id, copies=True),
        "experiment_id",
        "experiment ID",
    )


@router.get("/")
def list_experiments(project: str | None = None):
    records = ProjectRecords(_iter_metadata_stores())
    return {"experiments": records.experiments(project)}


@router.get("/{experiment_id}")
def get_experiment(experiment_id: str, project: str | None = None):
    records = ProjectRecords(_iter_metadata_stores())
    copies = _copies(records, experiment_id, project)
    if not copies:
        raise HTTPException(404, detail="Experiment not found")
    experiment = copies[0][0]
    links = {}
    sources = {}
    for _, store in copies:
        for link in store.list_experiment_runs(experiment_id):
            rid = link["run_id"]
            producer = records.producer(store, rid, experiment["project"])
            key = (producer[0] if producer else experiment["project"], rid)
            if key not in links or (producer and store is producer[1]):
                links[key] = {**link, "timestamp": link["created_at"]}
                if producer:
                    links[key]["project"] = producer[0]
                    sources[key] = producer[1]
    pending = defaultdict(dict)
    for key, store in sources.items():
        pending[store][key[1]] = key
    for store, keys in pending.items():
        c = store.runs.c
        with store.engine.connect() as conn:
            for row in conn.execute(
                select(c.run_id, c.pipeline_name, c.status, c.start_time, c.duration).where(c.run_id.in_(keys)),
            ).mappings():
                links[keys[row["run_id"]]].update(row)
    return {**experiment, "runs": sorted(links.values(), key=lambda link: link["created_at"] or "", reverse=True)}


@router.put("/{experiment_name}/project")
def update_experiment_project(experiment_name: str, project_update: dict, project: str | None = None):
    records = ProjectRecords(_iter_metadata_stores())
    destination = project_update.get("project_name") or ""
    copies = _copies(records, experiment_name, project)
    if not copies:
        copies = select_identity(
            records.experiment_rows(project, name=experiment_name, copies=True),
            "experiment_id",
            "experiment name",
        )
    if not copies:
        raise HTTPException(404, detail="Experiment not found")
    row = copies[0][0]
    eid = row["experiment_id"]
    if (destination or None) != row["project"] and _copies(records, eid, destination):
        raise HTTPException(409, detail="The destination project already contains an experiment with this ID.")
    for _, store in copies:
        with store.engine.begin() as conn:
            conn.execute(
                store.experiments.update()
                .where(store.experiments.c.experiment_id == eid)
                .values(
                    project=destination,
                    name=row["name"],
                    tags=json.dumps(row["tags"]),
                    description=row["description"],
                ),
            )
    return {"message": f"Updated experiment {experiment_name} to project {destination}"}


class ExperimentCreate(BaseModel):
    experiment_id: str
    name: str
    description: str = ""
    tags: dict = {}
    project: str | None = None


@router.post("/")
def create_experiment(experiment: ExperimentCreate, project: str | None = None):
    records = ProjectRecords(_iter_metadata_stores())
    if project is not None and experiment.project is not None and project != experiment.project:
        raise HTTPException(422, detail="Conflicting project in query and experiment")
    scope = project if project is not None else experiment.project
    copies = _copies(records, experiment.experiment_id, scope)
    owner = copies[0][0]["project"] if copies else scope or None
    stores = [store for _, store in copies] or [
        records.write_store("experiments", "experiment_id", experiment.experiment_id, owner),
    ]
    for store in stores:
        tag = records.project_for_write(owner, store, (owner or "") if copies else scope)
        store.save_experiment(**{**experiment.model_dump(), "project": tag})
    return {"status": "success", "experiment_id": experiment.experiment_id}


class ExperimentRunLog(BaseModel):
    run_id: str
    metrics: dict | None = None
    parameters: dict | None = None


@router.post("/{experiment_id}/runs")
def log_experiment_run(experiment_id: str, log: ExperimentRunLog, project: str | None = None):
    records = ProjectRecords(_iter_metadata_stores())
    copies = _copies(records, experiment_id, project)
    if not copies:
        raise HTTPException(404, detail="Experiment not found")
    # Keep one authoritative link; detail and counts merge links from legacy mirrors.
    experiment, store = copies[0]
    if records.producer(store, log.run_id, experiment["project"]) is None and records.ambiguous_producer(log.run_id):
        raise HTTPException(409, detail="The linked run ID is ambiguous across projects.")
    store.log_experiment_run(experiment_id=experiment_id, **log.model_dump())
    return {"status": "success"}
