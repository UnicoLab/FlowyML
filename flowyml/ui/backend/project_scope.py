"""Resolve dashboard records across shared, project, and registered stack stores."""

import json
from collections import Counter, defaultdict
from functools import cached_property

from fastapi import HTTPException
from sqlalchemy import or_, select

from flowyml.storage.run_stores import (
    AmbiguousRunError,
    find_stored_run,
    prefer_run_store,
    run_project,
    run_start_timestamp,
)
from flowyml.utils.run_logs import scope_run_files


def select_identity(rows, id_column, label):
    """Select all physical copies of one resource and reject an ambiguous lookup."""
    rows = list(rows)
    identities = {(row["project"], row[id_column]) for row, _ in rows}
    if len(identities) > 1:
        raise HTTPException(409, detail=f"Ambiguous {label}. Specify its project and ID.")
    return rows


def write_selector(name, query, payload):
    if query is not None and payload is not None and query != payload:
        raise HTTPException(422, detail=f"Conflicting {name} in the query and request body")
    return query if query is not None else payload


def worker_run(stores, run_id, project, start_time, run_file_id):
    try:
        run, store = find_stored_run(
            run_id,
            stores,
            project=project,
            start_time=start_time,
            run_file_id=run_file_id,
            summary_only=run_file_id is None,
            allow_previous_project=True,
        )
    except AmbiguousRunError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    if run is None and (start_time is not None or run_file_id is not None):
        raise HTTPException(409, detail="This worker attempt no longer owns the run.")
    return run, store


