"""Integration regressions for durable local checkpoint recovery."""

import json
import pickle
from concurrent.futures import ThreadPoolExecutor

import pytest

from flowyml import Pipeline, step
from flowyml.core.checkpoint import PipelineCheckpoint, checkpoint_enabled_pipeline
from flowyml.utils.config import get_config


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from flowyml.utils.config import reset_config

    monkeypatch.chdir(tmp_path)
    reset_config()
    yield
    reset_config()


def checkpoint(run_id):
    return PipelineCheckpoint(run_id, get_config().checkpoint_dir)


@pytest.mark.parametrize("group", [None, "training"])
def test_subset_rerun_restores_original_outputs_and_skips_none_steps(group):
    calls = []

    @step(outputs=["data"], execution_group=group)
    def load():
        calls.append("load")
        return {"n": 2}

    @step(inputs=["data"], outputs=["ready"], execution_group=group)
    def send(data):
        calls.append("send")
        assert data == {"n": 2}
        return None

    @step(inputs=["ready"], outputs=["x", "y"], execution_group=group)
    def train(ready):
        calls.append("train")
        assert ready is None
        return (3, 5)

    @step(inputs=["x", "y"], execution_group=group)
    def combine(x, y):
        calls.append("combine")
        return x + y

    pipeline = Pipeline.from_steps(combine, train, send, load, name="grouped", enable_experiment_tracking=False)
    first = pipeline.run(run_id="r", auto_start_ui=False)
    assert first.success and calls == ["load", "send", "train", "combine"]
    assert checkpoint("r").load_step_state("send") is None
    calls.clear()
    result = pipeline.rerun("r", from_step="train", auto_start_ui=False)
    assert result.success and calls == ["train", "combine"]
    assert result.step_results["load"].output == {"n": 2}
    assert result.step_results["send"].output is None and result.step_results["send"].cached
    assert result.outputs == first.outputs
    calls.clear()
    resumed = pipeline.rerun("r", auto_start_ui=False)
    assert resumed.success and calls == []
    assert resumed.step_results["train"].output == (3, 5)
    assert resumed.outputs == first.outputs


def test_failed_rerun_cannot_restore_previous_results_after_restart():
    calls = []
    attempt = {"fail": False, "generation": 1}

    @step(outputs=["input"])
    def source():
        calls.append("source")
        return 2

    @step(inputs=["input"], outputs=["intermediate"])
    def work(value):
        calls.append("work")
        if attempt["fail"]:
            raise ValueError("unavailable")
        return value * attempt["generation"]

    @step(inputs=["intermediate"], outputs=["result"])
    def publish(value):
        calls.append("publish")
        return value

    def definition():
        return Pipeline.from_steps(source, work, publish, name="restart", enable_experiment_tracking=False)

    assert definition().run(run_id="r", auto_start_ui=False).outputs["result"] == 2
    calls.clear()
    attempt.update(fail=True, generation=3)
    failed = definition().rerun("r", from_step="work", auto_start_ui=False)
    assert not failed.success and calls == ["work"]
    assert checkpoint("r").get_completed_steps() == ["source"]
    assert set(checkpoint("r").load()["rerun_steps"]) == {"work", "publish"}
    calls.clear()
    attempt["fail"] = False
    result = definition().run(run_id="r", auto_start_ui=False)
    assert result.success and result.outputs["result"] == 6 and calls == ["work", "publish"]
    assert checkpoint("r").load()["rerun_steps"] == []


def test_missing_checkpoint_write_recomputes_downstream_results(monkeypatch):
    calls = []

    @step(outputs=["value"])
    def measure():
        calls.append("measure")
        return len(calls)

    @step(inputs=["value"], outputs=["observed"])
    def report(value):
        calls.append("report")
        return value

    pipeline = Pipeline.from_steps(measure, report, name="missing-state", enable_experiment_tracking=False)
    original = PipelineCheckpoint.save_step_state

    def save(cp, step_name, outputs, metadata=None):
        if step_name == "measure":
            raise OSError("disk full")
        return original(cp, step_name, outputs, metadata)

    with monkeypatch.context() as patch:
        patch.setattr(PipelineCheckpoint, "save_step_state", save)
        with pytest.warns(UserWarning, match="Failed to save checkpoint for step measure"):
            assert pipeline.run(run_id="r", auto_start_ui=False).outputs["observed"] == 1
    result = pipeline.rerun("r", auto_start_ui=False)
    assert result.success and result.outputs["observed"] == 3
    assert calls == ["measure", "report"] * 2


