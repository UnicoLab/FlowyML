# 🌊 flowyml

<p align="center">
  <img src="docs/logo.png" width="350" alt="flowyml Logo"/>
  <br>
  <em>The Enterprise-Grade ML Pipeline Framework for Humans</em>
  <br>
  <br>
  <p align="center">
    <a href="https://github.com/UnicoLab/FlowyML/actions"><img src="https://img.shields.io/github/actions/workflow/status/UnicoLab/FlowyML/ci.yml?branch=main" alt="CI Status"></a>
    <a href="https://pypi.org/project/flowyml/"><img src="https://img.shields.io/pypi/v/flowyml" alt="PyPI Version"></a>
    <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.10+-blue.svg" alt="Python 3.10+"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License"></a>
    <a href="https://unicolab.ai"><img src="https://img.shields.io/badge/UnicoLab-ai-red.svg" alt="UnicoLab"></a>
  </p>
</p>

---

**FlowyML** is a lightweight yet powerful ML pipeline orchestration framework. It bridges the gap between rapid experimentation and enterprise production by making assets first-class citizens. Write pipelines in pure Python, and scale them to production without changing a single line of code.

## 🚀 Why FlowyML?

| Feature | FlowyML | Traditional Orchestrators |
|---------|---------|---------------------------|
| **Developer Experience** | 🐍 **Native Python** - No DSLs, no YAML hell. | 📜 Complex YAML or rigid DSLs. |
| **Type-Based Routing** | 🧠 **Auto-Routing** - Define WHAT, we handle WHERE. | 🔌 Manual wiring to cloud buckets. |
| **Smart Caching** | ⚡ **Multi-Level** - Smart content-hashing skips re-runs. | 🐢 Basic file-timestamp checking. |
| **Asset Management** | 📦 **First-Class Assets** - Models & Datasets with lineage. | 📁 Generic file paths only. |
| **Multi-Stack** | 🌍 **Abstract Infra** - Switch local/prod with one env var. | 🔒 Vendor lock-in or complex setup. |
| **GenAI Ready** | 🤖 **LLM Tracing** - Built-in token & cost tracking. | 🧩 Requires external tools. |
| **Build-Time Validation** | ✅ **Type Safety** - Catches mismatches at build time. | 💥 Runtime errors only. |
| **Map Tasks** | 🗺️ **Parallel Maps** - `@map_task` with retries & concurrency. | 🔁 Manual parallelism boilerplate. |
| **Dynamic Workflows** | 🔀 **Runtime DAGs** - Generate pipelines based on data. | 📐 Static definitions only. |
| **GenAI Assets** | 🎯 **Prompt & Checkpoint** - First-class prompt versioning and training resumability. | 📝 Unmanaged text files. |
| **Stack Hydration** | 🏗️ **YAML → Live Stack** - `StackConfig.to_stack()` wires infra automatically. | ⚙️ Manual component assembly. |

---

## ⚡️ Quick Start

This is a complete, multi-step ML pipeline with auto-injected context:

```python
from flowyml import Pipeline, step, context

@step(outputs=["dataset"])
def load_data(batch_size: int = 32):
    return [i for i in range(batch_size)]

@step(inputs=["dataset"], outputs=["model"])
def train_model(dataset, learning_rate: float = 0.01):
    print(f"Training on {len(dataset)} items with lr={learning_rate}")
    return "model_v1"

# Configure and Run
ctx = context(learning_rate=0.05, batch_size=64)
pipeline = Pipeline("quickstart", context=ctx)
pipeline.add_step(load_data).add_step(train_model)

pipeline.run()
```

---

## 🌟 Key Features

### 1. 🧠 Type-Based Artifact Routing (New in 1.8.0)
Define artifact types in code, and FlowyML automatically routes them to your cloud infrastructure.
```python
@step
def train(...) -> Model:
    # Auto-saved to GCS/S3 and registered to Vertex AI / SageMaker
    return Model(obj, name="classifier")
```

### 2. 🌍 Multi-Stack Configuration
Manage local, staging, and production environments in a single `flowyml.yaml`.
```bash
export FLOWYML_STACK=production
python pipeline.py  # Now runs on Vertex AI with GCS storage
```

### 3. 🛡️ Intelligent Step Grouping
Group consecutive steps to run in the same container. Perfect for reducing overhead while maintaining clear step boundaries.

### 4. 📊 Built-in Observability
Beautiful dark-mode dashboard to monitor pipelines, visualize DAGs, and inspect artifacts in real-time.

### 5. 🎯 Evaluations Framework
Production-grade evaluation system with 29+ scorers — classification, regression, GenAI (LLM-as-a-judge), and adapters for **DeepEval**, **RAGAS**, and **Phoenix**:
```python
from flowyml.evals import evaluate, EvalDataset, get_scorer

data = EvalDataset.create_genai("my_test", examples=[...])
result = evaluate(data=data, scorers=[get_scorer("relevance"), get_scorer("ragas.faithfulness")])
result.notify_if_regression(threshold=0.05)
```

### 6. 🗺️ Map Tasks & Dynamic Workflows
Distribute work over collections with `@map_task` and generate pipelines at runtime with `@dynamic`:
```python
from flowyml import map_task, dynamic

@map_task(concurrency=8, retries=2, min_success_ratio=0.95)
def process_document(doc: dict) -> dict:
    return transform(doc)

@dynamic(outputs=["best_model"])
def hyperparameter_search(config: dict):
    sub = Pipeline("hp_search")
    for lr in config["learning_rates"]:
        sub.add_step(train_with_lr(lr))
    return sub
```

