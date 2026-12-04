# Dynamic composition and fan-out

Choose the point at which the shape of the work becomes known.

| What the caller knows | Pattern |
| --- | --- |
| The list of stages or parameter sets exists before the run | Build the steps in a Python factory and pass them to `Pipeline.from_steps`. Each node is visible to the parent planner. |
| A step produces a collection and each item needs the same transformation | Call a `@map_task` function with the collection inside a normal step. The parent sees one step. |
| Upstream data determines the number or identity of child steps | Call a `@dynamic` builder from a normal step, check its child result, then publish selected outputs to the parent. |
| A fixed child graph needs a parent value | Call the child from a normal step with a named parameter, as below. The composition API also exposes `parent.add_sub_pipeline(child, ..., input_mapping=..., output_mapping=...)`. Its wrapper uses a variadic signature, so verify input binding and the terminal payload on the selected executor. |

## A collection with one operation

```python
from flowyml import map_task, step

@map_task(concurrency=4, retries=1, min_success_ratio=1.0)
def squared_error(pair: tuple[float, float]) -> float:
    actual, predicted = pair
    return (actual - predicted) ** 2

@step(inputs=["pairs"], outputs=["squared_errors"], register=False)
def score_pairs(pairs: list[tuple[float, float]]) -> list[float]:
    return squared_error(pairs).results
```

Calling the map object dispatches to its thread pool and preserves input order. If partial success is acceptable, set the ratio explicitly and handle `.errors` by input index. Failed items occupy `None` slots. An empty input produces an empty result. Decide what an empty collection means before computing an average. Wrapping the call gives a regular pipeline step a concrete signature and exercises the map implementation through its public call path. [Map implementation and tests](https://github.com/UnicoLab/FlowyML/blob/01d9e02/tests/test_map_task.py)

## Steps generated from upstream results

Run the bundled `assets/sweep.py` with `python sweep.py`. It holds out the last observation, proposes feasible window widths from the observed series, creates one child step per width, then selects the smallest error. With the fixture it chooses width 2 and error 1.5.

Each child step comes from a factory that binds one width, sets a unique step name and output, and opts out of process-wide registration. Capturing the loop variable in a single closure would make every trial evaluate the final width. The child uses `LocalStack()` and runs inside the calling worker. To schedule each trial as a separate cloud job, expose the trials in the parent graph before submission when their identities are available.

In 2.1.1 `DynamicStep.__call__` runs the returned pipeline and exposes its `PipelineResult` in `.results`. Adding the dynamic wrapper directly to a local parent takes a path that calls the generated pipeline a second time and supplies the full upstream output map positionally. The bundled bridge step calls the wrapper once with explicit arguments, raises on child failure and returns ordinary values by key. Give the child its own context when it needs parent settings. [Dynamic wrapper](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/dynamic.py) · [Parent execution path](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/orchestrator.py)

For a fixed child, a step can likewise call `child.run(inputs={"number": original}, auto_start_ui=False)`, check `result.success` and return `result.outputs["doubled"]`. In this example the child's source function accepts `number` from the seeded inputs and declares `doubled` as its output. This makes the value crossing back to the parent explicit.
