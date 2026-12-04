"""Artifact storage backends for flowyml."""

import shutil
import json
import os
import tempfile
from dataclasses import dataclass
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any
import pickle
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5
from filelock import FileLock


def step_artifact_id(run_id: str, step_name: str, name: str) -> str:
    """Keep legacy IDs for ordinary names and give hierarchical outputs a single URL segment."""
    identifier = f"{run_id}_{step_name}_{name}"
    if "/" in identifier or "\\" in identifier:
        return uuid5(NAMESPACE_URL, json.dumps([run_id, step_name, name])).hex
    return identifier


_VALUE_DIR = ".flowyml-values"
_LEGACY_READERS = {
    "pandas_dataframe": "PandasMaterializer",
    "pandas_series": "PandasMaterializer",
    "numpy_array": "NumPyMaterializer",
    "sklearn_model": "SklearnMaterializer",
    "pytorch_model": "PyTorchMaterializer",
    "pytorch_tensor": "PyTorchMaterializer",
    "pytorch_object": "PyTorchMaterializer",
    "tensorflow_keras_model": "TensorFlowMaterializer",
    "tensorflow_tensor": "TensorFlowMaterializer",
    "tensorflow_variable": "TensorFlowMaterializer",
    "keras_model": "KerasMaterializer",
}


def _component(value):
    if not value or value in {".", ".."}:
        raise ValueError(f"Invalid artifact path component: {value!r}")
    encoded = quote(value, safe="")
    return "%2E" + encoded[1:] if encoded.startswith(".") else encoded


def _record_materializer(directory, materializer):
    path = directory / "metadata.json"
    metadata = json.loads(path.read_text()) if path.is_file() else {}
    cls = type(materializer)
    metadata["flowyml_materializer"] = f"{cls.__module__}.{cls.__qualname__}"
    path.write_text(json.dumps(metadata, indent=2))


@dataclass
class _StoredOutputs:
    value: Any
    container: str
    names: list[str]
    uris: list[str | None]


class ArtifactStore(ABC):
    """Base class for artifact storage backends."""

    @abstractmethod
    def save(self, artifact: Any, path: str, metadata: dict | None = None) -> str:
        """Save an artifact to storage.

        Args:
            artifact: The artifact to save
            path: Storage path for the artifact
            metadata: Optional metadata dictionary

        Returns:
            Full path where artifact was saved
        """
        pass

    @abstractmethod
    def load(self, path: str) -> Any:
        """Load an artifact from storage.

        Args:
            path: Storage path of the artifact

        Returns:
            The loaded artifact
        """
        pass

    @abstractmethod
    def exists(self, path: str) -> bool:
        """Check if artifact exists at path."""
        pass

    @abstractmethod
    def delete(self, path: str) -> None:
        """Delete artifact at path."""
        pass

    @abstractmethod
    def list_artifacts(self, prefix: str = "") -> list[str]:
        """List all artifacts with optional prefix filter."""
        pass

    def materialize(
        self,
        obj: Any,
        name: str,
        run_id: str,
        step_name: str,
        project_name: str = "default",
    ) -> str:
        """Materialize artifact to structured storage.

        Args:
            obj: Object to materialize
            name: Name of the artifact
            run_id: ID of the current run
            step_name: Name of the step producing the artifact
            project_name: Name of the project

        Returns:
            Path where artifact was saved
        """
        pass