class ProjectRecords:
    def __init__(self, stores):
        self.stores = list(stores)
        self.store_projects = {store: project for project, store in self.stores}

    @cached_property
    def _run_locations(self):
        local = {}
        by_id = defaultdict(dict)
        for store_project, store in self.stores:
            with store.engine.connect() as conn:
                rows = conn.execute(select(store.runs.c.run_id, store.runs.c.project)).mappings()
                for row in rows:
                    run_id = row["run_id"]
                    owner = run_project(row, store_project)
                    local[store, run_id] = owner
                    previous = by_id[run_id].get(owner)
                    if previous is None or prefer_run_store(owner, store_project) > prefer_run_store(
                        owner,
                        self.store_projects[previous],
                    ):
                        by_id[run_id][owner] = store
        return local, by_id, Counter(run_id for _, run_id in local)

    def producer(self, store, run_id, preferred=None):
        """Resolve an actual producer, preserving an explicitly unassigned match."""
        if not run_id:
            return None
        local, by_id, _ = self._run_locations
        if (store, run_id) in local:
            owner = local[store, run_id]
            return owner, by_id[run_id][owner]
        owners = by_id.get(run_id, {})
        for owner in (preferred, self.store_projects.get(store)):
            if owner is not None and owner in owners:
                return owner, owners[owner]
        if len(owners) == 1:
            return next(iter(owners.items()))
        return None

    def _collect(self, read, id_column, project, *, inherit_run=False, copies=False):
        groups = {}
        for store_project, store in self.stores:
            for item in read(store_project, store):
                row = dict(item)
                if inherit_run:
                    producer = self.producer(store, row.get("run_id"), row.get("project"))
                    if producer is not None:
                        row["run_project"] = producer[0]
                owner = run_project(row, row.get("run_project", store_project))
                if project is not None and owner != (project or None):
                    continue
                row["project"] = owner
                key = (owner, row[id_column])
                group = groups.setdefault(key, [])
                if not group:
                    group.append((row, store))
                elif prefer_run_store(owner, store_project) > prefer_run_store(
                    owner,
                    self.store_projects[group[0][1]],
                ):
                    if copies:
                        group.append(group[0])
                    group[0] = (row, store)
                elif copies:
                    group.append((row, store))
        for group in groups.values():
            yield from group

    def rows(self, collection, id_column, *columns, project=None, filters=None, inherit_run=False, copies=False):
        """Deduplicate by project and ID while retaining authoritative local records."""

        def read(store_project, store):
            table = getattr(store, collection)
            stmt = select(table.c[id_column], table.c.project, *(table.c[name] for name in columns))
            for name, value in (filters or {}).items():
                if value is not None:
                    stmt = stmt.where(table.c[name] == value)
            if project is not None:
                untagged = or_(table.c.project.is_(None), table.c.project == "")
                candidates = table.c.project == project if project else untagged
                if inherit_run or project == store_project:
                    candidates = or_(candidates, untagged)
                stmt = stmt.where(candidates)
            with store.engine.connect() as conn:
                return conn.execute(stmt).mappings().all()

        return self._collect(read, id_column, project, inherit_run=inherit_run, copies=copies)

    def runs(self, project=None, pipeline_name=None, *, copies=False):
        for row, store in self.rows(
            "runs",
            "run_id",
            "metadata",
            project=project,
            filters={"pipeline_name": pipeline_name},
            copies=copies,
        ):
            run = {**json.loads(row["metadata"]), "run_id": row["run_id"], "project": row["project"]}
            yield scope_run_files(run, store, allow_legacy=self._run_locations[2][row["run_id"]] == 1), store

    def asset_rows(self, project=None, *, copies=False, **filters):
        for row, store in self.rows(
            "artifacts",
            "artifact_id",
            "run_id",
            "metadata",
            "created_at",
            project=project,
            filters=filters,
            inherit_run=True,
            copies=copies,
        ):
            details = json.loads(row["metadata"]) or {}
            details.update(
                artifact_id=row["artifact_id"],
                run_id=row["run_id"],
                project=row["project"],
                created_at=details.get("created_at") or str(row["created_at"]),
            )
            if "run_project" in row:
                details["run_project"] = row["run_project"]
            else:
                details.pop("run_project", None)
            yield details, store

    def assets(self, project=None, **filters):
        records = [row for row, _ in self.asset_rows(project, **filters)]
        return sorted(records, key=lambda a: (run_start_timestamp(a["created_at"]), a["artifact_id"]), reverse=True)

    def experiment_rows(self, project=None, *, experiment_id=None, name=None, copies=False):
        for row, store in self.rows(
            "experiments",
            "experiment_id",
            "name",
            "description",
            "tags",
            "created_at",
            filters={"experiment_id": experiment_id, "name": name},
            project=project,
            copies=copies,
        ):
            yield {**row, "tags": json.loads(row["tags"]) if row.get("tags") else {}}, store

    def experiments(self, project=None, pipeline_name=None):
        """List distinct experiments and count linked runs across physical mirrors."""
        experiments = {}
        in_store = defaultdict(dict)
        counts = defaultdict(set)
        for row, store in self.experiment_rows(project, copies=True):
            eid = row["experiment_id"]
            key = (row["project"], eid)
            experiments.setdefault(key, row)
            in_store[store][eid] = key
        for store, keys in in_store.items():
            table = store.experiment_runs.c
            with store.engine.connect() as conn:
                links = conn.execute(select(table.experiment_id, table.run_id)).all()
            for eid, run_id in links:
                if eid in keys:
                    key = keys[eid]
                    producer = self.producer(store, run_id, key[0])
                    counts[key].add((producer[0] if producer else key[0], run_id))
        if pipeline_name is not None:
            selected = {(run["project"], run["run_id"]) for run, _ in self.runs(pipeline_name=pipeline_name)}
            experiments = {key: row for key, row in experiments.items() if not counts[key].isdisjoint(selected)}
        for key, row in experiments.items():
            row["run_count"] = len(counts[key])
        return sorted(experiments.values(), key=lambda exp: str(exp["created_at"] or ""), reverse=True)

    def trace_rows(
        self,
        project=None,
        *,
        trace_id=None,
        event_id=None,
        event_type=None,
        details=False,
        summary=False,
        copies=False,
    ):
        def read(_, store):
            selected = trace_id
            if event_id is not None:
                c = store.traces.c
                with store.engine.connect() as conn:
                    selected = conn.execute(select(c.trace_id).where(c.event_id == event_id)).scalar_one_or_none()
                if selected is None or (trace_id is not None and selected != trace_id):
                    return
            if summary:
                c = store.traces.c
                columns = (
                    c.event_id,
                    c.trace_id,
                    c.parent_id,
                    c.project,
                    c.start_time,
                    c.event_type,
                    c.model,
                    c.status,
                    c.prompt_tokens,
                    c.completion_tokens,
                    c.total_tokens,
                    c.cost,
                )
                stmt = select(*columns)
                if selected is not None:
                    stmt = stmt.where(c.trace_id == selected)
                with store.engine.connect() as conn:
                    events = [dict(row) for row in conn.execute(stmt).mappings()]
            elif details and selected is not None:
                events = store.get_trace(selected)
            else:
                events = store.list_traces(limit=None, trace_id=selected)
            by_id = {(row["trace_id"], row["event_id"]): row for row in events}
            for event in events:
                if event_id is not None and event["event_id"] != event_id:
                    continue
                # A child in a shared database can inherit its explicitly tagged parent.
                # Follow only parent event IDs within this physical trace.
                current = event
                visited = set()
                while (
                    current.get("project") is None and current.get("parent_id") and current["event_id"] not in visited
                ):
                    visited.add(current["event_id"])
                    parent = by_id.get((event["trace_id"], current["parent_id"]))
                    if parent is None:
                        break
                    current = parent
                if current.get("project") is not None:
                    event["project"] = current["project"]
                if event_type is None or event["event_type"] == event_type:
                    yield event

        return self._collect(read, "event_id", project, copies=copies)

    def ambiguous_producer(self, run_id):
        return len(self._run_locations[1].get(run_id, {})) > 1

    def has_run(self, run_id):
        return run_id in self._run_locations[1]

    def project_for_write(self, owner, store, scope):
        if owner is None and (scope == "" or self.store_projects[store] is not None):
            return ""
        return owner

    def write_store(self, collection, id_column, resource_id, project, *, preferred=None):
        """Choose a store that can hold this identity without replacing another project's row."""
        candidates = [s for p, s in self.stores if project and p == project]
        if preferred is not None:
            candidates.append(preferred)
        candidates.append(self.stores[0][1])
        for store in dict.fromkeys(candidates):
            table = getattr(store, collection)
            with store.engine.connect() as conn:
                existing = conn.execute(select(table.c[id_column]).where(table.c[id_column] == resource_id)).first()
            if existing is None:
                return store
        raise HTTPException(409, detail="This ID is already in use in the destination metadata store.")

    def statistics(self, project=None):
        runs = [r for r, _ in self.rows("runs", "run_id", "pipeline_name", "status", "duration", project=project)]
        pipelines = {(r["project"], r["pipeline_name"]) for r in runs if r["pipeline_name"]}
        completed = [r for r in runs if r["status"] == "completed"]
        durations = [r["duration"] for r in completed if r["duration"] is not None]
        assets = sum(1 for _ in self.rows("artifacts", "artifact_id", "run_id", project=project, inherit_run=True))
        experiments = sum(1 for _ in self.rows("experiments", "experiment_id", project=project))
        models = {
            (row["project"], row["model_name"])
            for row, _ in self.rows("model_metrics", "model_name", "run_id", project=project, inherit_run=True)
            if row["model_name"]
        }
        return {
            "pipelines": len(pipelines),
            "runs": len(runs),
            "artifacts": assets,
            "completed_runs": len(completed),
            "failed_runs": sum(r["status"] == "failed" for r in runs),
            "avg_duration": sum(durations) / len(durations) if durations else 0.0,
            "total_runs": len(runs),
            "total_pipelines": len(pipelines),
            "total_experiments": experiments,
            "total_models": len(models),
        }
