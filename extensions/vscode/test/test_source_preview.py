"""Regression cases for passive source previews and diagnostics."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from source_preview import preview


class SourcePreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "pkg" / "pipeline.py"
        self.file.parent.mkdir()

    def graph(self, main, **buffers):
        return preview(
            {
                "file": str(self.file),
                "root": str(self.root),
                "buffers": {str(self.file): main, **{str(self.file.parent / p): v for p, v in buffers.items()}},
            },
        )

    def test_artifact_contracts_follow_unsaved_imports_and_reexports(self):
        main = """from flowyml.light import Pipeline, step
from .ports import observations as rows
from . import contracts as types
@step(outputs=rows)
def load(): return []
@step(inputs={"values": rows}, outputs=types.fitted)
def train(values): return 1
job = Pipeline.from_steps(load, train, name="cross-file")
"""
        result = self.graph(
            main,
            **{
                "ports.py": "from .contracts import samples as observations\n",
                "contracts.py": "from flowyml.light import Dataset, Model\nsamples = Dataset('data/samples', list, 'Lab records')\nfitted = Model('model/v1', python_type=int)\nraise RuntimeError('must not import')\n",
            },
        )
        graph = result["graphs"][0]
        self.assertEqual(graph["issues"], [])
        load, train = graph["nodes"]
        self.assertEqual(train["dependencies"], [load["name"]])
        self.assertEqual(
            load["portDetails"]["data/samples"],
            {"type": "Dataset", "pythonType": "list", "description": "Lab records"},
        )
        self.assertEqual(train["portDetails"]["model/v1"]["pythonType"], "int")
        self.assertIn(str(self.file.parent / "contracts.py"), result["files"])

    def test_import_alias_unsaved_buffers_and_factory_membership(self):
        result = self.graph(
            """from flowyml import Pipeline as P
from . import tasks as t
from .tasks import fit as trainer
raise RuntimeError('preview ran project code')
def build():
    members = [t.load, trainer]
    p = P('Train')
    p.add_steps(members)
    return p
other = P.from_steps(t.load, name='Other')
""",
            **{
                "tasks.py": """from flowyml import step
@step(outputs=['X'])
def load(): pass
@step(inputs=['X'])
def fit(): pass
@step
def unrelated(): pass
""",
            },
        )
        train, other = result["graphs"]
        self.assertEqual([s["label"] for s in train["nodes"]], ["load", "fit"])
        self.assertEqual(train["nodes"][1]["dependencies"], [train["nodes"][0]["name"]])
        self.assertFalse(train["issues"])
        self.assertEqual([s["label"] for s in other["nodes"]], ["load"])

    def test_light_artifacts_and_mapped_arguments_connect_without_running_source(self):
        graph = self.graph(
            """from flowyml import light
training = light.Dataset("data/train", list)
score = light.Metrics(name="metrics/evaluation")
@light.step(outputs=training)
def load():
    raise RuntimeError("preview executed user code")
@light.step(inputs={"samples": training, "cutoff": light.Artifact("threshold")}, outputs=score, cache=True)
def evaluate(samples, cutoff): pass
def create_pipeline():
    cutoff = light.Artifact("threshold")
    return light.Pipeline("training", [load, evaluate], inputs=cutoff)
""",
        )["graphs"][0]
        self.assertEqual(graph["issues"], [])
        load, evaluate = graph["nodes"]
        self.assertEqual(load["outputs"], ["data/train"])
        self.assertIs(load["cache"], False)
        self.assertEqual(evaluate["inputs"], ["data/train", "threshold"])
        self.assertEqual(evaluate["outputs"], ["metrics/evaluation"])
        self.assertEqual(evaluate["dependencies"], [load["name"]])
        self.assertIs(evaluate["cache"], True)

    def test_light_inferred_inputs_and_partial_declarations(self):
        graph = self.graph(
            """from flowyml.light import Pipeline, step
@step
def sample(): pass
@step
def summarize(sample, optional=0, *, scale): pass
@step(outputs=["known", lookup()])
def dynamic(): pass
job = Pipeline.from_steps(sample, summarize, dynamic, name="demo", inputs="scale")
""",
        )["graphs"][0]
        sample, summarize, dynamic = graph["nodes"]
        self.assertEqual(summarize["inputs"], ["sample", "scale"])
        self.assertEqual(summarize["outputs"], ["summarize"])
        self.assertEqual(summarize["dependencies"], [sample["name"]])
        self.assertEqual(dynamic["outputs"], ["known"])
        self.assertTrue(dynamic["dynamic"])
        self.assertFalse(any(i["severity"] == "error" for i in graph["issues"]))

    def test_checks_missing_assets_duplicates_and_cycle_at_the_source(self):
        result = self.graph(
            """from flowyml import Pipeline as P, step
@step(inputs=['b','missing'], outputs=['a','same'])
def left(b, missing): pass
@step(inputs=['a'], outputs=['b','same'])
def right(a): pass
p = P.from_steps(left,right,name='Checks')
""",
        )["graphs"][0]
        self.assertEqual(len(result["nodes"]), 2)
        issues = result["issues"]
        self.assertTrue(any("Dependency cycle" in i["message"] and i["severity"] == "error" for i in issues))
        self.assertTrue(any("'missing'" in i["message"] and i["line"] == 2 for i in issues))
        self.assertEqual([i["severity"] for i in issues if "More than one" in i["message"]], ["warning", "warning"])

    def test_file_only_and_partial_scopes_do_not_report_external_inputs_as_errors(self):
        source = """from flowyml import Pipeline, step
@step(inputs=['external'])
def consume(x): pass
"""
        standalone = self.graph(source)["graphs"][0]
        partial = self.graph(source + "p = Pipeline.from_steps(consume, *make_steps(), name='Dynamic')")["graphs"][0]
        for graph in [standalone, partial]:
            self.assertTrue(all(i["severity"] == "information" for i in graph["issues"]))
        self.assertTrue(any("runtime" in i["message"] for i in partial["issues"]))

    def test_syntax_error_in_imported_buffer_points_at_that_file(self):
        result = self.graph(
            "from flowyml import Pipeline\nfrom .s import fit\np=Pipeline.from_steps(fit,name='X')",
            **{"s.py": "from flowyml import step\n@step\ndef fit(:\n"},
        )
        self.assertEqual(result["file"], str(self.file.parent / "s.py"))
        self.assertEqual(result["line"], 2)
        self.assertIn(result["file"], result["files"])

    def test_ordinary_python_has_no_graph(self):
        self.assertEqual(self.graph("message = 'flowyml'")["graphs"], [])
