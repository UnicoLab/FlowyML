import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from flowyml.light import Artifact, Pipeline, step


class LocalJobs(unittest.TestCase):
    def test_existing_functions_named_artifacts_and_python_arguments(self):
        data = Artifact("raw/orders", list)
        total = Artifact("report/total", int)

        def summarize(values, /, *, factor=1):
            return sum(values) * factor, len(values)

        summary = step(inputs={"values": data}, outputs=[total, "count"])(summarize)

        @step(inputs={"value": total})
        def double(value):
            return value * 2

        job = Pipeline.from_steps(double, summary, name="orders", inputs=[data])
        self.assertIn("raw/orders", job.describe())
        self.assertEqual(summary([2, 4], factor=2), (12, 2))
        result = job.run({data: [2, 4]})
        self.assertEqual(result[total], 6)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["double"], 12)
        self.assertEqual(list(result.step_results), ["summarize", "double"])
        self.assertIn("double: completed", result.summary())

    def test_declared_ports_reserve_named_parameters_and_support_varargs(self):
        @step(inputs=["x", "first", "extra"])
        def join(first, second, *rest):
            return first, second, rest

        job = Pipeline.from_steps(join, inputs=["x", "first", "extra"], name="mix")
        self.assertEqual(job.run({"x": 1, "first": 2, "extra": 3})["join"], (2, 1, (3,)))

    def test_invalid_graph_and_inputs_fail_before_work(self):
        calls = []

        @step
        def reader():
            calls.append(1)
            return 1

        @step
        def consumer(missing):
            return missing

        with self.assertRaisesRegex(ValueError, "undefined asset 'missing'"):
            Pipeline.from_steps(reader, consumer, name="invalid")
        with self.assertRaisesRegex(ValueError, "Duplicate step"):
            Pipeline.from_steps(reader, reader, name="duplicate")
        with self.assertRaisesRegex(ValueError, "multiple sources"):
            Pipeline.from_steps(reader, name="duplicate", inputs=["reader"])
        pair = step(inputs="consumer", outputs="missing")(lambda consumer: consumer)
        with self.assertRaisesRegex(ValueError, "cycles"):
            Pipeline.from_steps(pair, consumer, name="cycle")
        job = Pipeline.from_steps(reader, consumer, name="inputs", inputs=Artifact("missing", int))
        for supplied, error in [
            ({}, ValueError),
            ({"other": 2}, ValueError),
            ({"missing": "x"}, TypeError),
        ]:
            with self.subTest(supplied=supplied), self.assertRaises(error):
                job.run(supplied)
        self.assertEqual(calls, [])

    def test_contracts_and_missing_outputs(self):
        typed = step(name="read", outputs=Artifact("amount", int))(lambda: "wrong")
        downstream = step(name="consume", inputs=Artifact("amount", str))(lambda amount: amount)
        with self.assertRaisesRegex(TypeError, "source declares int"):
            Pipeline.from_steps(typed, downstream, name="types")
        with self.assertRaisesRegex(TypeError, "artifact 'amount'"):
            Pipeline.from_steps(typed, name="type").run()
        incomplete = step(outputs=["first", "second"])(lambda: {"first": 1})
        with self.assertRaisesRegex(ValueError, "second"):
            Pipeline.from_steps(incomplete, name="outputs").run()

    @patch("flowyml_light.pipeline.time.sleep")
    def test_retries_preserve_exception_type_and_traceback(self, sleep):
        attempts = 0

        @step(retry=2)
        def flaky():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionError("temporary")
            return 3

        result = Pipeline.from_steps(flaky, name="recovery").run()
        self.assertEqual(result.step_results["flaky"].retries, 1)
        self.assertEqual(attempts, 2)

        @step(retry=1)
        def broken():
            raise ValueError("invalid row")

        try:
            Pipeline.from_steps(broken, name="errors").run()
        except ValueError as exc:
            import traceback

            self.assertEqual(traceback.extract_tb(exc.__traceback__)[-1].name, "broken")
            if sys.version_info >= (3, 11):
                self.assertIn("step 'broken'", exc.__notes__[0])
        else:
            self.fail("missing original exception")
        self.assertEqual(sleep.call_count, 2)

    def test_cache_survives_processes_and_invalidates_on_code_and_inputs(self):
        script = """from flowyml.light import Pipeline, step
import sys
@step(cache=True)
def transform(value):
    return value * 2
job = Pipeline.from_steps(transform, name="cache", inputs="value")
r = job.run({"value": int(sys.argv[1])}, cache_dir="cache")
print(r["transform"], r.step_results["transform"].cached)
"""
        with tempfile.TemporaryDirectory() as path:
            job = Path(path) / "job.py"
            job.write_text(script)

            def run(value):
                return subprocess.check_output(
                    [sys.executable, "-B", str(job), str(value)],
                    cwd=path,
                    text=True,
                ).strip()

            self.assertEqual(run(2), "4 False")
            self.assertEqual(run(2), "4 True")
            self.assertEqual(run(3), "6 False")
            job.write_text(script.replace("* 2", "* 3"))
            self.assertEqual(run(2), "6 False")

    def test_atomic_cache_corruption_none_and_unsupported_objects(self):
        @step(cache=True)
        def identity(value):
            return value

        job = Pipeline.from_steps(identity, name="shared", inputs="value")
        with tempfile.TemporaryDirectory() as path:
            cache = Path(path) / "cache"

            def run(value):
                return job.run({"value": value}, cache_dir=cache)

            other = object()
            self.assertIs(run(other)["identity"], other)
            self.assertFalse(cache.exists())
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(run, [None] * 8))
            self.assertTrue(all(result["identity"] is None for result in results))
            self.assertTrue(run(None).step_results["identity"].cached)
            (entry,) = cache.iterdir()
            entry.write_text("partial")
            self.assertFalse(run(None).step_results["identity"].cached)
            self.assertTrue(run(None).step_results["identity"].cached)
            self.assertFalse(
                job.run({"value": None}, cache_dir=None).step_results["identity"].cached,
            )

    def test_default_job_only_uses_memory(self):
        program = """
import os, sys
def audit(event, args):
    if event in {"sqlite3.connect", "socket.connect", "socket.bind", "subprocess.Popen", "os.mkdir"}:
        raise AssertionError(event)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
        raise AssertionError(event)
sys.addaudithook(audit)
from flowyml.light import Pipeline, step
@step
def read():
    return 3
@step
def double(read):
    return read * 2
assert Pipeline.from_steps(double, read, name="plain").run()["double"] == 6
assert "flowyml._sdk" not in sys.modules and "sqlite3" not in sys.modules
"""
        with tempfile.TemporaryDirectory() as path:
            subprocess.run(
                [sys.executable, "-B", "-c", program],
                check=True,
                cwd=path,
                env=os.environ.copy(),
            )
            self.assertEqual(os.listdir(path), [])
