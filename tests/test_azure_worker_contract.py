"""Azure jobs preserve the FlowyML worker execution and output contract."""

import json
from unittest.mock import Mock

import pytest

from flowyml import If, Pipeline, step
from flowyml.core.artifact_store import LocalArtifactStore
from flowyml.core.dynamic import dynamic
from flowyml.core.step_runner import StepRunner
from flowyml.stacks.azure import AzureMLOrchestrator


def test_runtime_graph_executes_chosen_branches_and_expansion_once(tmp_path, monkeypatch):
    pytest.importorskip("azure.ai.ml")
    monkeypatch.chdir(tmp_path)
    calls = []

    @step(outputs=["quality"], register=False)
    def evaluate(seed, dataset):
        assert isinstance(dataset, tuple) and len(dataset) == 2
        return seed * dataset[0]

    @step(inputs=["quality"], outputs=["decision"], register=False)
    def approve(score):
        calls.append("approve")
        return score + 1

    @step(register=False)
    def reject():
        pytest.fail("unselected branch ran")

    @dynamic(inputs=["quality"], outputs=["expanded"])
    def expand(score):
        @step(outputs=["runtime_artifact"], register=False)
        def generated_step():
            calls.append("expand")
            return score

        return Pipeline.from_steps(generated_step, name="child", enable_cache=False, enable_experiment_tracking=False)

    @step(outputs=["unneeded"], condition=lambda enabled: enabled, register=False)
    def disabled():
        pytest.fail("disabled step ran")

    def build():
        pipe = Pipeline.from_steps(
            evaluate,
            expand,
            disabled,
            name="branching",
            enable_cache=False,
            enable_experiment_tracking=False,
        )
        pipe.context.update({"dataset": (4, 5), "enabled": False})
        pipe.add_control_flow(
            If(condition=lambda ctx: ctx.steps["evaluate"].outputs["quality"] > 5, then_step=approve, else_step=reject),
        )
        return pipe

    orchestrator = AzureMLOrchestrator(
        subscription_id="s",
        resource_group="rg",
        workspace_name="w",
        compute="cpu",
        environment="azureml:worker:1",
        pipeline_module="demo:build",
    )
    jobs = Mock()
    monkeypatch.setattr(orchestrator, "_client", lambda: Mock(jobs=jobs))
    observed = {}

    def submit(job):
        assert len(job.jobs) == 1
        node = job.jobs["unit_0"]
        env = node.environment_variables
        assert env["FLOWYML_STACK"] == "local" and env["FLOWYML_WORKER_MODE"] == "pipeline"
        assert "dataset" not in str(env)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        runner = StepRunner(
            "demo:build",
            env["FLOWYML_STEP_NAMES"].split(","),
            env["FLOWYML_RUN_ID"],
            artifact_dir=str(tmp_path / "output"),
            input_dirs=(job.inputs["initial"].path,),
        )
        monkeypatch.setattr(runner, "discover_pipeline", build)
        observed.update(runner.run())
        return Mock(name="job", studio_url="https://example.invalid/job")

    jobs.create_or_update.side_effect = submit
    result = orchestrator.run_pipeline(build(), "one", inputs={"seed": 2})
    jobs.get.return_value.status = "Canceled"
    with pytest.raises(RuntimeError, match="Canceled"):
        result.wait()
    with pytest.raises(RuntimeError, match="Canceled"):
        result.wait(timeout=1)
    jobs.stream.assert_called_once()
    assert result.metadata["azureml_worker_manifest"] == 1
    assert sorted(calls) == ["approve", "expand"]
    assert observed["evaluate"] == 8
    manifest = json.loads((tmp_path / "output/one/step-results.json").read_text())
    assert manifest["final"]
    records = manifest["steps"]
    assert records["disabled"]["status"] == records["reject"]["status"] == "skipped"
    assert records["expand"]["status"] == records["approve"]["status"] == "completed"
    assert records["approve"]["outputs"] == ["decision"]
    assets = LocalArtifactStore(tmp_path / "output", "one", read_only=True)
    assert assets.load("decision") == 9
    assert assets.load("runtime_artifact") == 8
    assert not assets.exists("unneeded")


def test_failed_group_records_finished_steps_and_only_produced_outputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_PLATFORM", "azure_ml")

    @step(outputs=["first", "second"], register=False)
    def produce():
        return {"first": 1, "second": 2}

    @step(inputs=["first"], outputs=["third", "fourth"], register=False)
    def incomplete(number):
        return {"third": number}

    @step(inputs=["third"], register=False)
    def downstream(number):
        pytest.fail("downstream step ran")

    pipeline = Pipeline.from_steps(produce, incomplete, downstream, name="grouped", enable_cache=False)
    pipeline.build()
    runner = StepRunner("unused", ["produce", "incomplete", "downstream"], "group", artifact_dir=str(tmp_path))
    monkeypatch.setattr(runner, "discover_pipeline", lambda: pipeline)
    with pytest.raises(ValueError, match="declared outputs"):
        runner.run()
    manifest = json.loads((tmp_path / "group/step-results.json").read_text())
    assert manifest["final"]
    records = manifest["steps"]
    assert records["produce"]["status"] == "completed" and records["produce"]["outputs"] == ["first", "second"]
    assert records["incomplete"]["status"] == "failed" and records["incomplete"]["outputs"] == []
    assert records["downstream"]["status"] == "skipped"
    assert LocalArtifactStore(tmp_path, "group", read_only=True).load("second") == 2


