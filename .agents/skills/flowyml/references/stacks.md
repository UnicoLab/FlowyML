# Select and verify a stack

Choose the configuration loader that owns the setting. Named component stacks live under `stacks.<name>`. Native tracking and storage plugins consumed by `get_tracker()` and `get_artifact_store()` live under `plugins`. An enterprise project maps environments to separate versioned stack documents. The keys below are for FlowyML 2.1.1.

## Named component stacks

Start from the bundled local `flowyml.yaml`. Add the desired mapping under its existing `stacks:` key, alongside `local`. The plugin config loader expands `${VAR}` and `${VAR:-default}`. Supply the variables used by the selected provider in the process that loads the file.

**Azure ML training with Blob storage and ACR**

```yaml
azure-training:
  orchestrator:
    type: azure_ml
    subscription_id: ${AZURE_SUBSCRIPTION_ID}
    resource_group: ${AZURE_RESOURCE_GROUP}
    workspace_name: ${AZUREML_WORKSPACE}
    compute: ${AZUREML_COMPUTE}
    environment: ${AZUREML_ENVIRONMENT}
    code: .
  artifact_store:
    type: azure_blob
    account_url: ${AZURE_STORAGE_ACCOUNT_URL}
    container_name: ${AZURE_STORAGE_CONTAINER}
  container_registry:
    type: acr
    registry_name: ${ACR_NAME}
```

The Azure orchestrator submits an Azure ML command job. Use an existing compute target and a versioned AML environment reference such as `azureml:flowyml-training:3` whose environment contains FlowyML and the project's dependencies. The worker's code directory needs an importable pipeline with the same name as the CLI stem for the default whole-job command. The implementation uses `DefaultAzureCredential`. Include `azure-ai-ml`, `azure-identity` and, for Blob storage, `azure-storage-blob` in the environment where those clients run. [Azure component constructors and submission](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/azure.py)

**Vertex AI training with GCS and Artifact Registry**

```yaml
vertex-training:
  orchestrator:
    type: vertex_ai
    project_id: ${GCP_PROJECT}
    region: ${GCP_REGION}
    staging_bucket: gs://${GCS_BUCKET}
    service_account: ${VERTEX_SERVICE_ACCOUNT}
  artifact_store:
    type: gcs
    project_id: ${GCP_PROJECT}
    bucket_name: ${GCS_BUCKET}
    prefix: training
  container_registry:
    type: gcr
    project_id: ${GCP_PROJECT}
    region: ${GCP_REGION}
    repository: ${ARTIFACT_REPOSITORY}
    use_artifact_registry: true
```

Install the project's compatible `flowyml[gcp]` extra in the submitting environment. Use Google Application Default Credentials there and the configured worker identity for reads and writes in GCS and image pulls. For grouped Vertex execution, supply the top-level `pipeline_module: training:create_pipeline`, compatible execution groups and a worker image. The cloud guide's Docker example is best read alongside the current worker entry point. [Vertex implementation](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/gcp.py) · [GCP examples](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples/gcp_stack)

Select a named stack via `active_stack`, `FLOWYML_STACK` or an explicit runtime stack. For a provider run, hydrate and inspect it first. Component lookup can fall back to local objects after an unknown type or bad constructor arguments. Also check provider fields because a class can sometimes be instantiated with defaults.

```python
from flowyml.plugins.stack_config import get_stack_manager
from flowyml.stacks.gcp import GCRContainerRegistry, GCSArtifactStore, VertexAIOrchestrator

cfg = get_stack_manager().get_stack("vertex-training")
assert cfg is not None, "vertex-training is missing from flowyml.yaml"
stack = cfg.to_stack()
assert isinstance(stack.orchestrator, VertexAIOrchestrator)
assert isinstance(stack.artifact_store, GCSArtifactStore)
assert isinstance(stack.container_registry, GCRContainerRegistry)
assert stack.orchestrator.project_id and "${" not in stack.orchestrator.project_id
```

Pass this object as `stack=stack` to `Pipeline` or `pipeline.run` when the selected components must stay fixed. For routing rules, align the plugin stack selection with this object, for example by setting `FLOWYML_STACK=vertex-training` before launch. The tracker section used by the native plugin loader remains top-level. [Stack hydration](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/plugins/stack_config.py)

## Governed environments

For an enterprise project, use this schema for `flowyml.yaml`. Run from the project directory so the resolver discovers the adjacent `stacks/` directory.

```yaml
project:
  name: demand
  owner: ml-platform
defaults:
  stack: local_dev
  environment: dev
environments:
  dev:
    stack: local_dev
  prod:
    stack: aml_cpu
```

Store each definition in its own file. This is a complete `stacks/local_dev.yaml`.

```yaml
apiVersion: flowyml.io/v1
kind: Stack
metadata: {name: local_dev, version: "1.0.0"}
spec:
  backend: local
```

For `stacks/aml_cpu.yaml`, give it the matching metadata name and use `spec.backend: azureml`. The example definitions show `runtime.pythonVersion`, `runtime.baseImage`, `compute.size`, `storage.artifactStore`, `secrets` and `policies`. The component key `azure_ml` and enterprise backend value `azureml` belong to different schemas. Compare the hydrated provider's actual workspace, compute, credentials and execution image with the project settings before submission.

`StackResolver().resolve(env="dev")` reads the mapping. Resolution tries an explicit stack, environment variables, the project's selected environment and its default. Use `definition = StackDefinition.from_yaml("stacks/local_dev.yaml")` to validate a single definition. Additional registry source URIs belong under `registry.sources` in the project config.

Use `flowyml stack-gov inspect local_dev`, `flowyml stack-gov lock --stack local_dev` and `flowyml stack-gov verify` to inspect, record and list the lock state. To detect a change to the actual definition, compare it with the stored digest using `StackLockManager().verify_stack("local_dev", definition).status == "verified"` from `flowyml.stacks.enterprise.lock`. Run the policy check with `flowyml policy check --env dev --project demand` and inspect the individual rule outcomes. [Enterprise definitions](https://github.com/UnicoLab/FlowyML/tree/01d9e02/examples/enterprise_stack_registry/stacks) · [Project schema](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/enterprise/project_config.py) · [Resolution](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/enterprise/resolver.py)
