# Artifacts, lineage and persistence

Give each output three names only when the application needs all three. The **edge key** (`train_data`) connects steps. The **asset name and version** (`daily_demand`, `v1`) identify the dataset or model to a human. The **storage key or URI** identifies the serialized payload. Keep the first two stable across runs and include the run ID or a version in storage paths that retain history.

## Rich assets for training and evaluation

Use the public imports from `flowyml` for the asset-centric examples.

| Output | Construction | What to keep |
| --- | --- | --- |
| Raw or derived data | `Dataset.create(name="clean", data=frame, parent=raw)` | Data or schema, version and source identity. The next step reads `.data`. |
| Fitted model | `Model.create(name="forecast", data=estimator, parent=train_data)` | Fitted object and training lineage. `trained_on=train_data` is also available for model-specific training relationships. Use `parent=` when serialized parent IDs matter. |
| Evaluation | `Metrics.create(name="validation", parent=model, metrics={"mae": mae})` | Numeric values under stable keys. Read with `.get_metric("mae")` or `.get_all_metrics()`. |
| Other domain output | `Artifact(name="schema", artifact_type="json", data=schema, parent=dataset)` | A typed description and any stable location. Use `FeatureSet`, `Prompt`, `Checkpoint` or `Report` when their specific behavior is needed. |

Use `tags` for short searchable labels and `properties` for descriptive metadata. Assert an actual relationship, e.g. `assert raw.asset_id in clean.metadata.parent_ids`. For cataloged values, `ArtifactCatalog.register(..., parent_ids=[...], source_run_id=..., uri=...)` returns a **catalog entry ID**. Use IDs returned by the catalog for its parent links and query `get_lineage(entry_id)`. A run record or catalog entry can exist independently of a retrievable payload. [Asset factories](https://github.com/UnicoLab/FlowyML/tree/01d9e02/flowyml/assets) · [Catalog API](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/storage/catalog/manager.py)

When the deliverable is a registered model version, consume the fitted asset and the evaluation in a registration step. For the built-in registry, call `ModelRegistry().register(model=model.data, name=model.name, version=version, framework=model.framework, metrics=metrics.get_all_metrics())`. The registry rejects an existing name/version pair. For a retried registration, look up the existing version and compare its provenance before reusing it. The serving example uses registered candidates as inputs to a separate promotion and deployment operation. [Model registry](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/registry/model_registry.py) · [Train, register and serve](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples/production_serving)

## Choose the storage path the executor actually uses

- **Local pipeline.** The orchestrator propagates values on their declared edges and can materialize each key below the stack artifact root at `<run_id>/<step_name>/<output_key>`. The storage-layer `LocalArtifactStore.materialize` uses `<project>/<date>/<run_id>/data/<step>/<name>/`. Prefer the returned URI to a reconstructed path. For explicit persistence through a stack store, its call order is `store.save(value, key)`, then `store.load(key)`. Define the codec if a cloud store returns bytes.
- **Worker handoff.** The per-group `StepRunner` uses its own run-scoped artifact store and persists each declared output. A tuple can carry multiple named outputs. Keep cross-worker payloads serializable and importable in a fresh process. For large external datasets, pass a versioned URI and schema and open them in the consumer.
- **Remote logging.** The local executor's materialization path checks the returned rich asset's `.upload` flag. Several specialized factories consume extra keyword arguments internally. For opt-in upload, set `asset.upload = True` on the constructed rich asset and verify the backend URI. A tuple or dict has its own materialization behavior.
- **Custom formats.** Inspect the caller to choose its materializer registry. `flowyml.core.materializers` uses a `Materializer` with `ASSOCIATED_TYPES`, `save(data, path)` and `load(path)`. The storage registry in `flowyml.storage.materializers.base` uses `BaseMaterializer` with `supported_types()`. Register the codec in every process that reads or writes it and round-trip one real payload. [Local orchestration](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/orchestrator.py) · [Storage implementation](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/storage/artifacts.py)

## Type-based plugin routing

In 2.1.1 the local executor's `should_route` checks the **returned object** against `flowyml.core.types`. For a routing workflow return one of those wrappers directly. A rich `flowyml.Model.create(...)` belongs to the lineage API above. A tuple of routed objects is also a tuple at this inspection point.

```python
from flowyml import step
from flowyml.core.types import Dataset as RoutedDataset

@step(inputs=["rows"], outputs=["snapshot"], cache=False)
def export_rows(rows: list) -> RoutedDataset:
    return RoutedDataset(name="daily_snapshot", data=rows)
```

In this example the stack supplies the routing rule and the top-level plugin supplies the native store used by the router. Merge these keys into the project's `flowyml.yaml`.

```yaml
active_stack: reporting
stacks:
  reporting:
    orchestrator: {type: local}
    artifact_routing:
      Dataset:
        store: gcs
        path: "{run_id}/{step_name}/{artifact_name}"
plugins:
  artifact_store:
    type: gcs
    bucket: ${GCS_BUCKET}
    project: ${GCP_PROJECT}
    prefix: snapshots/
```

The rule lookup uses the active plugin stack. The 2.1.1 store writer resolves `plugins.artifact_store` even when given a named store in a rule. The `artifact_name` template argument here is the lowercased wrapper type. For different destinations per type, verify each actual URI or dispatch explicitly to the desired stores. For `Model.register` and `Metrics.log_to_tracker` routing rules, verify the registry version or tracker record too. A successful pipeline can still have a failed external write. [Routing implementation](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/routing.py) · [Executor dispatch](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/executor.py)
