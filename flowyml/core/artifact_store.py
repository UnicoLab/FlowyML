"""Artifact Store — Cross-group artifact persistence for remote execution.

When running per-group on Vertex AI, each group runs in its own container.
Step outputs from group A need to be available as inputs to group B.
This module provides artifact stores backed by GCS or local filesystem,
using the FlowyML materializer system for type-aware serialization.

Serialization is handled by the materializer registry:
    - FlowyML Artifact types → metadata JSON + cloudpickle data
    - ArviZ InferenceData → netCDF
    - pandas DataFrame → parquet
    - numpy ndarray → .npy
    - Everything else → cloudpickle (handles PyMC, sklearn, closures, etc.)

Usage inside step runner:
    store = GCSArtifactStore("gs://bucket/staging", run_id="abc123")
    store.save("payment_dataset", df)       # After group A completes
    df = store.load("payment_dataset")      # At group B start
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("flowyml.artifact_store.gcs")


class GCSArtifactStore:
    """GCS-backed artifact store for cross-group artifact passing.

    Uses the materializer registry to serialize objects with the best
    available strategy for each type. A metadata sidecar (.meta.json)
    records which materializer and file extension were used.

    Args:
        bucket_uri: GCS bucket URI (e.g., "gs://bucket-name/staging")
        run_id: Unique run identifier for namespacing
    """

    def __init__(self, bucket_uri: str, run_id: str):
        from flowyml.utils.run_logs import run_directory

        self.bucket_uri = bucket_uri.rstrip("/")
        self.run_id = run_directory(Path(), run_id).name
        self._prefix = f"{self.bucket_uri}/runs/{self.run_id}/artifacts"
        self._bucket_name, _, self._blob_prefix = self._prefix.removeprefix("gs://").partition("/")
        self._storage_bucket = None

    def _bucket(self):
        if self._storage_bucket is None:
            from google.cloud import storage

            self._storage_bucket = storage.Client().bucket(self._bucket_name)
        return self._storage_bucket

    def _blob(self, relative):
        path = _artifact_name(relative)
        return self._bucket().blob(f"{self._blob_prefix}/{path.as_posix()}")

    def save(self, name: str, value: Any) -> str:
        """Publish the local materializer's files, then its commit sidecar."""
        with tempfile.TemporaryDirectory() as tmp:
            local = LocalArtifactStore(tmp, self.run_id)
            primary = Path(local.save(name, value)).relative_to(local._dir).as_posix()
            sidecar = local._base_path(f"{name}.meta.json")
            meta = json.loads(sidecar.read_text())
            members = []
            for filename in meta["files"]:
                path = sidecar.parent / filename
                relative = path.relative_to(local._dir).as_posix()
                self._blob(relative).upload_from_filename(str(path))
                members.append(relative)
            # GCS sidecars identify objects relative to the run artifact prefix.
            meta["files"] = members
            self._blob(f"{name}.meta.json").upload_from_string(
                json.dumps(meta, indent=2),
                content_type="application/json",
            )
        uri = f"{self._prefix}/{primary}"
        logger.info("Saved artifact to GCS: %s (%s bytes)", uri, meta["total_size_bytes"])
        return uri

    def load(self, name: str) -> Any:
        """Restore a typed artifact, including legacy sidecars and pickle-only runs."""
        with tempfile.TemporaryDirectory() as tmp:
            local = LocalArtifactStore(tmp, self.run_id)
            base = local._base_path(name)
            base.parent.mkdir(parents=True, exist_ok=True)
            sidecar = self._blob(f"{name}.meta.json")
            if sidecar.exists():
                meta = json.loads(sidecar.download_as_string())
                files = meta.get("files") or [name + meta.get("extension", ".pkl")]
                local._write_json(local._base_path(f"{name}.meta.json"), meta)
            else:
                files = [f"{name}.pkl"]
            for filename in files:
                member = _artifact_name(filename)
                # Early sidecars used the basename of each uploaded object.
                path = base.parent / member if len(member.parts) == 1 else local._base_path(filename)
                path.parent.mkdir(parents=True, exist_ok=True)
                self._blob(filename).download_to_filename(str(path))
            return local.load(name)

    def exists(self, name: str) -> bool:
        """Check the sidecar, with a fallback for older pickle-only runs."""
        _artifact_name(name)
        return self._blob(f"{name}.meta.json").exists() or self._blob(f"{name}.pkl").exists()

    def list_artifacts(self) -> list[str]:
        prefix = self._blob_prefix + "/"
        names = [blob.name.removeprefix(prefix) for blob in self._bucket().list_blobs(prefix=prefix)]
        sidecars = {name.removesuffix(".meta.json") for name in names if name.endswith(".meta.json")}
        legacy = {
            name.removesuffix(".pkl") for name in names if name.endswith(".pkl") and not name.endswith(".data.pkl")
        }
        return sorted(sidecars | legacy)


def _artifact_name(name) -> Path:
    path = Path(name)
    if not path.parts or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Invalid artifact name {name!r}")
    return path