def test_partially_failed_group_resumes_through_the_group_executor(monkeypatch):
    from flowyml.core.executor import LocalExecutor

    calls = []
    batches = []
    up = {"ready": False}

    @step(outputs=["x"], execution_group="batch", cache=False)
    def stage():
        calls.append("stage")
        return 2

    @step(inputs=["x"], outputs=["y"], execution_group="batch", cache=False)
    def upload(x):
        calls.append("upload")
        if not up["ready"]:
            raise RuntimeError("try later")
        return x

    @step(inputs=["y"], execution_group="batch", cache=False)
    def ack(y):
        calls.append("ack")
        return y

    original = LocalExecutor.execute_step_group

    def observe(executor, step_group, **kwargs):
        batches.append(step_group.execution_order)
        return original(executor, step_group, **kwargs)

    monkeypatch.setattr(LocalExecutor, "execute_step_group", observe)
    pipeline = Pipeline.from_steps(stage, upload, ack, name="batch", enable_experiment_tracking=False)
    assert not pipeline.run(run_id="r", auto_start_ui=False).success
    assert checkpoint("r").get_completed_steps() == ["stage"]
    up["ready"] = True
    result = pipeline.rerun("r", auto_start_ui=False)
    assert result.success and calls == ["stage", "upload", "upload", "ack"]
    assert batches == [["stage", "upload", "ack"], ["upload", "ack"]]


def test_independent_branches_follow_the_original_execution_order(monkeypatch):
    calls = []

    @step(cache=False)
    def first():
        calls.append("first")

    @step(cache=False)
    def second():
        calls.append("second")

    pipeline = Pipeline.from_steps(first, second, name="branches", enable_experiment_tracking=False)
    assert pipeline.run(run_id="r", auto_start_ui=False).success
    before = list(calls)
    calls.clear()
    monkeypatch.setattr(pipeline, "_checkpoint_order", lambda history=(): list(reversed(before)))
    assert pipeline.rerun("r", from_step=before[1], auto_start_ui=False).success
    assert calls == [before[1]]


def test_conditional_branch_can_be_restored_or_selected_as_the_rerun_boundary():
    from flowyml import If

    calls = []

    @step(outputs=["quality"])
    def score():
        calls.append("score")
        return 4

    @step(outputs=["message"])
    def notify():
        calls.append("notify")
        return "approved"

    @step(inputs=["quality"])
    def finish(quality):
        calls.append("finish")
        return quality

    pipeline = Pipeline.from_steps(score, finish, name="publish", enable_experiment_tracking=False)
    pipeline.add_control_flow(If(lambda ctx: ctx.steps["score"].outputs["quality"] > 2, then_step=notify))
    assert pipeline.run(run_id="r", auto_start_ui=False).success
    calls.clear()
    before = checkpoint("r").checkpoint_file.read_bytes()
    assert pipeline.rerun("r", from_step="notify", dry_run=True).state == "dry_run"
    assert before == checkpoint("r").checkpoint_file.read_bytes()
    restored = pipeline.rerun("r", from_step="finish", auto_start_ui=False)
    assert restored.success and calls == ["finish"]
    assert restored.step_results["notify"].cached and restored.outputs["message"] == "approved"
    calls.clear()
    again = pipeline.rerun("r", from_step="notify", auto_start_ui=False)
    assert again.success and calls == ["notify", "finish"]


