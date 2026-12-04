"""Tests for automatic artifact materialization."""

import unittest
import json
from io import BytesIO
from zipfile import ZipFile
from unittest.mock import patch
from pathlib import Path
from datetime import datetime
import pandas as pd
import numpy as np

from flowyml import Pipeline, step, context
from flowyml.stacks.local import LocalStack
from flowyml.storage.artifacts import LocalArtifactStore


from tests.base import BaseTestCase


class TestArtifactMaterialization(BaseTestCase):
    """Test suite for automatic artifact materialization."""

    def setUp(self):
        """Set up test fixtures."""
        super().setUp()
        self.artifact_store = LocalArtifactStore(base_path=str(self.test_path / "artifacts"))

    def test_materialize_pandas_dataframe(self):
        """Test materialization of pandas DataFrame."""
        df = pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]})

        path = self.artifact_store.materialize(
            obj=df,
            name="test_df",
            run_id="test_run_123",
            step_name="test_step",
            project_name="test_project",
        )

        # Verify path structure
        self.assertIn("test_project", path)
        self.assertIn("test_run_123", path)
        self.assertIn("test_step", path)
        self.assertIn("test_df", path)

        # Verify directory exists
        self.assertTrue(Path(path).exists())

        # Verify data file exists (could be csv, parquet, or other format)
        path_obj = Path(path)
        data_files = list(path_obj.glob("data.*"))
        self.assertTrue(len(data_files) > 0, f"Should have at least one data file in {path}")

    def test_materialize_numpy_array(self):
        """Test materialization of numpy array."""
        arr = np.array([[1, 2], [3, 4]])

        path = self.artifact_store.materialize(
            obj=arr,
            name="test_array",
            run_id="test_run_456",
            step_name="compute",
            project_name="ml_project",
        )

        # Verify path structure
        self.assertIn("ml_project", path)
        self.assertIn("test_run_456", path)
        self.assertIn("compute", path)

        # Verify directory and .npy file exists
        path_dir = Path(path)
        self.assertTrue(path_dir.exists())
        # NumPy materializer creates data.npy
        npy_files = list(path_dir.glob("*.npy"))
        self.assertGreater(len(npy_files), 0, "Should have at least one .npy file")

    def test_materialize_unknown_type_fallback(self):
        """Test materialization fallback to pickle for unknown types."""
        custom_obj = {"custom": "data", "value": 42}

        path = self.artifact_store.materialize(
            obj=custom_obj,
            name="custom_data",
            run_id="test_run_789",
            step_name="process",
            project_name="test",
        )

        # Verify pickle file exists
        pickle_file = Path(path) / "data.pkl"
        self.assertTrue(pickle_file.exists())

        # Verify metadata
        metadata_file = Path(path) / "metadata.json"
        self.assertTrue(metadata_file.exists())

    def test_materialize_path_date_structure(self):
        """Test that materialization creates correct date-based folder structure."""
        df = pd.DataFrame({"x": [1, 2, 3]})

        path = self.artifact_store.materialize(
            obj=df,
            name="output",
            run_id="run_abc",
            step_name="step1",
            project_name="project1",
        )

        today = datetime.now().strftime("%Y-%m-%d")

        # Verify path contains today's date
        self.assertIn(today, path)

        # Verify full path structure: project / date / run_id / data / step / name
        path_parts = Path(path).parts
        self.assertIn("project1", path_parts)
        self.assertIn(today, path_parts)
        self.assertIn("run_abc", path_parts)
        self.assertIn("data", path_parts)
        self.assertIn("step1", path_parts)
        self.assertIn("output", path_parts)

    def test_reload_legacy_bundles_and_preserve_typed_pandas_fallback(self):
        frame = pd.DataFrame({"n": pd.array([1, None], dtype="Int64"), "label": pd.Categorical(["a", "b"])})
        frame.index = pd.date_range("2025-01-01", periods=2, tz="UTC", name="day")
        with patch.object(pd.DataFrame, "to_parquet", side_effect=ImportError("no parquet engine")):
            path = self.artifact_store.materialize(frame, "stats.v1", "run", "produce")
        pd.testing.assert_frame_equal(self.artifact_store.load(path), frame)
        self.assertEqual(self.artifact_store.get_metadata(path)["format"], "pickle")
        # Older stores wrote CSV and NumPy directories without a materializer ID.
        legacy = self.artifact_store.base_path / "legacy"
        legacy.mkdir()
        (legacy / "metadata.json").write_text(json.dumps({"type": "pandas_series", "format": "csv", "name": None}))
        pd.Series([7, 8]).to_csv(legacy / "data.csv")
        pd.testing.assert_series_equal(self.artifact_store.load("legacy"), pd.Series([7, 8]))
        (legacy / "metadata.json").write_text(json.dumps({"type": "numpy_array"}))
        np.save(legacy / "array.npy", np.array([3]))
        np.testing.assert_array_equal(self.artifact_store.load("legacy"), np.array([3]))

    def test_failed_replacement_preserves_parent_and_nested_artifacts(self):
        store = self.artifact_store
        args = {"run_id": "run", "step_name": "produce"}
        child = store.materialize(np.array([1]), "weights/v1", **args)
        original = store.materialize(np.array([2]), "weights", **args)
        reader = LocalArtifactStore(store.base_path)
        with patch("flowyml.storage.materializers.numpy.NumPyMaterializer.save", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                store.materialize(np.array([3]), "weights", **args)
        np.testing.assert_array_equal(reader.load(original), [2])
        np.testing.assert_array_equal(reader.load(child), [1])
        self.assertEqual(
            {(reader.base_path / item).resolve() for item in reader.list_artifacts()},
            {Path(child), Path(original)},
        )

    def test_plain_pickle_files_keep_individual_metadata_when_names_are_dotted(self):
        store = self.artifact_store
        first = store.save("first", "weights/model.v1", {"version": 1})
        second = store.save("second", "weights/model.v2", {"version": 2})
        self.assertEqual(store.load(first), "first")
        self.assertEqual(store.get_metadata(first), {"version": 1})
        store.delete(first)
        self.assertEqual(store.get_metadata(second), {"version": 2})

    def test_aggregate_reader_waits_during_member_replacement(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from filelock import FileLock

        store = self.artifact_store
        where = {"run_id": "run", "step_name": "produce"}
        child = store.materialize(1, "number", **where)
        group = store.materialize_aggregate(
            obj={"number": 1},
            outputs={"number": 1},
            uris={"number": child},
            name="output",
            **where,
        )
        between_directories, resume, reader_waiting = Event(), Event(), Event()
        rename, acquire = Path.rename, FileLock.acquire

        def delayed_rename(path, destination):
            if path.name == "bundle" and Path(destination).resolve() == Path(child):
                between_directories.set()
                assert resume.wait(5)
            return rename(path, destination)

        def observed_acquire(lock, *args, **kwargs):
            if between_directories.is_set() and Path(lock.lock_file).name == ".number.lock":
                reader_waiting.set()
            return acquire(lock, *args, **kwargs)

        with patch.object(Path, "rename", delayed_rename), patch.object(
            FileLock,
            "acquire",
            observed_acquire,
        ), ThreadPoolExecutor(2) as pool:
            writer = pool.submit(store.materialize, 2, "number", **where)
            try:
                self.assertTrue(between_directories.wait(5))
                reader = pool.submit(store.load, group)
                self.assertTrue(reader_waiting.wait(5))
            finally:
                resume.set()
            writer.result(5)
            self.assertEqual(reader.result(5), {"number": 2})


class TestPipelineMaterialization(BaseTestCase):
    """Test suite for pipeline-level materialization."""

    def setUp(self):
        """Set up test fixtures."""
        super().setUp()
        self.stack = LocalStack(
            artifact_path=str(self.test_path / "artifacts"),
            metadata_path=str(self.test_path / "metadata.db"),
        )

    def test_pipeline_materializes_outputs(self):
        """A pipeline, the SQL asset index and a fresh reader identify the same values."""

        @step(outputs=["data"])
        def generate_data():
            return pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]})

        @step(inputs=["data"], outputs=["result"])
        def process_data(data):
            return data.sum()

        ctx = context()
        pipeline = Pipeline("test_pipeline", context=ctx, stack=self.stack)
        pipeline.add_step(generate_data)
        pipeline.add_step(process_data)

        result = pipeline.run()

        self.assertTrue(result.success)
        store = LocalArtifactStore(self.stack.artifact_store.base_path)
        indexed = {a["name"]: a for a in self.stack.metadata_store.list_assets(run_id=result.run_id)}
        self.assertEqual(set(indexed), {"data", "result"})
        for name, owner in (("data", "generate_data"), ("result", "process_data")):
            uri = result.step_results[owner].artifact_uri
            self.assertEqual(uri, result.step_results[owner].artifact_uris[name])
            self.assertEqual(uri, indexed[name]["path"])
            self.assertTrue(store.exists(uri))
            self.assertEqual(indexed[name]["storage"], "local")
            self.assertGreater(indexed[name]["size_bytes"], 0)
            self.assertTrue(indexed[name]["materializer"].endswith("PandasMaterializer"))
        frame = pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]})
        pd.testing.assert_frame_equal(store.load(indexed["data"]["path"]), frame)
        pd.testing.assert_series_equal(store.load(indexed["result"]["path"]), frame.sum())

    def test_materialization_includes_run_id(self):
        """Test that materialized artifacts include run ID in path."""

        @step(outputs=["output"])
        def create_output():
            return np.array([1, 2, 3])

        ctx = context()
        pipeline = Pipeline("test_pipeline", context=ctx, stack=self.stack)
        pipeline.add_step(create_output)

        result = pipeline.run()

        # Get run ID
        run_id = result.run_id

        # Check that run_id appears in artifact paths
        for step_name, step_result in result.step_results.items():
            self.assertIn(run_id, step_result.artifact_uri)
            np.testing.assert_array_equal(self.stack.artifact_store.load(step_result.artifact_uri), [1, 2, 3])

    def test_multiple_runs_separate_artifacts(self):
        """Test that multiple pipeline runs create separate artifact directories."""

        @step(outputs=["data"])
        def generate_data():
            return pd.DataFrame({"x": [1, 2, 3]})

        ctx = context()
        pipeline = Pipeline("test_pipeline", context=ctx, stack=self.stack)
        pipeline.add_step(generate_data)

        # Run pipeline twice
        result1 = pipeline.run()
        result2 = pipeline.run()

        # Verify different run IDs
        self.assertNotEqual(result1.run_id, result2.run_id)

        # Verify both runs have artifacts
        for result in [result1, result2]:
            for step_name, step_result in result.step_results.items():
                self.assertTrue(Path(step_result.artifact_uri).exists())
                self.assertIn(result.run_id, Path(step_result.artifact_uri).parts)
                pd.testing.assert_frame_equal(
                    self.stack.artifact_store.load(step_result.artifact_uri),
                    result.outputs["data"],
                )
        self.assertTrue(result2.step_results["generate_data"].cached)

    def test_named_dictionary_outputs_reload_and_download_on_a_cache_hit(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from flowyml.ui.backend.routers import assets

        calls = []

        @step(outputs=["data/raw.v1", "data"])
        def produce():
            calls.append(1)
            return {"data/raw.v1": np.array([4, 7]), "data": {"shape": (2,)}}

        pipeline = Pipeline.from_steps(produce, name="nested", stack=self.stack, enable_experiment_tracking=False)
        first = pipeline.run()
        second = pipeline.run()
        self.assertTrue(first.success and second.success)
        self.assertEqual(calls, [1])
        self.assertTrue(second.step_results["produce"].cached)
        store = self.stack.artifact_store
        indexed = {a["name"]: a for a in self.stack.metadata_store.list_assets(run_id=second.run_id)}
        self.assertEqual(set(indexed), {"data/raw.v1", "data"})
        np.testing.assert_array_equal(store.load(indexed["data/raw.v1"]["path"]), [4, 7])
        self.assertEqual(store.load(indexed["data"]["path"]), {"shape": (2,)})
        group = store.load(second.step_results["produce"].artifact_uri)
        self.assertEqual(store.get_metadata(second.step_results["produce"].artifact_uri)["format"], "flowyml_outputs")
        np.testing.assert_array_equal(group["data/raw.v1"], [4, 7])
        self.assertEqual(group["data"], {"shape": (2,)})
        snapshot = json.loads((pipeline.runs_dir / f"{second.run_id}.json").read_text())
        self.assertEqual(snapshot["steps"]["produce"]["artifact_uris"], second.step_results["produce"].artifact_uris)
        app = FastAPI()
        app.include_router(assets.router, prefix="/assets")
        record = indexed["data/raw.v1"]
        with (
            patch.object(assets, "_find_asset_with_store", return_value=(record, self.stack.metadata_store)),
            patch.object(assets, "_artifact_root", return_value=Path(store.base_path)),
            TestClient(app) as client,
        ):
            self.assertNotIn("/", record["artifact_id"])
            response = client.get(f"/assets/{record['artifact_id']}/download")
            self.assertEqual(client.get(f"/assets/{record['artifact_id']}/content").json()["shape"], [2])
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(response.content)) as bundle:
            np.testing.assert_array_equal(np.load(BytesIO(bundle.read("array.npy"))), [4, 7])
            self.assertEqual(json.loads(bundle.read("metadata.json"))["type"], "numpy_array")

    def test_http_materialization_round_trips_nested_and_dotted_outputs(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from flowyml.storage.remote import RemoteArtifactStore
        from flowyml.ui.backend.routers import assets

        app = FastAPI()
        app.include_router(assets.router, prefix="/assets")
        backend = self.stack.metadata_store
        frame = pd.DataFrame({"x": [1, 2]})
        with patch.object(assets.dependencies, "get_store", return_value=backend), patch.object(
            assets,
            "_iter_metadata_stores",
            return_value=[(None, backend)],
        ), TestClient(app) as client:
            remote = RemoteArtifactStore("http://testserver", local_cache_dir=str(self.test_path / "downloads"))

            class Transport:
                post = client.post

                @staticmethod
                def get(url, stream=False):
                    response = client.get(url)
                    response.iter_content = response.iter_bytes
                    return response

            remote._session = Transport()
            cached = remote.materialize(frame, "data/raw.v1", "roundtrip", "produce")
            pd.testing.assert_frame_equal(remote.load(cached), frame)
            pd.testing.assert_frame_equal(remote.load(cached), frame)
            self.assertEqual(len(list(remote.local_cache.rglob("metadata.json"))), 1)
            nested = remote.materialize({"value": 2}, "data/summary.v2", "roundtrip", "produce")
            self.assertEqual(remote.load(nested), {"value": 2})

    def test_reusing_a_run_id_preserves_prior_artifact_uris(self):
        calls = []

        @step(cache=False, outputs=["value"])
        def produce():
            calls.append(1)
            return len(calls)

        pipeline = Pipeline.from_steps(
            produce,
            name="recurring",
            stack=self.stack,
            enable_checkpointing=False,
            enable_experiment_tracking=False,
        )
        first = pipeline.run(run_id="same").step_results["produce"].artifact_uri
        second = pipeline.run(run_id="same").step_results["produce"].artifact_uri
        self.assertNotEqual(first, second)
        self.assertEqual(self.stack.artifact_store.load(first), 1)
        self.assertEqual(self.stack.artifact_store.load(second), 2)


class TestMaterializerRegistry(BaseTestCase):
    """Test suite for materializer registry and selection."""

    def setUp(self):
        """Set up test fixtures."""
        super().setUp()
        self.artifact_store = LocalArtifactStore(base_path=str(self.test_path / "artifacts"))

    def test_pandas_materializer_selected(self):
        """Test that PandasMaterializer is selected for DataFrames."""
        from flowyml.storage.materializers.base import get_materializer

        df = pd.DataFrame({"a": [1, 2, 3]})
        materializer = get_materializer(df)

        self.assertIsNotNone(materializer)
        self.assertEqual(materializer.__class__.__name__, "PandasMaterializer")

    def test_numpy_materializer_selected(self):
        """Test that NumPyMaterializer is selected for numpy arrays."""
        from flowyml.storage.materializers.base import get_materializer

        arr = np.array([1, 2, 3])
        materializer = get_materializer(arr)

        self.assertIsNotNone(materializer)
        self.assertEqual(materializer.__class__.__name__, "NumPyMaterializer")

    def test_no_materializer_for_unknown_type(self):
        """Test that get_materializer returns None for unknown types."""
        from flowyml.storage.materializers.base import get_materializer

        custom_obj = type("CustomClass", (), {})()
        materializer = get_materializer(custom_obj)

        # Should return None for unknown types
        self.assertIsNone(materializer)


if __name__ == "__main__":
    unittest.main()