class LocalArtifactStore:
    """Local filesystem artifact store (for local execution and testing).

    Same interface as GCSArtifactStore but uses local disk.
    Uses the materializer registry for type-aware serialization.
    """

    def __init__(self, base_dir: str | Path, run_id: str, *, read_only: bool = False):
        self.base_dir = Path(base_dir)
        self.run_id = run_id
        from flowyml.utils.run_logs import run_directory

        self._dir = run_directory(self.base_dir, run_id) / "artifacts"
        self._read_only = read_only
        if not read_only:
            self._dir.mkdir(parents=True, exist_ok=True)
        elif not self._dir.is_dir():
            raise FileNotFoundError(f"Missing mounted FlowyML artifacts at {self._dir}")

    def _base_path(self, name):
        path = self._dir / _artifact_name(name)
        if not path.resolve().is_relative_to(self._dir.resolve()):
            raise ValueError(f"Invalid artifact name {name!r}")
        return path

    def _write_json(self, path: Path, payload: dict) -> None:
        if self._read_only:
            raise OSError("Cannot write to a mounted input")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            staged = Path(handle.name)
            try:
                json.dump(payload, handle, indent=2)
            except Exception:
                staged.unlink(missing_ok=True)
                raise
        try:
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)

    def write_step_results(self, steps: dict, *, final: bool) -> None:
        """Publish the outcome of each logical step inside this worker's Azure output."""
        self._write_json(self._dir.parent / "step-results.json", {"final": final, "steps": steps})

    def save(self, name: str, value: Any) -> str:
        """Save artifact to local disk using materializer."""
        from flowyml.core.materializers import materializer_registry

        if self._read_only:
            raise OSError("Cannot write to a mounted input")
        materializer = materializer_registry.get_materializer(value)
        mat_name = type(materializer).__name__
        artifact_type = type(value).__name__
        extension = materializer.get_extension()

        base_path = self._base_path(name)
        base_path.parent.mkdir(parents=True, exist_ok=True)
        # Isolate sidecars from other assets with the same prefix. Materializers
        # replace the suffix, so give them a sentinel suffix to preserve dotted names.
        with tempfile.TemporaryDirectory(dir=base_path.parent) as tmp:
            materializer.save(value, Path(tmp) / (base_path.name + ".artifact"))
            if not (Path(tmp) / (base_path.name + extension)).is_file():
                raise RuntimeError(f"Materializer {mat_name} did not write the primary file for {name}")
            produced_files = sorted(Path(tmp).iterdir())
            total_size = sum(f.stat().st_size for f in produced_files)
            for path in produced_files:
                path.replace(base_path.parent / path.name)

        # Write metadata sidecar
        meta = {
            "name": name,
            "materializer": mat_name,
            "artifact_type": artifact_type,
            # The registered base can match a subclass absent from the reader's type-name index.
            "materializer_type": next(
                (t.__name__ for t in materializer.ASSOCIATED_TYPES if isinstance(value, t)),
                artifact_type,
            ),
            "extension": extension,
            "files": [p.name for p in produced_files if not p.name.endswith(".meta.json")],
            "total_size_bytes": total_size,
        }
        if isinstance(value, (int, float, dict)):
            candidates = value if isinstance(value, dict) else {name: value}
            meta["metrics"] = {
                k: v
                for k, v in candidates.items()
                if isinstance(k, str) and (isinstance(v, int) or isinstance(v, float) and math.isfinite(v))
            }
        meta_path = self._base_path(name + ".meta.json")
        self._write_json(meta_path, meta)

        primary_path = self._dir / f"{name}{extension}"
        logger.info(
            "💾 Saved artifact locally: %s → %s (%s via %s, %.1f KB)",
            name,
            primary_path,
            artifact_type,
            mat_name,
            total_size / 1024,
        )
        return str(primary_path)

    def load(self, name: str) -> Any:
        """Load artifact from local disk using materializer."""
        from flowyml.core.materializers import materializer_registry

        meta = {}
        meta_path = self._base_path(name + ".meta.json")
        if meta_path.exists():
            meta = json.loads(meta_path.read_text())
            mat_name = meta.get("materializer", "CloudPickleMaterializer")
            artifact_type = meta.get("materializer_type", meta.get("artifact_type", "unknown"))
        else:
            mat_name = "CloudPickleMaterializer"
            artifact_type = "unknown"

        # Find materializer
        materializer = materializer_registry.get_materializer_for_type(artifact_type)
        if mat_name == "FlowyMLArtifactMaterializer":
            from flowyml.core.materializers import FlowyMLArtifactMaterializer

            materializer = FlowyMLArtifactMaterializer()
        elif mat_name == "CloudPickleMaterializer":
            from flowyml.core.materializers import CloudPickleMaterializer

            materializer = CloudPickleMaterializer()

        base_path = self._base_path(name)
        if (base_path.parent / f"{base_path.name}{meta.get('extension', '.pkl')}").exists():
            base_path = base_path.with_name(base_path.name + ".artifact")
        value = materializer.load(base_path)

        logger.info(
            "📦 Loaded artifact locally: %s (%s via %s)",
            name,
            artifact_type,
            mat_name,
        )
        return value

    def exists(self, name: str) -> bool:
        """Check if artifact exists."""
        meta_path = self._base_path(name + ".meta.json")
        if meta_path.exists():
            return True
        # Legacy fallback
        return (self._dir / f"{name}.pkl").exists()

    def list_artifacts(self) -> list[str]:
        """List all artifacts for this run."""
        sidecars = {
            p.relative_to(self._dir).as_posix().removesuffix(".meta.json") for p in self._dir.rglob("*.meta.json")
        }
        legacy = {
            p.relative_to(self._dir).as_posix().removesuffix(".pkl")
            for p in self._dir.rglob("*.pkl")
            if not p.name.endswith(".data.pkl")
        }
        return sorted(sidecars | legacy)


def create_artifact_store(
    run_id: str,
    staging_bucket: str | None = None,
    local_dir: str | None = None,
) -> GCSArtifactStore | LocalArtifactStore:
    """Factory to create the appropriate artifact store.

    Uses GCS if a staging bucket is provided, otherwise falls back to local.
    """
    if staging_bucket and staging_bucket.startswith("gs://"):
        return GCSArtifactStore(staging_bucket, run_id)
    else:
        base = local_dir or os.environ.get(
            "FLOWYML_ARTIFACT_DIR",
            "/tmp/flowyml_artifacts",  # noqa: S108
        )
        return LocalArtifactStore(base, run_id)