def test_implicit_worker_output_and_read_only_inputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_PLATFORM", "azure_ml")
    inputs = LocalArtifactStore(tmp_path / "input", "run")
    inputs.save("value", {("non-metric",): 7, "nan": float("nan")})

    @step(register=False)
    def train(value):
        return {"score": value[("non-metric",)]}

    pipeline = Pipeline.from_steps(train, name="implicit", enable_cache=False)
    pipeline.build()
    runner = StepRunner(
        "unused",
        ["train"],
        "run",
        artifact_dir=str(tmp_path / "output"),
        input_dirs=(str(inputs.base_dir),),
    )
    monkeypatch.setattr(runner, "discover_pipeline", lambda: pipeline)
    runner.run()
    manifest = json.loads((tmp_path / "output/run/step-results.json").read_text())
    assert manifest["steps"]["train"]["outputs"] == ["train_output"]
    store = LocalArtifactStore(tmp_path / "output", "run", read_only=True)
    assert store.load("train_output") == {"score": 7}
    with pytest.raises(OSError, match="mounted input"):
        store.save("immutable", 0)
    with pytest.raises(FileNotFoundError):
        LocalArtifactStore(tmp_path / "missing", "run", read_only=True)
    assert not (tmp_path / "missing").exists()


def test_registered_base_materializer_round_trips_subclasses(tmp_path, monkeypatch):
    from flowyml.core import materializers

    class Tokens(list):
        pass

    class SpecializedTokens(Tokens):
        pass

    class TokenMaterializer(materializers.Materializer):
        ASSOCIATED_TYPES = (Tokens,)

        def get_extension(self):
            return ".tokens"

        def save(self, data, path):
            path.with_suffix(".tokens").write_text(json.dumps(data))

        def load(self, path):
            return Tokens(json.loads(path.with_suffix(".tokens").read_text()))

    registry = materializers.MaterializerRegistry()
    registry.register(TokenMaterializer)
    monkeypatch.setattr(materializers, "materializer_registry", registry)
    store = LocalArtifactStore(tmp_path, "special")
    store.save("training/data.v2", SpecializedTokens(["alpha", "beta"]))
    restored = store.load("training/data.v2")
    assert type(restored) is Tokens and restored == ["alpha", "beta"]


def test_vertex_worker_artifact_round_trip_and_legacy_sidecars(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    import cloudpickle

    from flowyml.core.artifact_store import GCSArtifactStore
    from flowyml.core.types import Model

    objects = {}

    class Blob:
        def __init__(self, name):
            self.name = name

        def exists(self):
            return self.name in objects

        def upload_from_filename(self, filename):
            objects[self.name] = Path(filename).read_bytes()

        def upload_from_string(self, contents, *, content_type):
            assert content_type == "application/json"
            objects[self.name] = contents.encode()

        def download_to_filename(self, filename):
            Path(filename).write_bytes(objects[self.name])

        def download_as_string(self):
            return objects[self.name]

    bucket = SimpleNamespace(
        blob=Blob,
        list_blobs=lambda *, prefix: [Blob(key) for key in objects if key.startswith(prefix)],
    )
    monkeypatch.setattr(GCSArtifactStore, "_bucket", lambda self: bucket)
    prefix = "staging/runs/r/artifacts/"
    writer, reader = (GCSArtifactStore("gs://bucket/staging", "r") for _ in range(2))
    writer.save("data/raw", [0])
    path = writer.save("data/raw.v1", {"batches": [1, 2]})
    assert path == "gs://bucket/staging/" + "runs/r/artifacts/data/raw.v1.pkl"
    writer.save("models/train.v1", Model(data={"weight": 4}, name="training", framework="sklearn"))
    model_files = json.loads(objects[prefix + "models/train.v1.meta.json"])["files"]
    assert sorted(model_files) == ["models/train.v1.artifact.json", "models/train.v1.data.pkl"]
    restored = reader.load("models/train.v1")
    assert type(restored) is Model
    assert restored.data == {"weight": 4} and restored.name == "training"
    assert reader.load("data/raw") == [0] and reader.load("data/raw.v1") == {"batches": [1, 2]}

    objects[prefix + "older.pkl"] = cloudpickle.dumps("old")
    objects[prefix + "old/nested.v1.meta.json"] = json.dumps(
        {
            "name": "old/nested.v1",
            "materializer": "CloudPickleMaterializer",
            "artifact_type": "str",
            "extension": ".pkl",
            "files": ["nested.pkl"],
        },
    ).encode()
    objects[prefix + "nested.pkl"] = cloudpickle.dumps("original")
    objects[prefix + "old/version.2.pkl"] = cloudpickle.dumps("no sidecar")
    assert reader.exists("older") and reader.load("older") == "old"
    assert reader.load("old/nested.v1") == "original"
    assert reader.exists("old/version.2") and reader.load("old/version.2") == "no sidecar"
    assert "models/train.v1.data" not in reader.list_artifacts()
    assert {"data/raw", "data/raw.v1", "old/version.2", "old/nested.v1", "models/train.v1"} <= set(
        reader.list_artifacts(),
    )
    with pytest.raises(ValueError, match="Invalid artifact name"):
        reader.load("../other")
