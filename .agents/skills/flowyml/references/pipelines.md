# Flat files, steps and pipelines

Make the file importable from the project root. `flowyml run training` searches `pipelines/training.py`, `training.py`, then `pipelines/training_pipeline.py`. It loads `create_pipeline()` first or a module-level `pipeline` object second. A script guarded by `__main__` can also be executed with Python. Use `training:create_pipeline` for the worker import string when the module lives at the root.

## Bind each argument deliberately

| Where the value comes from | How to bind it |
| --- | --- |
| Another step | Match its declared output name in the consumer's `inputs` and parameter list. A type hint documents the value and helps build-time checking. |
| Run configuration | Construct `Pipeline("training", context=context(holdout=2))` and accept `holdout: int`. For one variation use `create_pipeline().run(context={"holdout": 1}, auto_start_ui=False)`. Overrides update that instance's context. Construct a fresh pipeline for an independent run, or make a child context with `base.inherit(...)`. |
| Caller-supplied data | A source step can accept a context argument or a same-named value seeded with `.run(inputs={...})` on the local executor. Its declared output gives downstream consumers a producer the DAG can validate. An input listed in a step's decorator needs a producer even when the caller seeds a value. |
| Constant or shared remote setting | Supply a default in the function signature or emit a settings artifact from a source step. For grouped remote workers, pass variable settings through named artifacts or the worker environment. |

Keep data keys and context keys distinct. The local executor merges context into step arguments and a collision can replace an upstream value. Pass typed overrides in Python. In 2.1.1 the CLI parses `-c key=value` as strings and assigns attributes to the context object, while injection reads the context's parameter map.

A single declared output carries the entire return value, including a dict or tuple. With several outputs, return a tuple of the same length and order. The local orchestrator also accepts a dict keyed by the exact declared names. Slash-separated keys such as `"data/train"` work locally through a positional fallback. Keep those data arguments in decorator order ahead of injected parameters. Exact Python identifiers travel cleanly through both local and remote workers.

The 2.1.1 edge validator compares the producer's whole return annotation to each consumer parameter. A producer annotated `-> tuple[Dataset, Dataset]` can therefore fail to build when a consumer expects one `Dataset`. The starter keeps the precise tuple annotation on `split_holdout`, uses the validator's `Any` pass-through only on its two-output adapter and keeps typed consumers. Omitting the adapter's return annotation also works and produces a warning. Exercise each emitted value in the fixture.

## Choose how the graph is assembled

- For one flat file, collect the module-level steps explicitly in `create_pipeline()`. A factory can choose steps, use a loop or assemble different graphs from the same functions. In larger projects keep decorated functions in importable modules and keep assembly in the factory.
- For discovery, import the modules containing the decorators, tag their steps with `@step(pipeline="training", ...)` and use `Pipeline("training", auto_discover=True)`. Discovery runs on build when there are no manually added steps. Untagged steps participate in every scope. An empty scope falls back to the full process registry in 2.1.1. Use explicit composition when unrelated modules share a process.
- The decorator registers by name by default. Give generated steps distinct names. Use `register=False` for factory-generated steps added explicitly, including ones recreated in later runs. Scope `clear_step_registry()` to tests that own the registry.

## Control execution

- **Conditions.** A leaf such as `@step(inputs=["metrics"], outputs=["qualified"], condition=lambda metrics, max_mae: metrics.get_metric("mae") <= max_mae)` can use upstream data and context on the local executor. The skipped step has `result.step_results[name].skipped` and publishes no value. A mandatory consumer needs an output on every path. Implement both outcomes in a step if the consumer always requires a value. For a separate branch, register `If(condition=..., then_step=..., else_step=...)` with `pipeline.add_control_flow(...)` and keep those branch steps out of the unconditional list. The showcase reads `ctx.steps[step_name].outputs[key]` and `ctx.params[key]`. [Branching example](https://github.com/UnicoLab/FlowyML/blob/01d9e02/examples/pipeline_showcase.py)
- **Caching and retries.** The default `cache="code_hash"` includes step source and context but omits upstream inputs. `cache="input_hash"` keys on inputs and context and omits the function body. Include a data or implementation version when the chosen strategy needs it. Use `cache=False` for external writes and changing sources, and `enable_cache=False` for a correctness fixture. A retryable step should tolerate a repeated write to the same destination. The decorator argument is `retry=2` for two additional attempts. [Cache key implementation](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/step.py)
- **Placement.** Use `execution_group="prepare"` for connected steps that should share a worker and compatible resources. For a GPU step, supply `ResourceRequirements(cpu="4", memory="16Gi", gpu=GPUConfig(gpu_type="nvidia-tesla-t4", count=1))` from `flowyml.core.resources`. Check the generated execution units and the provider's resource mapping. [Grouping example](https://github.com/UnicoLab/FlowyML/blob/01d9e02/examples/step_grouping_example.py)

## Verify the contract

For the bundled training file, run the following in the directory containing the module. The first call validates the graph. The second runs the steps, exercises typed context injection and checks a value that would change if the split used its default.

```python
from math import isclose
from training import create_pipeline

p = create_pipeline()
p.build()
assert p.dag.get_dependencies("evaluate_baseline") == {"fit_baseline", "split_observations"}
result = p.run(context={"holdout": 1}, auto_start_ui=False)
assert result.success, result.summary()
metrics = result.outputs["metrics"]
assert metrics.get_metric("n") == 1
assert isclose(metrics.get_metric("mae"), 9.8)
```

`p.dry_run()` also resolves the configured stack and checks applicable policies. Its marker is `status == "dry_run"`. External tracking starts before this early return in 2.1.1. Use `p.build()` for a graph-only check. A local execution can return a failed result without raising. Inspect `result.step_results[name].error` when an assertion fails.

For a versioned or scheduled workflow, start from `Pipeline(..., version=..., project_name=...)`, `freeze_pipeline` or `Pipeline.schedule` as appropriate. For a checkpointed run use the persisted run ID with `pipeline.rerun(run_id=..., from_step=...)` and verify which steps executed on the installed version. For model registration, promotion, serving and batch inference use the end-to-end project. For evaluation gates use the pipeline and CI evaluation examples. [Production serving](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples/production_serving) · [Evaluation examples](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples/evaluations) · [Discovery tests](https://github.com/UnicoLab/FlowyML/blob/01d9e02/tests/test_step_registry.py)
