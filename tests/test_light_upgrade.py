import flowyml_light as light
import pytest

import flowyml.light as bundled
from flowyml import Pipeline


def test_full_sdk_runs_the_same_light_graph_and_preserves_contracts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_SERVER_URL", "http://127.0.0.1:1")
    assert bundled.Pipeline is light.Pipeline
    amounts = light.Artifact("orders/raw", list)
    total = light.Artifact("orders/total", int)

    @light.step(inputs={"values": amounts}, outputs=[total, "count"], cache=True, retry=1)
    def summarize(values, /):
        return sum(values), len(values)

    @light.step(inputs={"n": "count", "amount": total})
    def report(*, amount, n):
        return {"sum": amount, "count": n}

    local = light.Pipeline.from_steps(report, summarize, name="orders", inputs=amounts)
    sdk = Pipeline.from_light(local, enable_experiment_tracking=False, enable_checkpointing=False)
    assert sdk.run(dry_run=True, auto_start_ui=False).plan["steps"] == ["summarize", "report"]
    for values, expected_cache in [([2, 3], False), ([2, 3], True), ([3, 4], False)]:
        inputs = {amounts: values}
        expected = local.run(inputs, cache_dir=None)
        result = sdk.run(inputs=inputs, auto_start_ui=False)
        assert result.success, result.summary()
        assert result.outputs["report"] == expected["report"]
        assert result.step_results["summarize"].cached == expected_cache
    assert next(item for item in sdk.steps if item.name == "summarize").retry == 1
    with pytest.raises(TypeError, match="orders/raw"):
        sdk.run(inputs={amounts: "wrong"}, auto_start_ui=False)


def test_promoted_conditions_skip_dependents_and_keep_independent_work(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_SERVER_URL", "http://127.0.0.1:1")

    @light.step(condition=lambda size: size > 1, tags={"team": "training"})
    def select(size):
        return size

    @light.step
    def train(select):
        raise AssertionError("Skipped input reached the model")

    @light.step
    def independent():
        return 2

    job = light.Pipeline.from_steps(train, independent, select, name="branches", inputs="size")
    sdk = Pipeline.from_light(job, enable_checkpointing=False, enable_experiment_tracking=False)
    result = sdk.run(inputs={"size": 0}, auto_start_ui=False)
    assert result.success, result.summary()
    assert result.step_results["select"].skipped and result.step_results["train"].skipped
    assert result.outputs["independent"] == 2


def test_shared_console_preserves_sdk_follow_and_resolves_factory_once(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from flowyml_light.cli import main

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "remote_training.py"
    source.write_text(
        "from pathlib import Path\nfrom flowyml import Pipeline, step\n"
        "def make():\n"
        "    with Path('factories').open('a') as f: f.write('x')\n"
        "    @step(cache=False)\n"
        "    def remote_train(): return 42\n"
        "    return Pipeline.from_steps(remote_train, name='remote')\n",
    )
    submit = Mock(return_value={"run_id": "local", "remote_job_id": "remote", "status": "submitted"})
    follow = Mock()
    monkeypatch.setattr("flowyml.cli.run.run_pipeline", submit)
    monkeypatch.setattr("flowyml.cli.monitoring.follow_submission", follow)
    assert (
        main(
            [
                "run",
                "remote_training.py:make",
                "--stack",
                "azure-training",
                "-f",
                "--timeout",
                "8",
                "-c",
                "team=ml",
                "--inputs",
                '{"count": 3}',
            ],
        )
        == 0
    )
    assert (tmp_path / "factories").read_text() == "x"
    options = submit.call_args.kwargs
    assert options["entrypoint"][0] == "remote_training:make"
    assert isinstance(options["entrypoint"][1], Pipeline)
    assert options["stack"] == "azure-training" and options["context_params"] == {"team": "ml"}
    assert options["inputs"] == {"count": 3}
    monitor = follow.call_args.args[0]
    assert (monitor.run_id, monitor.remote_job_id) == ("local", "remote")
    assert monitor.deadline is not None


def test_every_sdk_command_is_recognized_by_the_light_launcher():
    from flowyml.cli.main import cli
    from flowyml_light._commands import SDK_COMMANDS

    assert set(cli.commands) == SDK_COMMANDS | {"run", "inspect"}


def test_promoted_autodiscovery_uses_the_same_context_and_cache(tmp_path, monkeypatch):
    from flowyml import Context

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOWYML_SERVER_URL", "http://127.0.0.1:1")
    assert Context is light.Context

    @light.step(cache=True, condition=lambda enabled: enabled and light.current_context().allowed)
    def score(samples, gain, /):
        return sum(samples) * gain + light.current_context().bias

    @light.step
    def samples():
        return [1, 2]

    job = light.Pipeline.discover("promoted", context=Context(gain=2, bias=1, enabled=True, allowed=True))
    sdk = Pipeline.from_light(
        job,
        context={"samples": "shadow"},
        enable_checkpointing=False,
        enable_experiment_tracking=False,
    )
    for overrides, hit in [({}, False), ({"gain": 4}, False), ({"gain": 4}, True), ({}, True)]:
        result = sdk.run(context=overrides, auto_start_ui=False)
        assert result.success, result.summary()
        assert result.outputs["score"] == job.run(context=overrides, cache_dir=None)["score"]
        assert result.step_results["score"].cached == hit
    assert sdk.run(context={"enabled": False}, auto_start_ui=False).step_results["score"].skipped
    with pytest.raises(RuntimeError):
        light.current_context()
