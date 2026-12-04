"""Remote storage backends for flowyml."""

import shutil
import tempfile
import cloudpickle
from typing import Any
from pathlib import Path
from urllib.parse import quote, unquote
import requests

from flowyml.storage.metadata import MetadataStore
from flowyml.storage.artifacts import ArtifactStore
from flowyml.utils.serialization import finite_json_values


def _worker_scope(run_id, project, default_project=None):
    """Use the active producer's project and identity on run-bound HTTP writes."""
    from flowyml.core.executor import local_attempt

    worker = local_attempt(run_id)
    files = worker.files if worker and worker.files else {}
    if project is None:
        project = files.get("project")
    if project is None:
        project = default_project
    if project is None and files.get("run_file_id"):
        project = ""
    params = {"project": project} if project is not None else {}
    if files.get("run_file_id"):
        params.update(run_file_id=files["run_file_id"], start_time=worker.start_time)
    return params


class RemoteMetadataStore(MetadataStore):
    """Remote metadata storage using FlowyML API."""

    def __init__(self, api_url: str, api_token: str | None = None, *, project: str | None = None):
        """Initialize remote metadata store.

        Args:
            api_url: Base URL of the FlowyML API (e.g. http://localhost:8080/api)
            api_token: Optional API token for authentication
            project: Default project for run reads and worker writes
        """
        self.project = project
        self.api_url = api_url.rstrip("/")
        self._session = requests.Session()
        if api_token:
            self._session.headers.update({"Authorization": f"Bearer {api_token}"})

    def _url(self, path: str) -> str:
        return f"{self.api_url}/{path.lstrip('/')}"

    def _project_query(self, project=None):
        owner = self.project if project is None else project
        return {"params": {"project": owner}} if owner is not None else {}

    def save_run(self, run_id: str, metadata: dict) -> None:
        """Save run metadata to remote server."""
        self._write_run(run_id, metadata)

    def save_run_for_attempt(self, run_id: str, metadata: dict) -> bool:
        """Publish progress while this attempt owns its remote metadata record."""
        response = self._write_run(run_id, metadata, match_attempt=True)
        return response.json().get("saved", True)

    def _write_run(self, run_id: str, metadata: dict, *, match_attempt: bool = False):
        url = self._url("runs/")

        # Extract fields expected by API
        payload = {
            "run_id": run_id,
            "pipeline_name": metadata.get("pipeline_name", "unknown"),
            "status": metadata.get("status", "pending"),
            "start_time": metadata.get("start_time"),
            "end_time": metadata.get("end_time"),
            "duration": metadata.get("duration"),
            "project": self.project if metadata.get("project") is None else metadata["project"],
            "metadata": metadata,  # Full metadata blob
            "metrics": metadata.get("metrics"),
            "parameters": metadata.get("parameters"),
        }

        if match_attempt:
            payload["match_attempt"] = True
        project = payload["project"]
        scoped = {"params": {"project": project or ""}} if project is not None or metadata.get("run_file_id") else {}
        response = self._session.post(url, json=finite_json_values(payload), timeout=30, **scoped)
        response.raise_for_status()
        return response

    def get_run_status(
        self,
        run_id: str,
        *,
        start_time: str | None = None,
        project: str | None = None,
        run_file_id: str | None = None,
    ) -> str | None:
        """Read control state; propagate connection failures so workers can retry."""
        path = self._url(f"runs/{quote(run_id, safe='')}")
        params = {"start_time": start_time} if start_time is not None else {}
        project = _worker_scope(run_id, project, self.project).get("project")
        if project is not None:
            params["project"] = project
        if run_file_id:
            params["run_file_id"] = run_file_id
        response = self._session.get(f"{path}/status", params=params, timeout=5)
        if response.status_code != 404:
            response.raise_for_status()
            return response.json()["status"]
        # Older servers only expose the complete run record.
        response = self._session.get(
            path,
            timeout=5,
            **({"params": {"project": project}} if project is not None else {}),
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        record = response.json()
        if (
            start_time is not None
            and record.get("start_time") != start_time
            or run_file_id
            and record.get("run_file_id") != run_file_id
        ):
            return None
        return record.get("status") or "unknown"

    def load_run(self, run_id: str, *, project: str | None = None) -> dict | None:
        """Load run metadata from remote server."""
        url = self._url(f"runs/{quote(run_id, safe='')}")
        try:
            project = _worker_scope(run_id, project, self.project).get("project")
            response = self._session.get(url, **self._project_query(project))
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            if exc.response is not None and exc.response.status_code == 409:
                raise
            return None

    def list_runs(self, limit: int | None = None, **filters) -> list[dict]:
        """List all runs."""
        url = self._url("runs/")
        params = {"project": self.project, **filters} if self.project is not None else filters.copy()
        if limit:
            params["limit"] = limit

        response = self._session.get(url, params=params)
        response.raise_for_status()
        return response.json().get("runs", [])

    def list_pipelines(self) -> list[str]:
        """List all unique pipeline names."""
        # Try to use the pipelines endpoint
        try:
            url = self._url("pipelines/")
            response = self._session.get(url, **self._project_query())
            if response.status_code == 200:
                pipelines = response.json().get("pipelines", [])
                return sorted([p["name"] for p in pipelines])
        except Exception:
            pass

        # Fallback to querying runs
        try:
            runs = self.list_runs(limit=1000)
            pipelines = {r.get("pipeline_name") for r in runs if r.get("pipeline_name")}
            return sorted(pipelines)
        except Exception:
            return []

    def save_artifact(self, artifact_id: str, metadata: dict) -> None:
        """Save artifact metadata."""
        url = self._url("assets/")

        payload = {
            "artifact_id": artifact_id,
            "name": metadata.get("name", "unknown"),
            "type": metadata.get("type", "unknown"),
            "run_id": metadata.get("run_id", "unknown"),
            "step": metadata.get("step", "unknown"),
            "project": metadata.get("project"),
            "metadata": metadata,
            "value": metadata.get("value"),
        }

        params = _worker_scope(metadata.get("run_id"), metadata.get("project"), self.project)
        if "project" in params:
            payload["project"] = params["project"]
        response = self._session.post(url, json=payload, **({"params": params} if params else {}))
        response.raise_for_status()

    def load_artifact(self, artifact_id: str, *, project: str | None = None) -> dict | None:
        """Load artifact metadata."""
        url = self._url(f"assets/{quote(artifact_id, safe='')}")
        try:
            response = self._session.get(url, **self._project_query(project))
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            if exc.response is not None and exc.response.status_code == 409:
                raise
            return None

    def list_assets(self, limit: int | None = None, **filters) -> list[dict]:
        """List assets with optional filters."""
        url = self._url("assets/")
        params = {"project": self.project, **filters} if self.project is not None else filters.copy()
        if limit:
            params["limit"] = limit

        response = self._session.get(url, params=params)
        response.raise_for_status()
        return response.json().get("assets", [])

    def query(self, **filters) -> list[dict]:
        """Query runs with filters."""
        return self.list_runs(**filters)

    def save_metric(self, run_id: str, name: str, value: float, step: int = 0) -> None:
        """Save a single metric value."""
        url = self._url("metrics/")
        payload = {
            "run_id": run_id,
            "name": name,
            "value": value,
            "step": step,
        }
        params = _worker_scope(run_id, None, self.project)
        response = self._session.post(url, json=payload, **({"params": params} if params else {}))
        response.raise_for_status()

    def get_metrics(self, run_id: str, name: str | None = None) -> list[dict]:
        """Get metrics for a run."""
        url = self._url(f"runs/{quote(run_id, safe='')}/metrics")
        project = _worker_scope(run_id, None, self.project).get("project")
        response = self._session.get(url, **self._project_query(project))
        response.raise_for_status()
        metrics = response.json().get("metrics", [])
        if name:
            return [m for m in metrics if m["name"] == name]
        return metrics

    def save_experiment(
        self,
        experiment_id: str,
        name: str,
        description: str = "",
        tags: dict = None,
        *,
        project: str | None = None,
    ) -> None:
        """Save experiment metadata."""
        url = self._url("experiments/")
        payload = {
            "experiment_id": experiment_id,
            "name": name,
            "description": description,
            "tags": tags or {},
            "project": project if project is not None else (tags or {}).get("project", self.project),
        }
        response = self._session.post(url, json=payload)
        response.raise_for_status()

    def log_experiment_run(
        self,
        experiment_id: str,
        run_id: str,
        metrics: dict = None,
        parameters: dict = None,
    ) -> None:
        """Log a run to an experiment."""
        url = self._url(f"experiments/{quote(experiment_id, safe='')}/runs")
        payload = {
            "run_id": run_id,
            "metrics": metrics,
            "parameters": parameters,
        }
        response = self._session.post(url, json=payload, **self._project_query())
        response.raise_for_status()

    def list_experiments(self) -> list[dict]:
        """List all experiments."""
        url = self._url("experiments/")
        response = self._session.get(url, **self._project_query())
        response.raise_for_status()
        return response.json().get("experiments", [])

    def get_experiment(self, experiment_id: str) -> dict | None:
        """Get experiment details."""
        url = self._url(f"experiments/{quote(experiment_id, safe='')}")
        try:
            response = self._session.get(url, **self._project_query())
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            if exc.response is not None and exc.response.status_code == 409:
                raise
            return None

    def update_experiment_project(self, experiment_name: str, project_name: str) -> None:
        """Update the project for an experiment."""
        url = self._url(f"experiments/{quote(experiment_name, safe='')}/project")
        payload = {"project_name": project_name}
        response = self._session.put(url, json=payload, **self._project_query())
        response.raise_for_status()

    def log_model_metrics(
        self,
        project: str,
        model_name: str,
        metrics: dict[str, float],
        run_id: str | None = None,
        environment: str | None = None,
        tags: dict | None = None,
    ) -> None:
        """Log production model metrics."""
        url = self._url("metrics/log")
        payload = {
            "project": project,
            "model_name": model_name,
            "metrics": metrics,
            "run_id": run_id,
            "environment": environment,
            "tags": tags,
        }
        response = self._session.post(url, json=payload)
        response.raise_for_status()

    def list_model_metrics(
        self,
        project: str | None = None,
        model_name: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """List logged model metrics."""
        url = self._url("metrics")
        params = {"limit": limit, **self._project_query(project).get("params", {})}
        if model_name:
            params["model_name"] = model_name

        response = self._session.get(url, params=params)
        response.raise_for_status()
        return response.json().get("metrics", [])

    def save_trace_event(self, event: dict) -> None:
        """Save a trace event."""
        url = self._url("traces/")
        response = self._session.post(url, json=event, **self._project_query(event.get("project")))
        response.raise_for_status()

    def save_pipeline_definition(self, pipeline_name: str, definition: dict) -> None:
        """Save pipeline definition."""
        url = self._url("pipelines/")
        payload = {"pipeline_name": pipeline_name, "definition": definition}
        response = self._session.post(url, json=payload)
        response.raise_for_status()

    def update_pipeline_project(self, pipeline_name: str, project_name: str) -> None:
        """Update the project for a pipeline."""
        url = self._url(f"pipelines/{quote(pipeline_name, safe='')}/project")
        payload = {"project_name": project_name}
        response = self._session.put(url, json=payload, **self._project_query())
        response.raise_for_status()

    def get_statistics(self) -> dict:
        """Get global statistics."""
        url = self._url("stats/")
        response = self._session.get(url, **self._project_query())
        response.raise_for_status()
        return response.json()


class RemoteArtifactStore(ArtifactStore):
    """Remote artifact storage using FlowyML API."""

    def __init__(
        self,
        api_url: str,
        local_cache_dir: str = ".flowyml/cache/artifacts",
        api_token: str | None = None,
        *,
        project: str | None = None,
    ):
        """Initialize remote artifact store.

        Args:
            api_url: Base URL of the FlowyML API
            local_cache_dir: Directory to cache downloaded artifacts
            api_token: Optional API token for authentication
            project: Default owner for asset reads and writes
        """
        self.project = project
        self.api_url = api_url.rstrip("/")
        self.local_cache = Path(local_cache_dir)
        self.local_cache.mkdir(parents=True, exist_ok=True)
        self._session = requests.Session()
        if api_token:
            self._session.headers.update({"Authorization": f"Bearer {api_token}"})

    def _url(self, path: str) -> str:
        return f"{self.api_url}/{path.lstrip('/')}"

    def save(self, artifact: Any, path: str, metadata: dict | None = None) -> str:
        """Save artifact to remote server.

        This method handles serialization (if needed), metadata creation/validation,
        and file upload to the remote server.

        Args:
            artifact: Object to save
            path: Path/identifier for the artifact
            metadata: Optional metadata dictionary

        Returns:
            The remote path or identifier
        """
        import pickle
        import hashlib
        import tempfile

        # 1. Determine artifact_id
        if metadata and metadata.get("artifact_id"):
            artifact_id = metadata["artifact_id"]
        else:
            # Generate deterministic ID from path if not provided
            artifact_id = hashlib.md5(path.encode()).hexdigest()

        # 2. Serialize locally to a temporary file
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            pickle.dump(artifact, tmp)
            tmp_path = Path(tmp.name)

        try:
            # 3. Ensure metadata exists on server
            # We try to load it first. If not found, we create a placeholder.
            # This is critical because the upload endpoint requires existing metadata.
            info = metadata or {}
            params = _worker_scope(info.get("run_id"), info.get("project"), self.project)
            query = {"params": params} if params else {}
            if not self.load_artifact_metadata(artifact_id, project=params.get("project")):
                create_url = self._url("assets/")
                payload = {
                    "artifact_id": artifact_id,
                    "name": metadata.get("name", "unknown") if metadata else "unknown",
                    "type": type(artifact).__name__,
                    "run_id": metadata.get("run_id", "unknown") if metadata else "unknown",
                    "step": metadata.get("step", "unknown") if metadata else "unknown",
                    "project": params.get("project"),
                    "metadata": metadata or {},
                }
                self._session.post(create_url, json=payload, **query).raise_for_status()

            # 4. Upload content
            upload_url = self._url(f"assets/{quote(artifact_id, safe='')}/upload")
            with open(tmp_path, "rb") as f:
                # Use a generic filename for pickle dump
                files = {"file": ("artifact.pkl", f)}
                if params.get("run_file_id"):
                    query = {"params": {**params, "run_id": info["run_id"]}}
                response = self._session.post(upload_url, files=files, **query)
                response.raise_for_status()

            remote_path = response.json().get("path")
            return remote_path or path

        finally:
            if tmp_path.exists():
                tmp_path.unlink()

    def materialize(
        self,
        obj: Any,
        name: str,
        run_id: str,
        step_name: str,
        project_name: str = "default",
    ) -> str:
        """Materialize artifact to remote storage.

        Uses registered materializers if available, otherwise falls back to cloudpickle.
        Handles directory compression if materializer produces a directory.
        """
        from flowyml.storage.materializers.base import get_materializer

        from flowyml.storage.artifacts import _record_materializer, step_artifact_id

        artifact_id = step_artifact_id(run_id, step_name, name)
        params = _worker_scope(run_id, None, self.project)
        params.setdefault("project", project_name)

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            file_path = temp_path / "payload"
            basename = Path(name).name

            # 1. Materialize locally
            materializer = get_materializer(obj)
            if materializer:
                materializer.save(obj, file_path)
                if file_path.is_dir():
                    _record_materializer(file_path, materializer)
                    upload_path = Path(shutil.make_archive(str(file_path), "zip", file_path))
                    filename = f"{basename}.zip"
                else:
                    upload_path = file_path
                    filename = basename
            else:
                # Fallback to cloudpickle
                upload_path = temp_path / "payload.pkl"
                with open(upload_path, "wb") as f:
                    cloudpickle.dump(obj, f)
                filename = f"{basename}.pkl"

            # 2. Create metadata
            create_url = self._url("assets/")
            payload = {
                "artifact_id": artifact_id,
                "name": name,
                "type": type(obj).__name__,  # Store simple type name for reference
                # Store full type path in metadata for robust loading
                "run_id": run_id,
                "step": step_name,
                "project": params["project"],
                "metadata": {
                    "type_module": type(obj).__module__,
                    "type_name": type(obj).__name__,
                },
            }
            # Ensure we don't fail if it already exists (idempotency)
            # The API should handle upserts or we check existence.
            # For now, we post. If it exists, we might get 409 or it updates.
            # Our current API implementation updates if exists.
            self._session.post(create_url, json=payload, params=params).raise_for_status()

            # 3. Upload content
            upload_url = self._url(f"assets/{quote(artifact_id, safe='')}/upload")
            with open(upload_path, "rb") as f:
                files = {"file": (filename, f)}
                upload_params = {**params, "run_id": run_id} if params.get("run_file_id") else params
                response = self._session.post(upload_url, files=files, params=upload_params)
                response.raise_for_status()

            return response.json().get("path")

    def _asset_reference(self, path, project=None):
        """Decode an immutable upload location, legacy file path or plain artifact ID."""
        project = self.project if project is None else project
        parts = Path(path).parts
        artifact_id = path
        version = None
        if len(parts) >= 6 and parts[-6] == ".uploads":
            version, label, _, artifact_id, _ = parts[-5:]
            if label == "u":
                owner = ""
            elif label.startswith("p-"):
                owner = unquote(label[2:])
            else:
                raise ValueError("Invalid project in the uploaded artifact path")
            if project is not None and owner != project:
                raise ValueError("Artifact path belongs to a different project")
            project = owner
        elif len(parts) >= 4:
            # Previously uploaded files ended in project/run/asset/filename.
            # Unqualified reads still work for historical, uniquely named assets.
            artifact_id = parts[-2]
            if project is None and self.load_artifact_metadata(artifact_id) is None:
                project = "" if parts[-4] == "default" else parts[-4]
        elif len(parts) >= 2 and self.load_artifact_metadata(parts[-2], project=project):
            artifact_id = parts[-2]
        return artifact_id, project, version

    def load(self, path: str, *, project: str | None = None) -> Any:
        """Load artifact from remote storage.

        Args:
            path: The remote path or artifact ID.
            project: Project that owns the artifact.

        Returns:
            The deserialized object.
        """
        import hashlib
        from email.message import Message
        import pickle
        from flowyml.storage.materializers.base import get_materializer_by_type_name

        artifact_id, project, version = self._asset_reference(path, project)
        meta = self.load_artifact_metadata(artifact_id, project=project)

        download_url = self._url(f"assets/{quote(artifact_id, safe='')}/download")
        params = {"project": project} if project is not None else {}
        if version:
            params["version"] = version
        query = {"params": params} if params else {}
        response = self._session.get(download_url, stream=True, **query)
        response.raise_for_status()

        key = (
            artifact_id
            if Path(artifact_id).name == artifact_id and artifact_id not in {"", ".", ".."}
            else hashlib.sha256(artifact_id.encode()).hexdigest()
        )
        cache = self.local_cache
        if project is not None:
            owner = hashlib.sha256(f"{self.api_url}\0{project}".encode()).hexdigest()
            cache = cache / ".owners" / owner
        local_path = cache / key
        if version:
            local_path = local_path / hashlib.sha256(version.encode()).hexdigest()
        local_path.mkdir(parents=True, exist_ok=True)

        disposition = Message()
        disposition["Content-Disposition"] = response.headers.get("content-disposition", "")
        filename = Path(disposition.get_filename() or "content").name
        if filename in {"", ".", ".."}:
            filename = "content"
        file_path = load_path = local_path / filename
        if filename.endswith(".zip"):
            # Keep immutable bundles by content. Multiple readers can publish
            # the same download, and a replacement cannot mix framework files.
            with tempfile.TemporaryDirectory(dir=local_path) as tmp:
                archive = Path(tmp) / "download.zip"
                digest = hashlib.sha256()
                with archive.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=8192):
                        digest.update(chunk)
                        handle.write(chunk)
                load_path = local_path / digest.hexdigest()
                if not load_path.is_dir():
                    staging = Path(tmp) / "bundle"
                    shutil.unpack_archive(archive, staging)
                    try:
                        staging.rename(load_path)
                    except OSError:
                        if not load_path.is_dir():
                            raise
            metadata_file = load_path / "metadata.json"
            if metadata_file.is_file():
                import json
                from flowyml.storage.artifacts import LocalArtifactStore

                manifest = json.loads(metadata_file.read_text())
                if "flowyml_materializer" in manifest or manifest.get("serializer") == "cloudpickle":
                    return LocalArtifactStore._load_bundle(load_path)
        elif version:
            with tempfile.TemporaryDirectory(dir=local_path) as tmp:
                staged = Path(tmp) / "download"
                with staged.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=8192):
                        handle.write(chunk)
                staged.replace(file_path)
        else:
            with open(file_path, "wb") as handle:
                for chunk in response.iter_content(chunk_size=8192):
                    handle.write(chunk)

        # 5. Deserialize
        # A. Try Pickle/Cloudpickle
        if filename.endswith(".pkl"):
            with open(file_path, "rb") as f:
                return pickle.load(f)

        # B. Try Materializer using metadata
        if meta:
            # Try to construct full type name
            type_info = meta.get("metadata") or meta
            type_module = type_info.get("type_module")
            type_name = type_info.get("type_name")

            if type_module and type_name:
                full_type_name = f"{type_module}.{type_name}"
                materializer = get_materializer_by_type_name(full_type_name)
                if materializer:
                    return materializer.load(load_path)

            # Fallback: try simple type name from 'type' field
            simple_type = meta.get("type")
            if simple_type:
                # This is less reliable but worth a try
                # We need to iterate registry to find matching class name
                # This is handled by get_materializer_by_type_name logic for simple names
                # But we need a dummy module prefix to trigger that logic if we only have simple name?
                # Actually get_materializer_by_type_name handles simple name matching too.
                materializer = get_materializer_by_type_name(simple_type)
                if materializer:
                    return materializer.load(load_path)

        # C. Fallback: Return path
        # If we can't deserialize, we return the path so the user can handle it manually.
        return load_path

    def load_artifact_metadata(self, artifact_id: str, *, project: str | None = None) -> dict | None:
        """Helper to load metadata."""
        url = self._url(f"assets/{quote(artifact_id, safe='')}")
        try:
            project = self.project if project is None else project
            query = {"params": {"project": project}} if project is not None else {}
            response = self._session.get(url, **query)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except Exception:
            return None

    def exists(self, path: str) -> bool:
        """Check whether the specified asset has been recorded by its owner."""
        artifact_id, project, _ = self._asset_reference(path)
        return bool(self.load_artifact_metadata(artifact_id, project=project))

    def delete(self, path: str) -> None:
        """Delete the asset in its owning project."""
        artifact_id, project, version = self._asset_reference(path)
        params = {"project": project} if project is not None else {}
        if version:
            current = self.load_artifact_metadata(artifact_id, project=project) or {}
            if Path(current.get("path") or "").parts[-5:-4] != (version,):
                raise FileNotFoundError("The uploaded version is no longer the current asset")
            params["version"] = version
        url = self._url(f"assets/{quote(artifact_id, safe='')}")
        self._session.delete(url, **({"params": params} if params else {})).raise_for_status()

    def list_artifacts(self, prefix: str = "") -> list[str]:
        """List artifacts."""
        url = self._url("assets/")
        params = {"limit": 1000}
        if self.project is not None:
            params["project"] = self.project
        response = self._session.get(url, params=params)
        if response.status_code != 200:
            return []

        assets = response.json().get("assets", [])
        paths = [a.get("path") for a in assets if a.get("path")]

        if prefix:
            return [p for p in paths if p.startswith(prefix)]
        return paths