class LocalArtifactStore(ArtifactStore):
    """Local filesystem artifact storage."""

    @staticmethod
    def is_materialized_bundle(path: Path) -> bool:
        return path.parent.name == _VALUE_DIR and not path.is_symlink() and (path / "metadata.json").is_file()

    def __init__(self, base_path: str = ".flowyml/artifacts"):
        """Initialize local artifact store.

        Args:
            base_path: Base directory for storing artifacts
        """
        self.base_path = Path(base_path)
        self.base_path.mkdir(parents=True, exist_ok=True)

    def save(self, artifact: Any, path: str, metadata: dict | None = None) -> str:
        """Save artifact to local filesystem.

        Args:
            artifact: The artifact to save
            path: Relative path for the artifact
            metadata: Optional metadata dictionary

        Returns:
            Full path where artifact was saved
        """
        full_path = self.base_path / path
        full_path.parent.mkdir(parents=True, exist_ok=True)

        # Save artifact using pickle by default
        with open(full_path, "wb") as f:
            pickle.dump(artifact, f)

        # Save metadata if provided
        if metadata:
            metadata_path = full_path.with_name(full_path.name + ".meta.json")
            import json

            with open(metadata_path, "w") as f:
                json.dump(metadata, f, indent=2)

        return str(full_path.resolve())

    def _path(self, path):
        candidate = Path(path)
        if candidate.is_absolute() or (not self.base_path.is_absolute() and candidate.is_relative_to(self.base_path)):
            return candidate
        return self.base_path / candidate

    def load(self, path: str) -> Any:
        """Load artifact from local filesystem.

        Args:
            path: Relative or absolute path to the artifact

        Returns:
            The loaded artifact
        """
        full_path = self._path(path)
        if full_path.parent.name == _VALUE_DIR and full_path.parent.is_dir():
            with FileLock(full_path.parent / f".{full_path.name}.lock"):
                return self._load_bundle(full_path)

        if not full_path.exists():
            raise FileNotFoundError(f"Artifact not found at {full_path}")

        if full_path.is_dir():
            return self._load_bundle(full_path)
        with open(full_path, "rb") as f:
            return pickle.load(f)

    @staticmethod
    def _load_bundle(path: Path, *, allow_aggregate=True) -> Any:
        from flowyml.storage.materializers.base import materializer_registry

        if not path.is_dir():
            raise FileNotFoundError(f"Artifact not found at {path}")
        meta_path = path / "metadata.json"
        metadata = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
        if metadata.get("format") == "flowyml_outputs":
            if not allow_aggregate:
                raise ValueError(f"An output reference must name an individual artifact: {path}")
            root = path.parent.parent.resolve()
            items = {}
            for name, location in metadata["outputs"]:
                if location is None:
                    items[name] = None
                    continue
                member = (root / location).resolve()
                if member == path.resolve() or not member.is_relative_to(root) or member.parent.name != _VALUE_DIR:
                    raise ValueError(f"Invalid output reference for {name} in {path}")
                with FileLock(member.parent / f".{member.name}.lock"):
                    if not LocalArtifactStore.is_materialized_bundle(member):
                        raise FileNotFoundError(f"Output {name} is missing from {path}")
                    items[name] = LocalArtifactStore._load_bundle(member, allow_aggregate=False)
            if metadata["container"] == "dict":
                return items
            return tuple(items.values()) if metadata["container"] == "tuple" else list(items.values())
        if metadata.get("serializer") == "cloudpickle":
            with (path / "data.pkl").open("rb") as handle:
                return pickle.load(handle)
        reader = metadata.get("flowyml_materializer") or _LEGACY_READERS.get(metadata.get("type"))
        if not reader and (path / "inference.nc").is_file():
            reader = "PyMCMaterializer"
        for materializer in materializer_registry.list_materializers().values():
            if reader in {materializer.__name__, f"{materializer.__module__}.{materializer.__qualname__}"}:
                return materializer().load(path)
        raise ValueError(
            f"No registered materializer for {reader or path}. Import the materializer used to write this artifact.",
        )

    def exists(self, path: str) -> bool:
        """Check if artifact exists.

        Args:
            path: Relative path to check

        Returns:
            True if artifact exists, False otherwise
        """
        full_path = self._path(path)
        return full_path.exists()

    def delete(self, path: str) -> None:
        """Delete artifact from filesystem.

        Args:
            path: Relative path to delete
        """
        full_path = self._path(path)
        if full_path.parent.name == _VALUE_DIR and full_path.parent.is_dir():
            with FileLock(full_path.parent / f".{full_path.name}.lock"):
                if full_path.is_dir():
                    shutil.rmtree(full_path)
            return
        if full_path.exists():
            if full_path.is_dir():
                shutil.rmtree(full_path)
            else:
                full_path.unlink()

            # Also delete metadata if exists
            metadata_path = full_path.with_name(full_path.name + ".meta.json")
            if not metadata_path.exists():
                metadata_path = full_path.with_suffix(".meta.json")
            if full_path.parent.name != _VALUE_DIR and metadata_path.is_file():
                metadata_path.unlink()

    def list_artifacts(self, prefix: str = "") -> list[str]:
        """List all artifacts with optional prefix.

        Args:
            prefix: Optional prefix filter

        Returns:
            List of artifact paths
        """
        search_path = self._path(prefix) if prefix else self.base_path

        if not search_path.exists():
            return []

        base = self.base_path.resolve()
        search_path = search_path.resolve()
        if self.is_materialized_bundle(search_path) or search_path.is_file():
            return [str(search_path.relative_to(base))]
        artifacts = []
        for root, dirs, files in os.walk(search_path):
            folder = Path(root)
            if folder.name == _VALUE_DIR:
                # Each published directory is one reloadable artifact. Its framework
                # payload and metadata can contain several files.
                artifacts.extend(
                    str((folder / name).relative_to(base)) for name in dirs if not name.startswith(".tmp-")
                )
                dirs.clear()
            else:
                artifacts.extend(
                    str((folder / name).relative_to(base)) for name in files if not name.endswith(".meta.json")
                )

        return sorted(artifacts)

    def get_metadata(self, path: str) -> dict | None:
        """Get metadata for an artifact.

        Args:
            path: Relative path to the artifact

        Returns:
            Metadata dictionary or None if no metadata exists
        """
        full_path = self._path(path)
        if full_path.is_dir():
            metadata_path = full_path / "metadata.json"
        else:
            metadata_path = full_path.with_name(full_path.name + ".meta.json")
            if not metadata_path.exists():
                metadata_path = full_path.with_suffix(".meta.json")  # Previously written plain pickle files.

        if not metadata_path.exists():
            return None

        import json

        with open(metadata_path) as f:
            return json.load(f)

    def size(self, path: str) -> int:
        """Get size of artifact in bytes.

        Args:
            path: Relative path to the artifact

        Returns:
            Size in bytes
        """
        full_path = self._path(path)
        if full_path.is_dir():
            return sum(file.stat().st_size for file in full_path.rglob("*") if file.is_file())
        if full_path.exists():
            return full_path.stat().st_size
        return 0

    def materialize_aggregate(self, *, obj, outputs, uris, **location):
        """Reference already saved members when they fully describe the returned collection."""
        members = None
        if type(obj) is dict and obj.keys() == outputs.keys():  # noqa: E721 - preserve custom mapping materializers
            members = list(obj.items())
        elif type(obj) in {tuple, list} and len(obj) == len(outputs):
            members = list(zip(outputs, obj, strict=True))
        if members and all(value is None or name in uris for name, value in members):
            names = [name for name, _ in members]
            obj = _StoredOutputs(obj, type(obj).__name__, names, [uris.get(name) for name in names])
        return self.materialize(obj=obj, **location)

    def materialize(
        self,
        obj: Any,
        name: str,
        run_id: str,
        step_name: str,
        project_name: str = "default",
        *,
        run_start_time: str | None = None,
    ) -> str:
        """Materialize artifact to structured storage."""
        from datetime import datetime
        from flowyml.storage.materializers.base import get_materializer
        import cloudpickle

        date_str = datetime.now().strftime("%Y-%m-%d")
        parts = [_component(part) for part in name.split("/")]
        root = self.base_path / _component(project_name) / date_str / _component(run_id)
        if run_start_time:
            root = root / "attempts" / _component(run_start_time)
        root = root / "data" / _component(step_name)
        if isinstance(obj, _StoredOutputs) and any(
            uri and not Path(uri).resolve().is_relative_to(root.resolve()) for uri in obj.uris
        ):
            # Individual members may have finished on opposite sides of midnight.
            obj = obj.value
        # A logical output can also be the parent of another output, e.g.
        # "features" and "features/raw.v1". Keep values separate from namespaces.
        parent = root.joinpath(*parts[:-1], _VALUE_DIR)
        parent.mkdir(parents=True, exist_ok=True)
        destination = parent / parts[-1]
        with tempfile.TemporaryDirectory(dir=parent, prefix=".tmp-") as tmp:
            staging = Path(tmp) / "bundle"
            staging.mkdir()
            materializer = get_materializer(obj)
            metadata_file = staging / "metadata.json"
            if isinstance(obj, _StoredOutputs):
                refs = [
                    (name, os.path.relpath(uri, root.resolve()) if uri else None)
                    for name, uri in zip(obj.names, obj.uris, strict=True)
                ]
                metadata_file.write_text(
                    json.dumps({"format": "flowyml_outputs", "container": obj.container, "outputs": refs}),
                )
            elif materializer:
                materializer.save(obj, staging)
                _record_materializer(staging, materializer)
            else:
                with (staging / "data.pkl").open("wb") as handle:
                    cloudpickle.dump(obj, handle)
                metadata = {
                    "type": type(obj).__name__,
                    "serializer": "cloudpickle",
                    "format": "pickle",
                    "file": "data.pkl",
                }
                metadata_file.write_text(json.dumps(metadata, indent=2))
            with FileLock(parent / f".{destination.name}.lock"):
                backup = Path(tmp) / "previous"
                if destination.exists():
                    destination.rename(backup)
                try:
                    staging.rename(destination)
                except OSError:
                    if backup.exists():
                        backup.rename(destination)
                    raise
        return str(destination.resolve())
