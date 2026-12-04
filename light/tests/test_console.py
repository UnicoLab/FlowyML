"""The local command contract also runs against the SDK wheel during release verification."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from flowyml_light.cli import main


class SharedConsole(unittest.TestCase):
    def test_file_module_and_factory_share_a_guarded_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "orders_pkg").mkdir()
            (directory / "orders_pkg" / "__init__.py").touch()
            (directory / "orders_pkg" / "values.py").write_text("factor = 2\n")
            file = directory / "orders_pkg" / "training.py"
            file.write_text(
                "from .values import factor\nfrom flowyml.light import Pipeline, step\n"
                "from pathlib import Path\n"
                "counter = Path('imports')\n"
                "counter.write_text((counter.read_text() if counter.exists() else '') + 'x')\n"
                "def create_pipeline():\n"
                "    @step(outputs='total', pipeline='orders_preview_test')\n"
                "    def scale(x):\n"
                "        Path('executed').write_text(str(x * factor))\n"
                "        return x * factor\n"
                "    return Pipeline.from_steps(scale, name='orders', inputs='x')\n",
            )
            original = Path.cwd()
            os.chdir(directory)
            try:
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main(["inspect", str(file)]), 0)
                    self.assertEqual(
                        main(["run", "orders_pkg.training:create_pipeline", "--dry-run"]),
                        0,
                    )
                    self.assertFalse((directory / "executed").exists())
                    from flowyml.light import Pipeline

                    with self.assertRaisesRegex(ValueError, "No steps registered"):
                        Pipeline.discover("orders_preview_test")
                    self.assertEqual(
                        main(["run", str(file), "--inputs", '{"x": 4}', "--no-cache"]),
                        0,
                    )
                    self.assertEqual((directory / "executed").read_text(), "8")
                    self.assertIn("total", out.getvalue())
                    self.assertEqual((directory / "imports").read_text(), "x")
            finally:
                os.chdir(original)

    def test_inspection_blocks_a_top_level_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sentinel = directory / "executed"
            file = directory / "unguarded_local_job.py"
            file.write_text(
                "from flowyml.light import Pipeline, step\nfrom pathlib import Path\n"
                f"@step\ndef train():\n    Path({str(sentinel)!r}).touch()\n"
                "job = Pipeline.from_steps(train, name='guarded')\njob.run()\n",
            )
            for args in (["inspect", str(file)], ["run", str(file), "--dry-run"]):
                with self.assertRaises(SystemExit) as exc, redirect_stderr(io.StringIO()) as err:
                    main(args)
                self.assertEqual(exc.exception.code, 2)
                self.assertIn("during validation", err.getvalue())
                self.assertFalse(sentinel.exists())
