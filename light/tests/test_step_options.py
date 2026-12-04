import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from flowyml.light import Dataset, Metrics, Model, Pipeline, step
from flowyml_light.cli import main


@dataclass
class Weights:
    value: int


def encode_weights(model):
    return model.value


def decode_weights(value):
    return Weights(value)


class StepOptions(unittest.TestCase):
    def test_artifact_kinds_and_model_cache_round_trip(self):
        samples = Dataset("features", list)
        fitted = Model(
            "fitted",
            Weights,
            "Learned weights",
            encode=encode_weights,
            decode=decode_weights,
        )
        metrics = Metrics("training", dict)

        @step(inputs=samples, outputs=[fitted, metrics], cache=True)
        def train(rows):
            return Weights(sum(rows)), {"loss": 0.25}

        @step(inputs=fitted, cache="input_hash")
        def score(model):
            return model.value

        job = Pipeline.from_steps(train, score, name="fit", inputs=samples)
        self.assertIn("fitted · model (Weights)", job.describe())
        with tempfile.TemporaryDirectory() as path:
            for hit in [False, True]:
                result = job.run({samples: [3]}, cache_dir=path)
                self.assertEqual(result[fitted], Weights(3))
                self.assertEqual(result[metrics]["loss"], 0.25)
                self.assertEqual(result.step_results["train"].cached, hit)
                self.assertEqual(result.step_results["score"].cached, hit)

    def test_conditions_propagate_skips_and_independent_steps_run(self):
        @step(condition=lambda value: value > 0)
        def selected(value):
            return value

        @step
        def downstream(selected):
            return selected

        @step
        def independent():
            return 5

        job = Pipeline.from_steps(
            selected,
            downstream,
            independent,
            name="condition",
            inputs="value",
        )
        events = []
        result = job.run({"value": 0}, on_event=events.append)
        self.assertEqual(result.outputs, {"independent": 5})
        self.assertEqual(result.step_results["downstream"].status, "skipped")
        self.assertEqual(sum(event.status == "skipped" for event in events), 2)
        self.assertEqual(job.run({"value": 1})["downstream"], 1)

    def test_discovery_timeout_and_custom_cache_key(self):
        @step(
            pipeline="limits",
            tags={"owner": "ml"},
            resources={"cpu": 1},
            execution_group="cpu",
            timeout=0.01,
        )
        def slow():
            time.sleep(0.03)

        job = Pipeline.discover("limits")
        self.assertIn(slow, job.steps)
        with self.assertRaisesRegex(TimeoutError, "slow"):
            job.run()

        @step(cache=lambda values, context: str(values["weights"].value))
        def evaluate(weights):
            return weights.value * 2

        cached = Pipeline.from_steps(evaluate, name="key", inputs="weights")
        with tempfile.TemporaryDirectory() as path:
            cached.run({"weights": Weights(2)}, cache_dir=path)
            self.assertTrue(
                cached.run({"weights": Weights(2)}, cache_dir=path).step_results["evaluate"].cached,
            )
            self.assertEqual(cached.run({"weights": Weights(3)}, cache_dir=path)["evaluate"], 6)

    def test_cli_inspects_and_executes_a_file_with_sibling_imports(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            (folder / "math_job_helpers.py").write_text("def squared(x): return x*x\n")
            source = folder / "job.py"
            source.write_text(
                "from flowyml.light import Pipeline, step\nfrom math_job_helpers import squared\n"
                'job = Pipeline.from_steps(step(squared), name="sample", inputs="x")\n',
            )
            ref = str(source) + ":job"
            args = folder / "inputs.json"
            args.write_text(json.dumps({"x": 4}))
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(["inspect", ref]), 0)
                self.assertEqual(
                    main(["run", ref, "--tui", "--no-cache", "--inputs-file", str(args)]),
                    0,
                )
            self.assertIn("Artifacts", stdout.getvalue())
            self.assertIn("squared  completed", stderr.getvalue())
            self.assertNotIn("\x1b", stderr.getvalue())
