# Docker and remote workers

## Build a worker that imports the pipeline

Copy `assets/training.py`, `assets/flowyml.yaml`, `assets/requirements.txt` and `assets/Dockerfile` into one directory. The starter pins FlowyML, puts the project on Python's import path, copies the application and runs the flat file by default. Add any custom plugin packages, model code and materializers the worker imports. Supply provider credentials via the runtime identity or secret mechanism.

```sh
docker build --platform linux/amd64 -t flowyml-training:smoke .
docker run --rm --platform linux/amd64 flowyml-training:smoke
```

The script should report `mae=8.5` and `n=2`. For a custom application, use the Python and dependency versions supported by the target stack. Include its lockfile or pinned requirements in the image.

## Exercise a process boundary

Run the producer and consumer in separate containers. Mount one temporary host directory and use the same run ID so the second worker has to reload the first worker's outputs.

```sh
artifact_dir=$(mktemp -d)
docker run --rm --platform linux/amd64 -v "$artifact_dir:/artifacts" \
  --entrypoint flowyml flowyml-training:smoke step-runner \
  --pipeline training:create_pipeline --run-id fixture --artifact-dir /artifacts \
  --steps load_observations,split_observations
docker run --rm --platform linux/amd64 -v "$artifact_dir:/artifacts" \
  --entrypoint flowyml flowyml-training:smoke step-runner \
  --pipeline training:create_pipeline --run-id fixture --artifact-dir /artifacts \
  --steps fit_baseline,evaluate_baseline
docker run --rm -i --platform linux/amd64 -v "$artifact_dir:/artifacts:ro" \
  --entrypoint python flowyml-training:smoke - <<'PY'
from flowyml.core.artifact_store import LocalArtifactStore
store = LocalArtifactStore("/artifacts", "fixture")
assert store.load("metrics").get_all_metrics() == {"mae": 8.5, "n": 2}
PY
```

The 2.1.1 step runner discovers the module, calls the factory and invokes each decorated function with the declared input keys as keyword arguments. It can read persisted upstream values from its run-scoped store. It bypasses the local executor's context injection, condition evaluation, cache and retry loop. For grouped jobs, transport variable settings as produced values, read worker settings in a source step, or supply intentional function defaults. Implement critical conditional or retry behavior at a layer the selected backend actually executes. For a multi-output worker return an ordered tuple. [Step runner](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/step_runner.py) · [Worker artifact store](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/artifact_store.py)

## Use FlowyML's image builder

From the application's build context, `flowyml docker inspect` reports dependency detection and `flowyml docker build --dry-run` prints the generated Dockerfile. For a local image, use `flowyml docker build --tag demand-worker:dev --platform linux/amd64`. The builder writes a `.dockerignore` to its build context. Use a staged directory when the project maintains a custom one. Inspect which application files and dependencies reach the image, then exercise the entry point you will actually submit.

For a provider build, `DockerConfig(build_context=".", dockerfile="Dockerfile", registry_uri=..., platform="linux/amd64")` lets the stack build and push the image. For an existing worker image, pass `DockerConfig(image=image_uri)`. Use a versioned registry tag or digest and a registry accessible to the compute identity. A GPU job also needs a compatible image and a provider accelerator request. [Image preparation](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/base.py) · [Image builder](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/core/image_builder.py)

## Submit to the selected backend

For a Vertex image run, first verify the hydrated stack and image as described above. When a provider submission is requested, the call can be made from outside the flat workflow file.

```python
import os
from flowyml import DockerConfig
from flowyml.plugins.stack_config import get_stack_manager
from training import create_pipeline

stack = get_stack_manager().get_stack("vertex-training").to_stack()
submitted = create_pipeline().run(
    stack=stack,
    docker_config=DockerConfig(
        image=os.environ["WORKER_IMAGE"], env_vars={"FLOWYML_STACK": "local"}
    ),
    pipeline_module="training:create_pipeline",
    auto_start_ui=False,
)
```

Vertex uses a per-group worker path when there are compatible groups and a pipeline module. Its single-job path uses the image's command. For the Azure ML whole-job path, package the project in `code`, provide the registered AML environment in the component config, and run with the Azure stack. Confirm the provider's submission command can locate the factory in that environment. Keep local worker execution inside the job to prevent recursive submission.

A returned `state == "submitted"` and `remote_job_id` identify an accepted job. When `submitted.submission_result.wait_for_completion` is supplied, use `submitted.submission_result.wait()` and check the provider's terminal status. When a callback is absent, observe the job with the orchestrator or provider client. Verify expected artifact URIs from a separate process. [Azure ML command jobs](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/azure.py) · [Vertex job paths](https://github.com/UnicoLab/FlowyML/blob/01d9e02/flowyml/stacks/gcp.py)