### 7. 📦 Artifact Catalog with Lineage
Centralized artifact discovery, tagging, and lineage tracking — works local and remote:
```python
from flowyml import ArtifactCatalog

catalog = ArtifactCatalog()  # Auto-selects local SQLite or remote API
catalog.register(name="classifier", artifact_type="Model", parent_ids=[dataset_id])
lineage = catalog.get_lineage(model_id)  # Full parent→child graph
```

---

## 📦 Installation

| What you want to run | Release install |
| --- | --- |
| Basic SDK with tracking, artifact storage, CLI, and Studio (default) | `python -m pip install flowyml` |
| Light for local Python pipelines, named artifacts, retries, and caching | `python -m pip install flowyml-light` |
| Light with the interactive terminal inspector | `python -m pip install "flowyml-light[tui]"` |
| Basic plus a framework or provider | `python -m pip install "flowyml[pytorch]"` or `python -m pip install "flowyml[tensorflow,azure]"` |
| Basic with all supported integration extras | `python -m pip install "flowyml[all]"` |

Both installs use `flowyml inspect`, `flowyml run`, and `python -m flowyml`. A local job keeps its imports, command line, and cache when you add Basic. The explicit `flowyml[basic]` spelling is equivalent to plain `flowyml`. [Run and upgrade a local job](light/README.md)

If you already use an older all-in-one FlowyML release, follow the [one-time upgrade instructions](docs/INSTALLATION.md#upgrading-an-older-all-in-one-install).

From this checkout, install Basic with `poetry install --only main` or `python -m pip install ./runtime .`. For standalone Light, use `python -m pip install ./runtime ./light`.

---

## 📓 FlowyML Notebook — Design Pipelines Visually

**[FlowyML Notebook](https://github.com/UnicoLab/flowyml-notebook)** is the companion reactive notebook environment for FlowyML. It replaces Jupyter with a **DAG-powered, production-ready** notebook that ships directly to FlowyML pipelines.

| Feature | Description |
|---------|-------------|
| 🔄 **Reactive DAG** | Cells form a dependency graph — change a variable, only dependent cells re-execute |
| 📝 **Pure .py Storage** | Git-friendly, lintable, importable — no `.ipynb` JSON |
| 🚀 **Pipeline Promotion** | Promote notebooks to production FlowyML pipelines with one click |
| 🧾 **43 Recipes** | Reusable code templates across Core, Assets, ML, Evals, and more |
| 🤖 **AI Assistant** | Context-aware code generation (OpenAI, Google AI, Ollama, Anthropic) |
| 📊 **Rich Data Explorer** | Automatic DataFrame profiling with statistics, charts, and correlations |
| 🌐 **Publish as App** | Turn any notebook into a web app with 5 layout options |

```bash
pip install flowyml-notebook
fml-notebook dev  # 🔥 Launch with hot-reload
```

> 📖 **[FlowyML Notebook Documentation](https://unicolab.github.io/flowyml-notebook/latest/)** · **[GitHub](https://github.com/UnicoLab/flowyml-notebook)** · **[PyPI](https://pypi.org/project/flowyml-notebook/)**

---

## Visual Studio Code

FlowyML Studio opens a live dependency graph beside FlowyML Python files and notebooks in VS Code. The preview follows edits, flags broken connections in the editor, and links steps to their source for breakpoint debugging. Select an execution in **Recent Runs** to inspect its metrics and artifacts, watch recorded step statuses on the DAG, and follow logs for one step or the whole job. Install the extension from a FlowyML release that includes Studio with the matching SDK command.

```bash
flowyml vscode install
```

For a local build, choose **Extensions → … → Install from VSIX** and select `flowyml-studio.vsix`. [Extension guide and build instructions](extensions/vscode/README.md)

## Zed

Install native FlowyML diagnostics, source navigation and snippets with `flowyml zed install --project .`. Open a Python pipeline in Zed to see the live Studio graph in your browser. Use the project tasks to run or debug a pipeline, follow worker logs, inspect artifacts in the dashboard, or open a FlowyML notebook. The SDK release includes the matching native extension and language server. [Zed setup and features](extensions/zed/README.md)

## 📚 Documentation

### Give a coding agent the FlowyML skill

Copy the entire [flowyml skill folder](.agents/skills/flowyml/) into another project, or give it to a file-reading agent and ask it to open the [skill instructions](.agents/skills/flowyml/SKILL.md). The folder includes runnable flat and dynamic pipelines, a worker image and an installable Azure ML component.

| Project skill location | Clients |
| --- | --- |
| `.agents/skills/flowyml/` | [Codex](https://developers.openai.com/codex/skills), [GitHub Copilot](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills), [Gemini CLI](https://geminicli.com/docs/cli/skills/) and [Antigravity](https://antigravity.google/docs/skills) |
| `.claude/skills/flowyml/` | [Claude Code](https://code.claude.com/docs/en/skills) |

Try asking “Use the FlowyML skill to build a flat training pipeline with a configurable holdout. Store the evaluation report in MLflow and verify that a second Docker worker can read the training artifacts.”

### Framework guides

Visit **[FlowyML Docs](https://unicolab.github.io/FlowyML/latest/)** for the full guide:

- **[Getting Started](https://unicolab.github.io/FlowyML/latest/getting-started)** — Build your first pipeline in 5 minutes
- **[Core Concepts](https://unicolab.github.io/FlowyML/latest/core/pipelines)** — Pipelines, Steps, Context, and Assets
- **[Features Explorer](https://unicolab.github.io/FlowyML/latest/FEATURES)** — 20+ features deep dive
- **[Ecosystem](https://unicolab.github.io/FlowyML/latest/ecosystem)** — FlowyML Notebook, Keras tools, and integrations
- **[API Reference](https://unicolab.github.io/FlowyML/latest/api/core)** — Full API documentation

---
<p align="center">
  <strong>Built with ❤️ by <a href="https://unicolab.ai">UnicoLab</a></strong>
</p>
