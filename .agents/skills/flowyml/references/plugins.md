# Trackers and provider plugins

## Send a run and a file to MLflow

Install `mlflow` alongside FlowyML in the process running the pipeline. Add this top-level section to the bundled local `flowyml.yaml`. The default creates a SQLite tracking database in the working directory. Set `MLFLOW_TRACKING_URI` to an existing server URI to use the same pipeline there.

```yaml
plugins:
  experiment_tracker:
    type: mlflow
    tracking_uri: ${MLFLOW_TRACKING_URI:-sqlite:///mlflow.db}
```

In 2.1.1 the pipeline integration calls `flowyml.plugins.config.get_tracker()`, which reads `plugins.experiment_tracker`. A tracker declared only inside a named stack is recorded by the stack loader but misses this lookup. The integration opens an MLflow run under the **pipeline name**, adds the `flowyml.run_id` tag, logs context parameters and forwards numeric values from rich `Metrics` outputs. Keep `enable_experiment_tracking` enabled. Run the tracking test in a fresh process after changing configuration because tracker resolution is cached.

To keep a file in that same run, add the following step to `training.py` and append it to the factory's step list after `evaluate_baseline`. The MLflow artifact destination is relative to the run. Returning its run URI also gives downstream steps a portable reference.

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from flowyml import Metrics, step
from flowyml.plugins.config import get_tracker

@step(inputs=["metrics"], outputs=["report_uri"], cache=False)
def publish_report(metrics: Metrics) -> str:
    tracker = get_tracker()
    run_id = tracker.get_run_id() if tracker else None
    if not run_id:
        raise RuntimeError("publish_report requires an active MLflow tracking run")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "holdout.json"
        path.write_text(json.dumps(metrics.get_all_metrics()), encoding="utf-8")
        tracker.log_artifact(str(path), artifact_path="reports")
    return f"runs:/{run_id}/reports/holdout.json"
```

Verify the external write after `.run()` returns. This checks both stores' run IDs, the terminal metric and the file contents. For a remote server, use its configured tracking URI for the client and make its artifact destination readable by that client.

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from mlflow import MlflowClient
from flowyml.plugins.config import get_tracker
from training import create_pipeline

result = create_pipeline().run(auto_start_ui=False)
assert result.success, result.summary()
client = MlflowClient(tracking_uri=get_tracker().get_tracking_uri())
mlflow_id = result.outputs["report_uri"].split("/")[1]
run = client.get_run(mlflow_id)
assert run.info.status == "FINISHED"
assert run.data.tags["flowyml.run_id"] == result.run_id
assert run.data.metrics["mae"] == result.outputs["metrics"].get_metric("mae")
with TemporaryDirectory() as directory:
    saved = client.download_artifacts(mlflow_id, "reports/holdout.json", directory)
    assert json.loads(Path(saved).read_text()) == result.outputs["metrics"].get_all_metrics()
```

For model versioning, configure the separate stack role `model_registry: {type: mlflow_registry, registry_uri: ...}` and verify the resulting version. For pipeline file exchange, choose a stack artifact store or publish an explicit file and URI as above. With per-group workers each process has its own tracker state. Pass a tracking run identifier and implement its lifecycle explicitly if workers must append to a shared run. [MLflow tracker](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/plugins/trackers/mlflow.py) · [Pipeline tracking hooks](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/plugins/integration.py) · [Azure plus MLflow registry example](https://github.com/UnicoLab/FlowyML/blob/01d9e02/examples/production_serving/flowyml.yaml)

## Extend a stack component

For a new orchestrator, artifact store or container registry under `stacks.<name>`, extend its runtime base or an existing provider implementation. The bundled `assets/azure-pool/` is a complete installable package. Its `AzurePoolOrchestrator` takes a logical pool, resolves it to an Azure ML compute name and delegates submission, status and waiting to `AzureMLOrchestrator`.

Install the package in the submitting environment with `python -m pip install ./azure-pool` from the directory containing the copied package. Also install it in workers that rebuild that stack. Package discovery reads the `flowyml.stack_components` entry-point group. In 2.1.1 it registers the loaded class using its snake-case class name. Match the YAML type, entry-point label and derived name. For application-local registration instead, import the module containing `@register_component(name="...")` from `flowyml.stacks.plugins` before hydrating the stack.

Replace the Azure stack's `orchestrator` mapping with this one. It inherits the same workspace configuration and authentication.

```yaml
orchestrator:
  type: azure_pool_orchestrator
  subscription_id: ${AZURE_SUBSCRIPTION_ID}
  resource_group: ${AZURE_RESOURCE_GROUP}
  workspace_name: ${AZUREML_WORKSPACE}
  environment: ${AZUREML_ENVIRONMENT}
  pool: batch
  compute_pools:
    batch: cpu-cluster
    training: gpu-cluster
```

Verify in a **fresh interpreter** that `get_component_registry().get_component("azure_pool_orchestrator")` resolves, that the hydrated orchestrator is an `AzurePoolOrchestrator`, and that its `.compute` is `"cpu-cluster"`. Hydrate the built-in Azure stack in the same process too. In 2.1.1 provider modules register components on import. The example imports its provider during construction so entry-point discovery finishes before those registrations fire. For GCP, the same pattern can delegate to `flowyml.stacks.gcp.VertexAIOrchestrator` or `GCSArtifactStore`.

For a new remote backend, implement the `run_pipeline(pipeline, run_id, resources=None, docker_config=None, inputs=None, context=None, **kwargs)` contract and return `SubmissionResult(job_id=..., wait_for_completion=...)`. Derive job dependencies from the DAG. Verify submission arguments, persisted outputs and final status using a provider client double before a live run. [Component discovery](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/plugins.py) · [Component interfaces](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/components.py) · [Repository packaging examples](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples/custom_components)

## Extend a native plugin

A top-level `plugins.<role>` entry resolves through the native plugin catalog. For example, put the following in an importable `team_tracking.py` and import it during application startup before the first tracker lookup. Use `type: team_mlflow` and add a `team` setting under `plugins.experiment_tracker`.

```python
from flowyml.plugins.base import PluginType
from flowyml.plugins.registry import PluginInfo, register_plugin
from flowyml.plugins.trackers.mlflow import MLflowTracker

class TeamMLflowTracker(MLflowTracker):
    def __init__(self, team: str, **config):
        super().__init__(**config)
        self.team = team

    def start_run(self, run_name, experiment_name=None, tags=None):
        run_tags = {**(tags or {}), "team": self.team}
        return super().start_run(run_name, experiment_name, run_tags)

register_plugin(PluginInfo(
    name="team_mlflow",
    description="MLflow tracking with team attribution",
    plugin_type=PluginType.EXPERIMENT_TRACKER,
    packages=["mlflow>=2.0"],
    wrapper_path="team_tracking:TeamMLflowTracker",
))
```

For a new tracker implement `start_run`, `end_run`, `log_params` and `log_metrics` on `ExperimentTracker`, plus `log_artifact` if storing files. A native `ArtifactStorePlugin` implements `save(artifact, path)`, `load(path)` and `exists(path)`. Keep SDK initialization lazy and return URIs that can be read from a new client. Verify discovery, configuration substitution and a value written through the public plugin accessor. [Catalog loader](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/plugins/manager.py) · [Native plugin interfaces](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/plugins/base.py)
