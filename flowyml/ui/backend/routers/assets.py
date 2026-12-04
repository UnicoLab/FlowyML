from flowyml.ui.backend import dependencies
from fastapi import APIRouter, HTTPException, UploadFile, File, Query
from typing import Annotated
from flowyml.ui.backend.artifact_paths import (
    ArtifactPathError,
    resolve_within_root,
    sanitize_path_segment,
    strip_reserved_metadata,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pathlib import Path
from flowyml.ui.backend.project_scope import ProjectRecords, select_identity, worker_run, write_selector
from flowyml.storage.run_stores import AmbiguousRunError, find_stored_run
import shutil
import asyncio
from tempfile import TemporaryDirectory
from starlette.background import BackgroundTask

router = APIRouter()


def _iter_metadata_stores():
    return dependencies.iter_metadata_stores()


def _save_file_sync(src, dst):
    with open(dst, "wb") as buffer:
        shutil.copyfileobj(src, buffer)


@router.get("/")
async def list_assets(
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    asset_type: str = None,
    run_id: str = None,
    project: str = None,
):
    """List all assets, optionally filtered by project."""
    try:
        records = ProjectRecords(_iter_metadata_stores())
        return {"assets": records.assets(project, type=asset_type, run_id=run_id)[:limit]}
    except Exception as e:
        raise HTTPException(500, detail="Failed to list assets") from e


class AssetCreate(BaseModel):
    artifact_id: str
    name: str
    asset_type: str = Field(..., alias="type")
    run_id: str
    step: str
    project: str | None = None
    start_time: str | None = None
    run_file_id: str | None = None
    metadata: dict = {}
    value: str | None = None


def _records():
    return ProjectRecords(_iter_metadata_stores())


def _asset_copies(records, artifact_id, project):
    return select_identity(records.asset_rows(project, copies=True, artifact_id=artifact_id), "artifact_id", "asset ID")


@router.post("/")
def create_asset(
    asset: AssetCreate,
    project: str | None = None,
    start_time: str | None = None,
    run_file_id: str | None = None,
):
    """Create or update an asset in its resolved project and producing store."""
    records = _records()
    scope = write_selector("project", project, asset.project)
    start_time = write_selector("start_time", start_time, asset.start_time)
    run_file_id = write_selector("run_file_id", run_file_id, asset.run_file_id)
    run, producer = worker_run(records.stores, asset.run_id, scope, start_time, run_file_id)
    guarded = start_time is not None or run_file_id is not None
    if guarded:
        owner = run["project"]
        scope = owner or ""
        copies = [(producer.load_artifact(asset.artifact_id) or {}, producer)]
    else:
        copies = _asset_copies(records, asset.artifact_id, scope)
    if copies and not guarded:
        owner = copies[0][0]["project"]
        scope = owner or ""
    elif not copies:
        if scope is not None and run is None and records.has_run(asset.run_id):
            raise HTTPException(404, detail="The producing run does not exist in this project.")
        owner = (scope or None) if scope is not None else (run or {}).get("project")
        store = records.write_store("artifacts", "artifact_id", asset.artifact_id, owner, preferred=producer)
        copies = [({}, store)]
    for existing, store in copies:
        metadata = {
            **existing,
            **strip_reserved_metadata(asset.metadata),
            "artifact_id": asset.artifact_id,
            "name": asset.name,
            "type": asset.asset_type,
            "run_id": asset.run_id,
            "step": asset.step,
            "project": records.project_for_write(owner, store, scope),
            "value": asset.value,
        }
        metadata.pop("run_project", None)
        if guarded:
            # Worker outputs inherit the producer's project, including subsequent run transfers.
            metadata["project"] = None
            if not store.save_worker_output(
                asset.run_id,
                project=owner,
                store_project=records.store_projects[store],
                start_time=start_time,
                run_file_id=run_file_id,
                artifact=(asset.artifact_id, metadata),
            ):
                raise HTTPException(409, detail="The worker no longer owns this artifact.")
        else:
            store.save_artifact(asset.artifact_id, metadata)
    return {"status": "success", "artifact_id": asset.artifact_id}


@router.post("/{artifact_id}/upload")
async def upload_asset_content(
    artifact_id: str,
    file: UploadFile = File(...),
    project: str | None = None,
    run_id: str | None = None,
    start_time: str | None = None,
    run_file_id: str | None = None,
):
    records = _records()
    if start_time is not None or run_file_id is not None:
        if run_id is None:
            candidates = _asset_copies(records, artifact_id, project)
            run_id = candidates[0][0]["run_id"] if candidates else None
        if not run_id:
            raise HTTPException(404, detail="Artifact producer not found")
        run, store = worker_run(records.stores, run_id, project, start_time, run_file_id)
        metadata = store.load_artifact(artifact_id)
        if not metadata or metadata.get("run_id") != run_id:
            raise HTTPException(404, detail="Artifact not found for this producer")
        return await _upload_worker_file(
            file,
            artifact_id,
            metadata,
            run,
            store,
            records.store_projects[store],
            run_file_id,
        )
    copies = _asset_copies(records, artifact_id, project)
    if not copies:
        raise HTTPException(404, detail="Artifact metadata not found. Create metadata first.")
    existing, store = copies[0]
    location = existing.get("path")
    if location:
        if "://" in location:
            raise HTTPException(422, detail="The artifact uses a remote location")
        path = _payload_path(existing, store)
        if path.exists():
            resolved = path.resolve()
            managed = resolved.is_relative_to(_artifact_root(store).resolve() / ".uploads")
            if managed or any(
                (other["project"], other["artifact_id"]) != (existing["project"], artifact_id)
                and other["path"]
                and "://" not in other["path"]
                and _asset_path(other["path"], source).resolve() == resolved
                for other, source in records.rows(
                    "artifacts",
                    "artifact_id",
                    "path",
                    "run_id",
                    inherit_run=True,
                    copies=True,
                )
            ):
                path = _new_upload_path(
                    store,
                    existing.get("run_project", existing["project"]),
                    existing.get("run_id") or "unknown",
                    artifact_id,
                    file.filename or path.name,
                )
    else:
        parts = (
            existing.get("project") or "default",
            existing.get("run_id") or "unknown",
            artifact_id,
            file.filename or "content",
        )
        path = _asset_path(Path(*(sanitize_path_segment(part) for part in parts)), store)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "upload"
        await asyncio.to_thread(_save_file_sync, file.file, staged)
        staged.replace(path)
    for _, source in copies:
        source.save_artifact(artifact_id, {**source.load_artifact(artifact_id), "path": str(path.resolve())})
    return {"status": "success", "path": str(path)}


async def _upload_worker_file(file, artifact_id, metadata, run, store, store_project, run_file_id):
    project = run["project"]
    path = _new_upload_path(store, project, run["run_id"], artifact_id, file.filename or "content")
    try:
        path.parent.mkdir(parents=True)
        await asyncio.to_thread(_save_file_sync, file.file, path)
        if not store.save_worker_output(
            run["run_id"],
            project=project,
            store_project=store_project,
            start_time=run.get("start_time"),
            run_file_id=run_file_id,
            artifact=(artifact_id, {**metadata, "path": str(path)}),
            require_existing=True,
        ):
            raise HTTPException(409, detail="The worker no longer owns this artifact.")
        return {"status": "success", "path": str(path)}
    except BaseException:
        shutil.rmtree(path.parents[3], ignore_errors=True)
        raise


def _upload_parent(directory, project, run_id, artifact_id):
    from urllib.parse import quote

    return directory / ("p-" + quote(project, safe="") if project else "u") / run_id / artifact_id


def _new_upload_path(store, project, run_id, artifact_id, filename):
    from uuid import uuid4

    if any(Path(part).name != part or part in {"", ".", ".."} for part in (artifact_id, filename, run_id)):
        raise HTTPException(422, detail="Invalid artifact path component")
    directory = _artifact_root(store).resolve() / ".uploads" / uuid4().hex
    return _asset_path(_upload_parent(directory, project, run_id, artifact_id) / filename, store)


@router.delete("/{artifact_id}")
def delete_asset(artifact_id: str, project: str | None = None, version: str | None = None):
    from contextlib import ExitStack
    from flowyml.storage.artifacts import LocalArtifactStore

    records = _records()
    copies = _asset_copies(records, artifact_id, project)
    if not copies:
        raise HTTPException(404, detail="Asset not found")
    canonical, store = copies[0]
    if version is not None:
        current = Path(canonical.get("path") or "")
        versions = _artifact_root(store).resolve() / ".uploads"
        relative = current.relative_to(versions).parts if current.is_relative_to(versions) else ()
        if len(relative) != 5 or relative[0] != version:
            raise HTTPException(409, detail="A newer artifact version is current.")
    owner = canonical["project"]
    paths = {path for row, store in copies if (path := _deletable_path(row, store))}
    if paths:
        for row, store in records.asset_rows(copies=True):
            if (
                (row["project"], row["artifact_id"]) != (owner, artifact_id)
                and row.get("path")
                and "://" not in row["path"]
            ):
                paths.discard(_deletable_path(row, store))
    with ExitStack() as transactions:
        for row, store in sorted(copies, key=lambda pair: str(pair[1].engine.url)):
            connection = transactions.enter_context(store.engine.begin())
            if not store.delete_artifact_revision(connection, row, store_project=records.store_projects[store]):
                raise HTTPException(409, detail="The artifact changed before it could be deleted.")
    for path in paths:
        if path.is_file() or LocalArtifactStore.is_materialized_bundle(path):
            LocalArtifactStore(path.parent).delete(path.name)
    return {"status": "success", "artifact_id": artifact_id}


@router.get("/stats")
async def get_asset_stats(project: str | None = None):
    """Get statistics about assets for the dashboard."""
    try:
        assets = ProjectRecords(_iter_metadata_stores()).assets(project)

        # Calculate statistics
        total_assets = len(assets)

        # Count by type
        type_counts = {}
        for asset in assets:
            asset_type = asset.get("type", "unknown")
            type_counts[asset_type] = type_counts.get(asset_type, 0) + 1

        # Calculate total storage (if size info available)
        total_storage = sum((asset.get("size_bytes") or 0) for asset in assets)

        # Get recent assets (last 10)
        recent_assets = assets[:10]

        # Count by project
        project_counts = {}
        for asset in assets:
            proj = asset.get("project") or "default"
            project_counts[proj] = project_counts.get(proj, 0) + 1

        return {
            "total_assets": total_assets,
            "by_type": type_counts,
            "total_storage_bytes": total_storage,
            "recent_assets": recent_assets,
            "by_project": project_counts,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get stats: {str(e)}")


@router.get("/search")
async def search_assets(
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    project: str | None = None,
):
    """Search assets by name or properties."""
    try:
        assets = ProjectRecords(_iter_metadata_stores()).assets(project)

        # Simple fuzzy search in name, type, and step
        query_lower = q.lower()
        matching_assets = []

        for asset in assets:
            name = asset.get("name", "").lower()
            asset_type = asset.get("type", "").lower()
            step = asset.get("step", "").lower()

            # Check if query matches any field
            if query_lower in name or query_lower in asset_type or query_lower in step:
                matching_assets.append(asset)

        return {
            "assets": matching_assets[:limit],
            "total": len(matching_assets),
            "query": q,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to search: {str(e)}")


@router.get("/lineage")
async def get_asset_lineage(
    asset_id: str | None = None,
    project: str | None = None,
    depth: Annotated[int, Query(ge=1, le=10)] = 3,
):
    """
    Get lineage graph for artifacts.

    Returns nodes (artifacts, runs, pipelines) and edges (relationships).
    Can be scoped to a specific asset or all assets in a project.
    """
    try:
        records = ProjectRecords(_iter_metadata_stores())
        assets = records.assets(project)
        import json
        from collections import Counter

        runs = {(run["project"], run["run_id"]): run for run, _ in records.runs(project)}
        by_input = {}
        for asset in assets:
            if "run_project" in asset:
                by_input.setdefault((asset["run_project"], asset["run_id"], asset.get("name")), []).append(asset)

        if asset_id:
            starting_artifacts = [asset for asset in assets if asset["artifact_id"] == asset_id]
            if not starting_artifacts:
                raise HTTPException(404, detail="Asset not found")
            if len(starting_artifacts) > 1:
                raise HTTPException(409, detail="Ambiguous asset ID. Specify its project.")
        else:
            starting_artifacts = assets if project is not None else assets[:50]

        artifact_nodes = {}
        run_nodes = {}
        edges_by_key = {}

        def add_artifact(asset):
            key = ("artifact", asset["project"], asset["artifact_id"])
            artifact_nodes[key] = {
                "type": "artifact",
                "label": asset.get("name") or key[2],
                "artifact_type": asset.get("type") or "unknown",
                "metadata": {
                    field: asset.get(field) for field in ("created_at", "properties", "size", "run_id", "run_project")
                },
            }
            return key

        for asset in starting_artifacts:
            target = add_artifact(asset)
            if "run_project" not in asset:
                continue
            producer = (asset["run_project"], asset["run_id"])
            if asset_id and producer not in runs:
                runs[producer], _ = find_stored_run(producer[1], records.stores, project=producer[0] or "")
            run = runs.get(producer)
            if not run:
                continue
            job = ("run", *producer)
            run_nodes[job] = {
                "type": "run",
                "label": run.get("run_name") or job[2][:8],
                "metadata": {field: run.get(field) for field in ("pipeline_name", "status")},
            }
            step = asset.get("step")
            edges_by_key[job, target, "produces"] = step or ""
            nested = run.get("metadata")
            steps = run.get("steps") or (nested.get("steps") if isinstance(nested, dict) else None)
            if isinstance(steps, dict) and isinstance(steps.get(step), dict):
                for name in steps[step].get("inputs") or []:
                    if isinstance(name, str):
                        for source in by_input.get((*producer, name), ()):
                            edges_by_key[add_artifact(source), job, "consumes"] = step or ""

        by_key = {**artifact_nodes, **run_nodes}
        counts = Counter(key[2] for key in by_key)
        ids = {}
        for key, node in by_key.items():
            raw = key[2]
            identifier = raw
            if counts[raw] > 1:
                identifier = "scope:" + json.dumps(key, separators=(",", ":"), ensure_ascii=False)
                while identifier in counts:
                    identifier = "~" + identifier
            ids[key] = identifier
            node.update(id=identifier, resource_id=raw, project=key[1])
            node["metadata"].update(resource_id=raw, project=key[1])
        nodes = list(by_key.values())
        edges = [
            {
                "id": json.dumps([ids[src], ids[dest], kind]),
                "source": ids[src],
                "target": ids[dest],
                "type": kind,
                "label": label,
            }
            for (src, dest, kind), label in edges_by_key.items()
        ]
        return {
            "nodes": nodes,
            "edges": edges,
            "metadata": {
                "total_artifacts": len(artifact_nodes),
                "total_runs": len(run_nodes),
                "depth_used": depth,
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to build lineage: {str(e)}")


@router.get("/{artifact_id}")
async def get_asset(artifact_id: str, project: str | None = None):
    """Get details for a specific asset."""
    asset, _ = _find_asset_with_store(artifact_id, project)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    return asset


@router.get("/{artifact_id}/download")
def download_asset(artifact_id: str, project: str | None = None, version: str | None = None):
    """Download the artifact file referenced by metadata."""
    asset, store = _find_asset_with_store(artifact_id, project)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")

    artifact_path = asset.get("path")
    if not artifact_path:
        raise HTTPException(status_code=404, detail="Artifact path not available")

    if version is not None:
        import re

        if not re.fullmatch(r"[a-f0-9]{32}", version) or not asset.get("run_id"):
            raise HTTPException(404, detail="Artifact version not found")
        versions = _artifact_root(store).resolve() / ".uploads"
        directory = _upload_parent(versions / version, asset.get("run_project"), asset["run_id"], artifact_id)
        if not directory.is_dir() or not directory.resolve().is_relative_to(versions / version):
            raise HTTPException(404, detail="Artifact version not found")
        files = [p for p in directory.iterdir() if p.is_file() and not p.is_symlink()]
        if len(files) != 1:
            raise HTTPException(404, detail="Artifact version not found")
        file_path = files[0]
    else:
        file_path = _readable_payload_path(asset, store)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Artifact file not found on disk")

    if file_path.is_dir():
        return _bundle_response(file_path)
    return FileResponse(
        path=file_path,
        filename=file_path.name,
        media_type="application/octet-stream",
    )


@router.get("/{artifact_id}/content")
async def get_asset_content(artifact_id: str, project: str | None = None):
    """Get the artifact content for inline viewing."""
    import mimetypes

    asset, store = _find_asset_with_store(artifact_id, project)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")

    artifact_path = asset.get("path")
    if not artifact_path:
        raise HTTPException(status_code=404, detail="Artifact path not available")

    file_path = _readable_payload_path(asset, store)

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Artifact file not found on disk")

    if file_path.is_dir():
        from flowyml.storage.artifacts import LocalArtifactStore

        if not LocalArtifactStore.is_materialized_bundle(file_path):
            raise HTTPException(status_code=404, detail="Artifact file not found on disk")
        return FileResponse(file_path / "metadata.json", media_type="application/json")
    # Guess mime type
    mime_type, _ = mimetypes.guess_type(file_path.name)
    if not mime_type:
        mime_type = "text/plain"  # Default fallback

    return FileResponse(
        path=file_path,
        media_type=mime_type,
    )


def _artifact_root(store):
    from flowyml.utils.config import get_config

    config = get_config()
    location = getattr(store, "db_path", None)
    if location and location.resolve().parent.parent == config.projects_dir.resolve():
        return location.resolve().parent / "artifacts"
    return config.artifacts_dir


def _asset_path(location, store=None):
    from flowyml.utils.config import get_config

    roots = (_artifact_root(store), get_config().artifacts_dir)
    candidates = []
    for root in roots:
        try:
            candidate = resolve_within_root(location, root)
        except ArtifactPathError:
            continue
        if candidate.exists():
            return candidate
        candidates.append(candidate)
    if candidates:
        return candidates[0]
    raise HTTPException(404, detail="Artifact file not found")


def _deletable_path(row, store):
    location = row.get("path")
    if location and "://" not in location:
        try:
            return _asset_path(location, store)
        except HTTPException:
            pass  # An external legacy location is never removed with the metadata.
    return None


def _payload_path(asset, store):
    """Resolve relative legacy payloads only when their physical file has a clear owner."""
    location = asset["path"]
    path = _asset_path(location, store)
    if Path(location).is_absolute() or not path.exists():
        return path
    from flowyml.utils.config import get_config

    root = _artifact_root(store)
    if root != get_config().artifacts_dir and path.resolve().is_relative_to(root.resolve()):
        return path
    for other, source in _records().asset_rows(artifact_id=asset["artifact_id"], copies=True):
        other_path = other.get("path")
        if other["project"] != asset["project"] and other_path and "://" not in other_path:
            if _asset_path(other_path, source).resolve() == path.resolve():
                raise HTTPException(404, detail="A project-specific artifact file could not be identified")
    return path


def _readable_payload_path(asset, store):
    try:
        return _payload_path(asset, store)
    except HTTPException as exc:
        if exc.status_code != 404 or asset.get("storage") != "azure_ml" or not asset.get("run_id"):
            raise
        # Azure stores its verified output alongside the producing worker's offline snapshot.
        from flowyml.ui.backend.cloud_providers import AzureProvider, cloud_metadata, cloud_platform
        from flowyml.utils.run_logs import scope_run_files

        run = cloud_metadata(store.load_run(asset["run_id"]) or {})
        if cloud_platform(run) == "azure_ml" and run.get("remote_job_id"):
            try:
                payload = AzureProvider().cached_output(
                    scope_run_files(run, store),
                    asset["artifact_id"],
                    asset["path"],
                )
            except (OSError, ValueError, KeyError, TypeError):
                payload = None
            if payload is not None:
                return payload
        raise


def _bundle_response(directory: Path):
    """Keep the framework payload and its reload metadata together in a download."""
    from zipfile import ZIP_DEFLATED, ZipFile
    from flowyml.storage.artifacts import LocalArtifactStore

    if not LocalArtifactStore.is_materialized_bundle(directory):
        raise HTTPException(status_code=404, detail="Artifact file not found on disk")
    tmp = TemporaryDirectory()
    try:
        archive = Path(tmp.name) / "bundle.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
            for path in directory.rglob("*"):
                if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(directory.resolve()):
                    bundle.write(path, path.relative_to(directory))
        return FileResponse(
            archive,
            media_type="application/zip",
            filename=f"{directory.name}.zip",
            background=BackgroundTask(tmp.cleanup),
        )
    except Exception:
        tmp.cleanup()
        raise


class ProjectUpdate(BaseModel):
    project_name: str


@router.put("/{artifact_id}/project")
async def update_asset_project(artifact_id: str, update: ProjectUpdate, project: str | None = None):
    records = _records()
    copies = _asset_copies(records, artifact_id, project)
    if not copies:
        raise HTTPException(404, detail="Asset not found")
    if copies[0][0]["project"] != (update.project_name or None) and _asset_copies(
        records,
        artifact_id,
        update.project_name,
    ):
        raise HTTPException(409, detail="The destination project already contains an asset with this ID.")
    canonical, source = copies[0]
    if len(copies) > 1:
        # Once the project changes, the old project store no longer wins over a
        # shared mirror. Preserve the authoritative payload and its file location.
        metadata = {k: v for k, v in canonical.items() if k != "run_project"}
        location = metadata.get("path")
        if location and "://" not in location and not Path(location).is_absolute():
            path = _payload_path(canonical, source)
            metadata["path"] = str(path.resolve())
        for _, store in copies:
            store.save_artifact(artifact_id, {**metadata, "project": update.project_name})
    else:
        source.update_artifact_project(artifact_id, update.project_name)
    return {"status": "success", "project": update.project_name}


def _find_asset_with_store(artifact_id: str, project=None):
    copies = _asset_copies(_records(), artifact_id, project)
    return copies[0] if copies else (None, None)


@router.post("/discover-gcs")
def discover_gcs_artifacts(run_id: str, project: str | None = None):
    """Discover the selected run's recorded GCS outputs and register them in its own store."""
    from dataclasses import asdict
    from urllib.parse import urlsplit
    from flowyml.ui.backend.cloud_providers import _bucket_artifacts, cloud_metadata

    try:
        run, store = find_stored_run(run_id, _iter_metadata_stores(), project=project)
    except AmbiguousRunError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    if not run:
        raise HTTPException(404, detail="Run not found")
    run = cloud_metadata(run)
    uri = run.get("staging_bucket")
    if not uri and run.get("artifact_bucket"):
        # Older submissions recorded only the bucket and used a staging/ prefix.
        legacy = run["artifact_bucket"].removeprefix("gs://").strip("/")
        uri = "gs://" + (legacy if "/" in legacy else legacy + "/staging")
    root = urlsplit(uri or "")
    if root.scheme != "gs" or not root.netloc:
        raise HTTPException(422, detail="The run has no recorded GCS staging bucket")
    prefix = f"{root.path.strip('/')}/runs/{run_id}/artifacts/".lstrip("/")
    try:
        from google.cloud import storage
    except ImportError as exc:
        raise HTTPException(501, detail="google-cloud-storage not installed") from exc
    try:
        bucket = storage.Client().bucket(root.netloc)
        blobs = {b.name[len(prefix) :]: b for b in bucket.list_blobs(prefix=prefix) if not b.name.endswith("/")}
        artifacts = _bucket_artifacts(
            run,
            run_id,
            f"gs://{root.netloc}/{prefix.rstrip('/')}",
            {key: (blob.size or 0, blob.time_created) for key, blob in blobs.items()},
            lambda key: blobs[key].download_as_bytes(),
        )
    except Exception as exc:
        raise HTTPException(502, detail=f"Failed to read GCS artifacts: {exc}") from exc

    # Legacy releases keyed these rows by filename. Preserve their identity when
    # rediscovering the same object and use native sync's stable ID for new outputs.
    existing_paths = {row.get("path") for row in store.list_assets(run_id=run_id)}
    discovered = []
    for artifact in artifacts:
        if artifact.path in existing_paths or store.load_artifact(artifact.artifact_id):
            continue
        data = asdict(artifact)
        data["type"] = data.pop("artifact_type")
        data.update(
            run_id=run_id,
            project=run.get("project") or "",
            bucket=root.netloc,
            gcs_key=urlsplit(artifact.path).path.lstrip("/"),
        )
        store.save_artifact(artifact.artifact_id, data)
        discovered.append(data)
    return {
        "discovered": len(discovered),
        "total_blobs": len(blobs),
        "bucket": root.netloc,
        "prefix": prefix,
        "artifacts": discovered,
    }
