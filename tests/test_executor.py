"""Test suite for executor functionality."""

import unittest
from unittest.mock import patch

from flowyml import Pipeline, step
from flowyml.core.context import Context
from flowyml.core.executor import LocalExecutor, local_stop_scope
from tests.base import BaseTestCase


class TestExecutor(BaseTestCase):
    """Test suite for executor functionality."""

    def test_local_executor_creation(self):
        """Test creating a local executor."""
        executor = LocalExecutor()
        self.assertIsNotNone(executor)

    def test_executor_executes_step(self):
        """Test that executor can execute a step."""

        @step
        def simple_step():
            return 42

        p = Pipeline("executor_test")
        p.add_step(simple_step)

        result = p.run()
        self.assertTrue(result.success)
        self.assertEqual(result["simple_step"], 42)

    def test_executor_handles_step_failure(self):
        """Test that executor handles step failures."""

        @step
        def failing_step():
            raise ValueError("Test error")

        p = Pipeline("failure_test")
        p.add_step(failing_step)

        result = p.run(auto_start_ui=False)
        self.assertFalse(result.success)
        self.assertEqual(result.step_results["failing_step"].retries, 0)

    def test_executor_counts_only_additional_attempts_on_failure(self):
        attempts = 0

        @step(retry=2)
        def unavailable():
            nonlocal attempts
            attempts += 1
            raise ConnectionError("unavailable")

        with patch("flowyml.core.executor.time.sleep"):
            result = LocalExecutor().execute_step(unavailable, {}, {})

        self.assertFalse(result.success)
        self.assertEqual(attempts, 3)
        self.assertEqual(result.retries, 2)

    def test_executor_excludes_a_retry_cancelled_during_backoff(self):
        @step(retry=2)
        def unavailable():
            raise ConnectionError("unavailable")

        with local_stop_scope(None, "retry-test", None) as stop:
            with patch("flowyml.core.executor.time.sleep", side_effect=lambda _: stop.signal.set()):
                result = LocalExecutor().execute_step(unavailable, {}, {})

        self.assertTrue(result.stopped)
        self.assertEqual(result.retries, 0)

    def test_executor_with_multiple_steps(self):
        """Test executor with multiple sequential steps."""

        @step
        def step1():
            return 10

        @step
        def step2(value: int):
            return value * 2

        @step
        def step3(value: int):
            return value + 5

        p = Pipeline("multi_step", context=Context(value=10))
        p.add_step(step1)
        p.add_step(step2)
        p.add_step(step3)

        result = p.run()
        self.assertTrue(result.success)

    def test_executor_step_timing(self):
        """Test that executor tracks step execution time."""

        @step
        def timed_step():
            import time

            time.sleep(0.1)
            return "done"

        p = Pipeline("timing_test")
        p.add_step(timed_step)

        result = p.run()
        self.assertTrue(result.success)
        self.assertIn("timed_step", result.step_results)


if __name__ == "__main__":
    unittest.main()
