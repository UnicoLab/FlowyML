import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from flowyml.light import Context, Pipeline, context, current_context, step
from flowyml_light.cli import main


class ContextDiscovery(unittest.TestCase):
    def test_build_discovers_visible_steps_once_and_protects_artifacts(self):
        @step
        def score(samples, gain, /, *, bias=0):
            return sum(samples) * gain + bias

        @step
        def samples():
            return [2, 3]

        @step(register=False)
        def excluded(unwired):
            raise AssertionError(unwired)

        alias = score
        defaults = context(gain=2).inherit(bias=1).inherit(samples="unused")
        self.assertEqual((defaults.gain, defaults["gain"]), (2, 2))
        job = Pipeline("scores", auto_discover=True, context=defaults)
        self.assertEqual(Pipeline("scores", context=defaults).run()["score"], 11)
        self.assertIs(alias, score)
        self.assertEqual([n.name for n in job.build().topological_sort()], ["samples", "score"])
        self.assertEqual(job.dag.get_dependencies("score"), {"samples"})
        self.assertEqual(job.run()["score"], 11)
        self.assertEqual(job.run(context={"gain": 4})["score"], 21)
        self.assertEqual(job.run()["score"], 11)
        self.assertEqual(Pipeline.discover("scores", context=defaults).run()["score"], 11)
        self.assertEqual(
            Pipeline.from_steps(score, name="reuse", inputs=["samples", "gain"]).run({"samples": [2], "gain": 3})[
                "score"
            ],
            6,
        )
        self.assertNotIn("unused", job.describe())

    def test_registered_pipeline_scopes_and_explicit_ports(self):
        @step
        def unrelated():
            return "visible"

        @step(pipeline="discover-scoped-test", inputs={"value": "raw"})
        def selected(value, /, *, mode):
            return value, mode

        @step(pipeline="discover-other-test")
        def other():
            return "other"

        job = Pipeline.discover("discover-scoped-test", inputs="raw", context={"raw": "shadow", "mode": "train"})
        self.assertEqual([n.name for n in job.build().topological_sort()], ["selected"])
        self.assertEqual(job.run({"raw": 9})["selected"], (9, "train"))
        with self.assertRaisesRegex(ValueError, "unbound parameter.*mode"):
            Pipeline.from_steps(selected, inputs="raw", name="missing")
        with self.assertRaisesRegex(ValueError, "undefined asset 'raw'"):
            Pipeline.from_steps(selected, name="missing-source", context={"raw": 9, "mode": "train"})

    @patch("flowyml_light.pipeline.time.sleep")
    def test_context_survives_retries_conditions_cache_hits_and_failures(self, sleep):
        attempts = []

        @step(retry=1, condition=lambda enabled: enabled and current_context().gain == 2)
        def flaky():
            attempts.append(current_context().gain)
            if len(attempts) == 1:
                raise ValueError("retry")
            return 3

        @step(cache=True)
        def cached(flaky):
            return flaky + current_context().bias

        job = Pipeline.from_steps(cached, flaky, name="attempts", context=Context(enabled=True, gain=2, bias=10))
        with tempfile.TemporaryDirectory() as path:

            def observe(event):
                self.assertEqual(current_context().gain, 2)

            first = job.run(cache_dir=path, on_event=observe)
            self.assertEqual(first["cached"], 13)
            self.assertEqual(first.step_results["flaky"].retries, 1)
            self.assertTrue(job.run(cache_dir=path, on_event=observe).step_results["cached"].cached)
            self.assertEqual(job.run(cache_dir=path, context={"bias": 9})["cached"], 12)
            self.assertEqual(
                job.run(cache_dir=path, context={"enabled": False}).step_results["cached"].status,
                "skipped",
            )
        sleep.assert_called_once()
        with self.assertRaises(RuntimeError):
            current_context()

        @step
        def fail():
            raise ValueError(current_context().reason)

        with self.assertRaisesRegex(ValueError, "example"):
            Pipeline.from_steps(fail, name="fail").run(context={"reason": "example"})
        with self.assertRaises(RuntimeError):
            current_context()

    def test_custom_key_sees_bound_and_ambient_parameters(self):
        def fingerprint(values, params):
            self.assertEqual(current_context().salt, params["salt"])
            return f"{values['degree']}/{params['salt']}"

        @step(cache=fingerprint)
        def output(degree):
            return degree + current_context().salt

        job = Pipeline.from_steps(output, name="keys", context={"degree": 2, "salt": 3})
        with tempfile.TemporaryDirectory() as path:
            self.assertEqual(job.run(cache_dir=path)["output"], 5)
            self.assertTrue(job.run(cache_dir=path).step_results["output"].cached)
            self.assertEqual(job.run(cache_dir=path, context={"salt": 4})["output"], 6)

    def test_nested_and_concurrent_jobs_restore_the_callers_context(self):
        barrier = Barrier(2)

        @step
        def inner():
            return current_context().label

        nested = Pipeline.from_steps(inner, name="inner", context={"label": "inside"})

        @step
        def outer(label):
            barrier.wait(timeout=5)
            inside = nested.run()["inner"]
            return label, inside, current_context().label

        job = Pipeline.from_steps(outer, name="outer", context={"label": "base"})
        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(lambda value: job.run(context={"label": value})["outer"], ["a", "b"]))
        self.assertEqual(results, [("a", "inside", "a"), ("b", "inside", "b")])
        self.assertEqual(job.context.label, "base")

    def test_console_auto_graph_and_context_in_terminal(self):
        with tempfile.TemporaryDirectory() as path:
            script = Path(path) / "job.py"
            script.write_text(
                "from flowyml.light import Pipeline, step, context, current_context\n"
                "@step\ndef report(row, mode):\n print(mode, current_context().mode, row)\n"
                "@step\ndef row(): return 42\n"
                "job = Pipeline('test', auto_discover=True, context=context(mode='default'))\n",
            )
            ref = str(script) + ":job"
            output, errors = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                self.assertEqual(main(["inspect", ref]), 0)
                self.assertEqual(main(["run", ref, "--dry-run", "-c", "mode=dry"]), 0)
                self.assertNotIn("dry dry", output.getvalue())
                self.assertEqual(main(["run", ref, "--tui", "--no-cache", "-c", "mode=live"]), 0)
            self.assertIn("report ← mode", output.getvalue())
            self.assertIn("live live 42", output.getvalue())
            self.assertIn("report  completed", errors.getvalue())
