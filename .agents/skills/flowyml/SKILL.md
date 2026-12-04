---
name: flowyml
description: Author and verify FlowyML Python steps, flat pipeline files, dynamic workflows and typed artifacts. Use when building a FlowyML project, configuring flowyml.yaml, extending a stack or plugin, connecting MLflow, or packaging workers for Azure ML or Vertex AI.
---

# Write FlowyML pipelines

Put the workflow in Python and the infrastructure in `flowyml.yaml`. The usual deliverable is an importable flat module with decorated functions, a zero-argument `create_pipeline()` factory and a guarded script entry point. This skill targets FlowyML 2.1.1. Check the target project's pin before borrowing a version-sensitive API.

## Start with the graph

1. Name the values crossing step boundaries. Give each a single producer and declare its consumers with `@step(inputs=[...], outputs=[...])`. These names establish execution order. Use identifiers such as `train_data` when the same graph will run in worker containers.
2. Put run settings such as a seed, threshold or holdout size in `context(...)`. Use a matching parameter name in the step signature. Keep credentials in the provider's runtime environment. Tracker hooks can record the context.
3. Keep step definitions at module scope and pass the decorated objects to `pipeline.add_steps([...])` or `Pipeline.from_steps(..., name=...)`. Calling a decorated function executes it immediately. Put `.run()` under `if __name__ == "__main__":`.
4. Build the graph, then run a small fixture through the actual entry point. Check terminal values, lineage and failure or skip behavior relevant to the task. For remote targets also exercise the worker entry point with persisted inputs from an earlier process.

The [flat training module](assets/training.py) and [local stack](assets/flowyml.yaml) can be copied into an empty directory. With FlowyML installed, run `python training.py` there. The four-step baseline produces a holdout MAE of 8.5 over two observations. To run it through the framework CLI, use `flowyml run training` from that directory.

## Choose the reference for the task

| Task | Read or adapt |
| --- | --- |
| Bind inputs and context, compose or discover steps, change branches or caching | [Pipeline authoring](references/pipelines.md) |
| Fan out over a collection or generate a DAG from an upstream result | [Dynamic workflows](references/dynamic.md) and [runnable window search](assets/sweep.py) |
| Design datasets, models, metrics, lineage, serialization and storage paths | [Artifacts and routing](references/artifacts.md) |
| Select local, Azure ML, Vertex AI or governed environment stacks | [Stack configuration](references/stacks.md) |
| Store run data and files in MLflow, or implement a provider integration | [Trackers and plugins](references/plugins.md) and [installable Azure compute-pool component](assets/azure-pool/pyproject.toml) |
| Build and exercise a worker image or submit it to a provider | [Docker and remote workers](references/workers.md), [Dockerfile](assets/Dockerfile) and [requirements](assets/requirements.txt) |

When adapting these patterns to another release, inspect the installed `flowyml.core.step.step`, `Pipeline.run` and the selected component constructor. In a source checkout, use the matching runnable example and its tests for the behavior in question. [Repository examples](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples)
