from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from flowyml.ui.backend.dependencies import iter_metadata_stores
from flowyml.ui.backend.project_scope import ProjectRecords, select_identity

router = APIRouter()

#: Upper bound on any client-supplied page size. Without it a request such as
#: `?limit=100000000` makes the server materialise an unbounded result set.
MAX_PAGE_SIZE = 1000


@router.get("/")
async def list_traces(
    limit: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
    trace_id: str | None = None,
    event_type: str | None = None,
    project: str | None = None,
    model: str | None = None,
    status: str | None = None,
):
    """List traces, optionally filtered by project, event type, model, or status."""
    records = ProjectRecords(iter_metadata_stores())
    traces = [
        event
        for event, _ in records.trace_rows(project, trace_id=trace_id, event_type=event_type)
        if (not model or model.lower() in (event.get("model") or "").lower())
        and (not status or event.get("status") == status)
    ]
    return sorted(traces, key=lambda event: event.get("start_time") or 0, reverse=True)[:limit]


@router.get("/stats")
async def trace_stats(project: str | None = None):
    """Get aggregated GenAI observability statistics.

    Returns total traces, tokens, cost, model distribution, and event type breakdown.
    """
    traces = [event for event, _ in ProjectRecords(iter_metadata_stores()).trace_rows(project, summary=True)]

    total_tokens = 0
    total_cost = 0.0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    models: dict[str, int] = {}
    event_types: dict[str, int] = {}
    status_counts: dict[str, int] = {}

    for t in traces:
        total_tokens += t.get("total_tokens") or 0
        total_cost += t.get("cost") or 0
        total_prompt_tokens += t.get("prompt_tokens") or 0
        total_completion_tokens += t.get("completion_tokens") or 0

        model = t.get("model")
        if model:
            models[model] = models.get(model, 0) + 1

        etype = t.get("event_type", "unknown")
        event_types[etype] = event_types.get(etype, 0) + 1

        st = t.get("status", "unknown")
        status_counts[st] = status_counts.get(st, 0) + 1

    return {
        "total_traces": len({(event["project"], event["trace_id"]) for event in traces}),
        "total_events": len(traces),
        "total_tokens": total_tokens,
        "total_prompt_tokens": total_prompt_tokens,
        "total_completion_tokens": total_completion_tokens,
        "total_cost": round(total_cost, 6),
        "models": models,
        "event_types": event_types,
        "status_distribution": status_counts,
    }


@router.get("/sessions")
async def list_sessions(
    limit: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
    project: str | None = None,
):
    """List session-level traces (aggregated multi-turn sessions)."""
    records = ProjectRecords(iter_metadata_stores())
    sessions = [
        event for event, _ in records.trace_rows(project) if event["event_type"] in {"session", "genai_session"}
    ]
    return sorted(sessions, key=lambda event: event.get("start_time") or 0, reverse=True)[:limit]


@router.get("/{trace_id}")
def get_trace(trace_id: str, project: str | None = None):
    records = ProjectRecords(iter_metadata_stores())
    matches = select_identity(records.trace_rows(project, trace_id=trace_id, details=True), "trace_id", "trace ID")
    if not matches:
        raise HTTPException(404, detail="Trace not found")
    events = sorted((row for row, _ in matches), key=lambda row: row.get("start_time") or 0)
    by_id = {event["event_id"]: {**event, "children": []} for event in events}
    roots = []
    # Attach each node once. Interrupted captures can have missing parents, and
    # malformed parent cycles must not create recursive response data.
    parents = {}
    for key, event in by_id.items():
        parent = event.get("parent_id")
        ancestor = parent
        while ancestor in parents:
            ancestor = parents[ancestor]
        if parent in by_id and ancestor != key:
            by_id[parent]["children"].append(event)
            parents[key] = parent
        else:
            roots.append(event)
    return roots


class TraceEventCreate(BaseModel):
    event_id: str
    trace_id: str
    parent_id: str | None = None
    event_type: str
    name: str
    inputs: dict | None = None
    outputs: dict | None = None
    start_time: float | None = None
    end_time: float | None = None
    duration: float | None = None
    status: str | None = None
    error: str | None = None
    metadata: dict | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost: float | None = None
    model: str | None = None
    project: str | None = None


@router.post("/")
def create_trace_event(event: TraceEventCreate, project: str | None = None):
    if project is not None and event.project is not None and project != event.project:
        raise HTTPException(422, detail="Conflicting project in query and event")
    records = ProjectRecords(iter_metadata_stores())
    scope = project if project is not None else event.project
    copies = select_identity(
        records.trace_rows(scope, event_id=event.event_id, copies=True),
        "event_id",
        "trace event ID",
    )
    if copies:
        if any(row["trace_id"] != event.trace_id for row, _ in copies):
            raise HTTPException(409, detail="This event ID already belongs to a different trace.")
        owner = copies[0][0]["project"]
        stores = [store for _, store in copies]
    else:
        same_trace = list(records.trace_rows(scope, trace_id=event.trace_id, copies=True))
        parents = [(row, store) for row, store in same_trace if row["event_id"] == event.parent_id]
        source = select_identity(parents or same_trace, "trace_id", "trace ID")
        owner = source[0][0]["project"] if source else scope or None
        preferred = source[0][1] if source else None
        stores = [records.write_store("traces", "event_id", event.event_id, owner, preferred=preferred)]
    for store in stores:
        tag = records.project_for_write(owner, store, (owner or "") if copies else scope)
        store.save_trace_event({**event.model_dump(), "project": tag})
    return {"status": "success", "event_id": event.event_id}


@router.delete("/{trace_id}")
def delete_trace(trace_id: str, project: str | None = None):
    from collections import defaultdict
    from sqlalchemy import delete

    records = ProjectRecords(iter_metadata_stores())
    matches = select_identity(records.trace_rows(project, trace_id=trace_id, copies=True), "trace_id", "trace ID")
    if not matches:
        raise HTTPException(404, detail="Trace not found")
    in_store = defaultdict(set)
    for row, store in matches:
        in_store[store].add(row["event_id"])
    for store, ids in in_store.items():
        with store.engine.begin() as conn:
            conn.execute(
                delete(store.traces).where(store.traces.c.event_id.in_(ids), store.traces.c.trace_id == trace_id),
            )
    return {"status": "deleted", "trace_id": trace_id, "events_deleted": len({row["event_id"] for row, _ in matches})}