def test_legacy_cumulative_files_and_inline_outputs_are_restored_without_leaking_prior_inputs():
    calls = []

    @step(outputs=["payload"])
    def one():
        calls.append("one")
        return "unexpected"

    @step(inputs=["payload"], outputs=["a", "b"])
    def split(payload):
        calls.append("split")
        return (0, 0)

    @step(inputs=["a", "b"])
    def total(a, b):
        calls.append("total")
        return a + b

    cp = checkpoint("legacy")
    cp.save({"completed_steps": ["one", "split"], "step_outputs": {"one": {"payload": {"v": 4}, "private": 8}}})
    (cp.state_dir / "split.pkl").write_bytes(pickle.dumps({"private": 8, "payload": {"v": 4}, "a": 4, "b": 7}))
    pipeline = Pipeline.from_steps(one, split, total, name="old", enable_experiment_tracking=False)
    result = pipeline.rerun("legacy", auto_start_ui=False)
    assert result.success and calls == ["total"]
    assert result.step_results["one"].output == {"v": 4} and result.step_results["split"].output == (4, 7)
    assert result.outputs["total"] == 11 and "private" not in result.outputs


def test_checkpoint_writes_are_atomic_and_safe_across_writers(tmp_path, monkeypatch):
    cp = PipelineCheckpoint("w", tmp_path)
    cp.save_step_state("original", 1)
    original = cp.checkpoint_file.read_bytes()
    first_files = set(cp.state_dir.glob("*.pkl"))

    def fail(*args, **kwargs):
        raise OSError("no space")

    for module in (json, pickle):
        with monkeypatch.context() as patch:
            patch.setattr(module, "dump", fail)
            with pytest.raises(OSError, match="no space"):
                cp.save_step_state("original", 2)
        assert cp.checkpoint_file.read_bytes() == original and cp.load_step_state("original") == 1
        assert set(cp.state_dir.glob("*.pkl")) == first_files

    def save(index):
        PipelineCheckpoint("w", tmp_path).save_step_state(f"step-{index}", index)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(save, range(16)))
    assert len(cp.get_completed_steps()) == 17 and all(cp.load_step_state(f"step-{i}") == i for i in range(16))
    cp.save_step_state("original", 9)
    assert cp.load_step_state("original") == 9
    assert not first_files.intersection(cp.state_dir.glob("*.pkl"))


def test_corrupt_state_recomputes_its_suffix_and_preserves_a_skipped_step():
    calls = []

    @step(outputs=["start"], condition=lambda: False)
    def skipped():
        raise AssertionError("conditional step was skipped")

    @step(outputs=["value"])
    def probe():
        calls.append("probe")
        return len(calls)

    @step(inputs=["value"], outputs=["actual"])
    def consume(value):
        calls.append("consume")
        return value

    pipeline = Pipeline.from_steps(skipped, probe, consume, name="broken", enable_experiment_tracking=False)
    first = pipeline.run(run_id="r", auto_start_ui=False)
    assert first.success and first.step_results["skipped"].skipped
    cp = checkpoint("r")
    (cp.state_dir / cp.load()["state_files"]["probe"]).write_bytes(b"partial")
    with pytest.warns(UserWarning, match="Could not restore checkpoint"):
        result = pipeline.rerun("r", auto_start_ui=False)
    assert result.success and result.step_results["skipped"].skipped
    assert calls == ["probe", "consume"] * 2 and result.outputs["actual"] == 3


def test_invalid_boundary_and_wrapper_use_the_requested_run_id():
    calls = []

    @step(cache=False)
    def once():
        calls.append("once")

    pipeline = Pipeline.from_steps(once, name="wrap", enable_checkpointing=False, enable_experiment_tracking=False)
    checkpoint_enabled_pipeline(pipeline, "wrapped")
    original = pipeline.run(auto_start_ui=False)
    assert original.run_id == "wrapped" and checkpoint("wrapped").get_completed_steps() == ["once", "pipeline_complete"]
    with pytest.raises(ValueError, match="Unknown starting step"):
        pipeline.rerun("wrapped", from_step="wrong", auto_start_ui=False)
    assert checkpoint("wrapped").get_completed_steps() == ["once", "pipeline_complete"]
    assert pipeline.rerun("wrapped", auto_start_ui=False).success and calls == ["once"]
