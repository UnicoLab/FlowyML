import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from outline import outline


class OutlineTests(unittest.TestCase):
    def test_import_alias_factory_chaining_multiline_and_multiple_pipelines(self):
        source = """import flowyml as f
from flowyml import step as task, Pipeline as P
@task(name='extract', outputs=['x'])
def load():
    raise RuntimeError('indexing imported a module')
@f.step(inputs=['x'], outputs=['z'])
def fit(x):
    return x
def build():
    p = P('one').add_step(load)
    return p
pipeline: P = P.from_steps(
    fit, name='two')
"""
        result = outline(source)
        self.assertEqual(
            [(p["name"], p["symbol"]) for p in result["pipelines"]],
            [("one", "build"), ("two", "pipeline")],
        )
        self.assertEqual([(s["name"], s["line"]) for s in result["steps"]], [("extract", 3), ("fit", 6)])
        self.assertEqual(result["steps"][1]["inputs"], ["x"])

    def test_workspace_discovers_percent_notebooks_without_a_flowyml_import(self):
        for marker in ("# %%", "# %% [markdown]", '# %% id=abc "Title"'):
            with self.subTest(marker=marker):
                self.assertTrue(outline(marker + "\n# Notes")["notebook"])
        self.assertIsNone(outline("# %%sql\n# SELECT 1"))

    def test_non_flowyml_decorators_and_factories_with_required_args(self):
        self.assertIsNone(outline("from somewhere import step\n@step\ndef fit(): pass"))
        self.assertIsNone(outline("from flowyml import Pipeline\ndef factory(x):\n return Pipeline(x)"))
        self.assertIn("error", outline("from flowyml import step\n@step\ndef broken("))

    def test_metadata_notebook(self):
        self.assertTrue(outline("# /// flowyml-notebook\n# ///\n# %%\nx = 1")["notebook"])
