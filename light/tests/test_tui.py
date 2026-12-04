import importlib.util
import unittest

from flowyml.light import Dataset, Metrics, Pipeline, current_context, step


@unittest.skipUnless(importlib.util.find_spec("textual"), "optional TUI extra")
class TerminalInspector(unittest.IsolatedAsyncioTestCase):
    async def test_keyboard_inspection_user_logs_rerun_and_failure(self):
        from flowyml_light._tui import JobApp
        from textual.widgets import DataTable, RichLog, Static

        attempts = 0
        data = Dataset("rows", list)
        metrics = Metrics("metrics", dict, "Training metrics")

        @step(inputs=data, outputs=metrics)
        def measure(rows, divisor):
            nonlocal attempts
            attempts += 1
            print("user output")
            if attempts == 2:
                raise ValueError("invalid row")
            self.assertEqual(current_context().divisor, divisor)
            return {"loss": len(rows) / divisor}

        @step(inputs=metrics)
        def publish(metrics):
            return metrics["loss"]

        job = Pipeline.from_steps(publish, measure, name="training", inputs=data, context={"divisor": 2})
        app = JobApp(job, {"rows": [1]}, cache_dir=None, context={"divisor": 10})
        async with app.run_test(size=(100, 30)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(app.outcome["publish"], 0.1)
            self.assertIn("loss=0.1", str(app.query_one("#detail", Static).content))
            self.assertIn(
                "user output",
                " ".join(line.text for line in app.query_one(RichLog).lines),
            )
            await pilot.press("down")
            self.assertEqual(app.query_one(DataTable).cursor_row, 1)
            await pilot.press("r")
            await app.workers.wait_for_complete()
            self.assertIsInstance(app.failure, ValueError)
            self.assertEqual(app.latest["measure"].status, "failed")
            await pilot.press("q")
