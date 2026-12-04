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

    def test_auto_discovery_matches_context_and_visible_imports_before_construction(self):
        graph = self.graph(
            """from flowyml.light import Pipeline, step, Context
from .values import samples as observations
from .values import samples as duplicate
defaults = Context(gain=2).inherit(samples="existing artifact")
@step
def score(samples, gain, /, *, bias=0): pass
@step(register=False)
def excluded(missing): pass
job = Pipeline("scores", context=defaults.inherit(bias=1))
@step
def later(unrelated): pass
""",
            **{"values.py": "from flowyml.light import step\n@step\ndef samples(): raise RuntimeError('preview ran')"},
        )["graphs"][0]
        self.assertEqual(graph["issues"], [])
        nodes = {node["label"]: node for node in graph["nodes"]}
        self.assertEqual(set(nodes), {"samples", "score"})
        self.assertEqual(nodes["score"]["inputs"], ["samples"])
        self.assertEqual(nodes["score"]["contextParams"], ["gain", "bias"])
        self.assertEqual(nodes["score"]["dependencies"], [nodes["samples"]["name"]])

    def test_discovery_separates_factory_scopes_registered_tags_and_explicit_ports(self):
        graph = self.graph(
            """from flowyml_light import Pipeline, step
@step
def unrelated(): pass
def example():
    @step(pipeline="scoped")
    def source(): pass
    @step(inputs={"value": "source"}, pipeline="scoped")
    def score(value, gain): pass
    defaults = {"value": 999, "gain": 4}
    return Pipeline.discover("scoped", context=defaults)
def outside():
    @step
    def noise(): pass
""",
        )["graphs"][0]
        self.assertEqual(graph["issues"], [])
        nodes = {node["label"]: node for node in graph["nodes"]}
        self.assertEqual(set(nodes), {"source", "score"})
        self.assertEqual(nodes["score"]["contextParams"], ["gain"])
        self.assertEqual(nodes["score"]["dependencies"], [nodes["source"]["name"]])

    def test_existing_functions_wrapped_into_an_autodiscovered_job(self):
        graph = self.graph(
            """from flowyml.light import Dataset, Pipeline, step
rows = Dataset("source/data", list)
def extract(): return [1, 2]
def total(values, scale): return sum(values) * scale
read = step(extract, outputs=rows)
report = step(inputs={"values": rows}, cache=True)(total)
job = Pipeline("summary", context={"scale": 3})
""",
        )["graphs"][0]
        self.assertEqual(graph["issues"], [])
        read, report = graph["nodes"]
        self.assertEqual((read["symbol"], read["label"]), ("read", "extract"))
        self.assertEqual((report["symbol"], report["label"]), ("report", "total"))
        self.assertEqual(report["contextParams"], ["scale"])
        self.assertEqual(report["dependencies"], [read["name"]])
        self.assertEqual(report["portDetails"]["source/data"]["type"], "Dataset")

    def test_discovered_graph_reports_genuinely_unbound_artifacts(self):
        graph = self.graph(
            """from flowyml.light import Pipeline, step
@step
def compute(gain, typo): pass
job = Pipeline.discover("missing", context={"gain": 2})
""",
        )["graphs"][0]
        self.assertEqual(graph["nodes"][0]["inputs"], ["typo"])
        self.assertEqual([i["severity"] for i in graph["issues"]], ["error"])
        self.assertIn("typo", graph["issues"][0]["message"])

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
