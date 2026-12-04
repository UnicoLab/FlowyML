"""Azure Stack Components and Preset Stack."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from flowyml.stacks.base import Stack
from flowyml.stacks.components import ArtifactStore, ContainerRegistry, DockerConfig, ResourceConfig
from flowyml.core.remote_orchestrator import RemoteOrchestrator
from flowyml.stacks.plugins import register_component
from flowyml.storage.metadata import SQLiteMetadataStore
from flowyml.core.submission_result import SubmissionResult


@register_component(name="azure_blob")
class AzureBlobArtifactStore(ArtifactStore):
    """Artifact store backed by Azure Blob Storage."""

    def __init__(
        self,
        name: str = "azure_blob",
        account_url: str | None = None,
        container_name: str | None = None,
        credential: Any | None = None,
    ):
        super().__init__(name)
        self.account_url = account_url
        self.container_name = container_name
        self.credential = credential

    def _client(self):
        from azure.storage.blob import BlobServiceClient

        credential = self.credential
        if credential is None:
            from azure.identity import DefaultAzureCredential

            credential = DefaultAzureCredential(exclude_shared_token_cache_credential=True)

        return BlobServiceClient(account_url=self.account_url, credential=credential)

    def validate(self) -> bool:
        if not self.account_url or not self.container_name:
            raise ValueError(
                "account_url and container_name are required for AzureBlobArtifactStore",
            )
        try:
            client = self._client()
            container_client = client.get_container_client(self.container_name)
            container_client.get_container_properties()
        except Exception as exc:
            raise ValueError(f"Unable to access container '{self.container_name}': {exc}") from exc
        return True

    def save(self, artifact: Any, path: str) -> str:
        blob_name = path.lstrip("/")
        client = self._client().get_container_client(self.container_name)
        if isinstance(artifact, (str, Path)) and Path(artifact).exists():
            with open(Path(artifact), "rb") as f:
                client.upload_blob(name=blob_name, data=f, overwrite=True)
        else:
            data = artifact if isinstance(artifact, bytes) else str(artifact).encode()
            client.upload_blob(name=blob_name, data=data, overwrite=True)
        return f"{self.account_url}/{self.container_name}/{blob_name}"

    def load(self, path: str) -> bytes:
        blob_name = path.lstrip("/")
        client = self._client().get_blob_client(self.container_name, blob_name)
        downloader = client.download_blob()
        return downloader.readall()

    def exists(self, path: str) -> bool:
        blob_name = path.lstrip("/")
        client = self._client().get_blob_client(self.container_name, blob_name)
        return client.exists()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": "azure_blob",
            "account_url": self.account_url,
            "container_name": self.container_name,
        }


@register_component(name="acr")
class ACRContainerRegistry(ContainerRegistry):
    """Azure Container Registry integration."""

    def __init__(
        self,
        name: str = "acr",
        registry_name: str | None = None,
        login_server: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ):
        super().__init__(name)
        self.registry_name = registry_name
        self.login_server = login_server or (f"{registry_name}.azurecr.io" if registry_name else None)
        self.username = username
        self.password = password

    def validate(self) -> bool:
        if not self.registry_name and not self.login_server:
            raise ValueError("registry_name or login_server is required for ACRContainerRegistry")
        return True

    def _login(self) -> None:
        if self.username and self.password:
            subprocess.run(
                ["docker", "login", self.login_server, "-u", self.username, "-p", self.password],
                check=True,
            )
        else:
            subprocess.run(["az", "acr", "login", "--name", self.registry_name], check=True)

    def push_image(self, image_name: str, tag: str = "latest") -> str:
        full_uri = self.get_image_uri(image_name, tag)
        self._login()
        subprocess.run(["docker", "tag", f"{image_name}:{tag}", full_uri], check=True)
        subprocess.run(["docker", "push", full_uri], check=True)
        return full_uri

    def pull_image(self, image_name: str, tag: str = "latest") -> None:
        full_uri = self.get_image_uri(image_name, tag)
        self._login()
        subprocess.run(["docker", "pull", full_uri], check=True)

    def get_image_uri(self, image_name: str, tag: str = "latest") -> str:
        return f"{self.login_server}/{image_name}:{tag}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": "acr",
            "login_server": self.login_server,
            "registry_name": self.registry_name,
        }


@register_component(name="azure_ml")
class AzureMLOrchestrator(RemoteOrchestrator):
    """Submit pipeline runs to Azure ML managed compute."""

    def __init__(
        self,
        name: str = "azure_ml",
        subscription_id: str | None = None,
        resource_group: str | None = None,
        workspace_name: str | None = None,
        compute: str | None = None,
        experiment_name: str = "flowyml",
        environment: str | None = None,
        code: str = ".",
        credential: Any | None = None,
        pipeline_module: str | None = None,
        datastore: str | None = None,
        image: str | None = None,
        *,
        ml_client: Any | None = None,
    ):
        super().__init__(name)
        self.subscription_id = (
            subscription_id or getattr(ml_client, "subscription_id", None) or os.getenv("AZURE_SUBSCRIPTION_ID")
        )
        self.resource_group = (
            resource_group or getattr(ml_client, "resource_group_name", None) or os.getenv("AZURE_RESOURCE_GROUP")
        )
        self.workspace_name = (
            workspace_name
            or getattr(ml_client, "workspace_name", None)
            or os.getenv("AZUREML_WORKSPACE")
            or os.getenv("AZURE_WORKSPACE")
        )
        self.compute = compute or os.getenv("AZUREML_COMPUTE")
        self.experiment_name = experiment_name
        # Azure ML environment reference (e.g. "AzureML-sklearn-1.0-ubuntu20.04-py38-cpu@latest"
        # or a custom registered environment). Used when no docker image is provided.
        self.environment = environment or os.getenv("AZUREML_ENVIRONMENT")
        self.image = image
        self.datastore = datastore
        self.pipeline_module = pipeline_module
        self.code = code
        self.credential = credential
        self._ml_client = ml_client

    def _client(self):
        if self._ml_client is not None:
            return self._ml_client
        from azure.ai.ml import MLClient
        from azure.identity import DefaultAzureCredential

        credential = self.credential or DefaultAzureCredential(
            exclude_shared_token_cache_credential=True,
        )
        self._ml_client = MLClient(
            credential,
            subscription_id=self.subscription_id,
            resource_group_name=self.resource_group,
            workspace_name=self.workspace_name,
        )
        return self._ml_client

    def validate(self) -> bool:
        if not all([self.subscription_id, self.resource_group, self.workspace_name, self.compute]):
            raise ValueError(
                "subscription_id, resource_group, workspace_name, and compute are required for AzureMLOrchestrator",
            )
        return True

    def run_pipeline(
        self,
        pipeline: Any,
        run_id: str,
        resources: ResourceConfig | None = None,
        docker_config: DockerConfig | None = None,
        inputs: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        **kwargs,
    ) -> SubmissionResult:
        """Submit the FlowyML DAG as an Azure ML pipeline with mounted inter-job outputs."""
        from azure.ai.ml import Input
        from azure.ai.ml.entities import Environment, PipelineJob, PipelineJobSettings

        from flowyml.core.artifact_store import LocalArtifactStore
        from flowyml.utils.config import get_config

        self.validate()
        environment = self.environment
        if docker_config and docker_config.image:
            environment = Environment(image=docker_config.image)
        elif not environment and self.image:
            environment = Environment(image=self.image)
        if not environment:
            raise ValueError("Configure an Azure ML environment or supply a docker image containing FlowyML.")

        module = (
            kwargs.get("pipeline_module")
            or self.pipeline_module
            or getattr(pipeline, "_source_module", None)
            or get_config().pipeline_module
        )
        if not module:
            for candidate in (f"pipelines/{pipeline.name}", pipeline.name, f"pipelines/{pipeline.name}_pipeline"):
                if (Path(self.code) / f"{candidate}.py").is_file():
                    module = candidate.replace("/", ".")
                    break
        if not module:
            raise ValueError("Set pipeline_module to 'module:factory' or 'module:pipeline' in the uploaded code.")
        if not pipeline._built:
            pipeline.build()

        environment_variables = {
            **(docker_config.env_vars if docker_config else {}),
            "FLOWYML_STACK": getattr(getattr(pipeline, "stack", None), "name", "local"),
            "FLOWYML_PLATFORM": "azure_ml",
            # Named Azure outputs are the worker's artifact store, even with a multi-cloud image.
            "FLOWYML_STAGING_BUCKET": "",
            "FLOWYML_CONTEXT": "",
            "FLOWYML_PIPELINE_MODULE": module,
            "FLOWYML_RUN_ID": run_id,
            "PYTHONUNBUFFERED": "1",
        }
        parameters = {**pipeline.context.to_dict(), **(context or {})}
        ml_client = self._client()
        # Azure uploads local pipeline inputs during create_or_update. Keep them alive until it returns.
        with tempfile.TemporaryDirectory() as input_dir:
            job_inputs = {}
            if inputs or parameters:
                initial = LocalArtifactStore(input_dir, run_id)
                for name, value in (inputs or {}).items():
                    initial.save(name, value)
                if parameters:
                    # Keep typed context outside the job definition and the user's artifact namespace.
                    LocalArtifactStore(Path(input_dir) / "flowyml-context", run_id).save("parameters", parameters)
                job_inputs["initial"] = Input(type="uri_folder", path=input_dir)
            jobs, node_steps = self._build_jobs(pipeline, environment, environment_variables, bool(job_inputs))
            job = PipelineJob(
                display_name=kwargs.get("job_name") or f"{pipeline.name}-{run_id[:8]}",
                experiment_name=self.experiment_name,
                tags={"flowyml_run_id": run_id},
                inputs=job_inputs,
                jobs=jobs,
                settings=PipelineJobSettings(
                    default_compute=self.compute,
                    default_datastore=self.datastore,
                    force_rerun=True,
                ),
            )
            submitted = ml_client.jobs.create_or_update(job)

        def wait_for_completion() -> None:
            ml_client.jobs.stream(submitted.name)
            state = ml_client.jobs.get(submitted.name).status
            if state != "Completed":
                raise RuntimeError(f"Azure ML job {submitted.name} ended with status {state}")

        return SubmissionResult(
            job_id=submitted.name,
            wait_for_completion=wait_for_completion,
            poll_status=lambda: ml_client.jobs.get(submitted.name).status,
            metadata={
                "platform": "azure_ml",
                "mode": "azureml_pipeline",
                "subscription_id": self.subscription_id,
                "resource_group": self.resource_group,
                "workspace_name": self.workspace_name,
                "compute": self.compute,
                "environment": environment if isinstance(environment, str) else environment.image,
                "dashboard_url": submitted.studio_url,
                "azureml_nodes": node_steps,
                "azureml_worker_manifest": 1,
            },
        )

    def _build_jobs(self, pipeline, environment, env_vars, has_inputs):
        from azure.ai.ml import Input, Output, command

        from flowyml.core.step_grouping import StepGroup, get_execution_units

        # Branch selection and dynamic expansion need the live FlowyML execution context.
        # Keep them together on one Azure worker and let the existing interpreter run them.
        runtime_graph = bool(pipeline.control_flows) or any(
            step.condition or getattr(step, "_is_dynamic", False) or getattr(step, "_is_sub_pipeline", False)
            for step in pipeline.steps
        )
        if runtime_graph:
            units = [(pipeline.name, [node.name for node in pipeline.dag.topological_sort()])]
            env_vars = {**env_vars, "FLOWYML_WORKER_MODE": "pipeline", "FLOWYML_STACK": "local"}
        else:
            units = [
                (unit.group_name, unit.execution_order) if isinstance(unit, StepGroup) else (unit.name, [unit.name])
                for unit in get_execution_units(pipeline.dag, pipeline.steps)
            ]
            env_vars = {**env_vars, "FLOWYML_WORKER_MODE": "steps"}

        jobs = {}
        node_steps = {}
        producers = {}
        for index, (label, names) in enumerate(units):
            key = f"unit_{index}"
            dependencies = {dep for name in names for dep in pipeline.dag.get_dependencies(name)} - set(names)
            bindings = {producers[dep]: jobs[producers[dep]].outputs.artifacts for dep in sorted(dependencies)}
            if has_inputs:
                bindings["initial"] = "${{parent.inputs.initial}}"

            runner = 'python -m flowyml.cli.main step-runner --artifact-dir "${{outputs.artifacts}}"'
            for port in bindings:
                runner += ' --input-dir "${{inputs.' + port + '}}"'
            component = command(
                code=self.code,
                command=runner,
                environment=environment,
                environment_variables={
                    **env_vars,
                    "FLOWYML_STEP_NAMES": ",".join(names),
                    "FLOWYML_EXECUTION_GROUP": label,
                },
                inputs={port: Input(type="uri_folder") for port in bindings},
                outputs={"artifacts": Output(type="uri_folder")},
            )
            node = component(**bindings)
            node.name = key
            node.display_name = label
            node.tags = {"flowyml_node": key}
            jobs[key] = node
            node_steps[key] = names
            producers.update(dict.fromkeys(names, key))
        return jobs, node_steps

    def get_run_status(self, run_id: str) -> str:
        client = self._client()
        job = client.jobs.get(run_id.rsplit("/", 1)[-1])
        return job.status

    def stop_run(self, job_id: str, graceful: bool = True) -> None:
        self._client().jobs.begin_cancel(job_id.rsplit("/", 1)[-1])

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": "azure_ml",
            "environment": self.environment,
            "image": self.image,
            "datastore": self.datastore,
            "experiment_name": self.experiment_name,
            "pipeline_module": self.pipeline_module,
            "code": self.code,
            "subscription_id": self.subscription_id,
            "resource_group": self.resource_group,
            "workspace_name": self.workspace_name,
            "compute": self.compute,
        }


class AzureMLStack(Stack):
    """Managed Azure ML stack built from AzureML orchestrator, Blob storage, and ACR."""

    def __init__(
        self,
        name: str = "azure",
        subscription_id: str | None = None,
        resource_group: str | None = None,
        workspace_name: str | None = None,
        compute: str | None = None,
        environment: str | None = None,
        account_url: str | None = None,
        container_name: str | None = None,
        registry_name: str | None = None,
        login_server: str | None = None,
        metadata_store: Any | None = None,
        pipeline_module: str | None = None,
        code: str = ".",
        datastore: str | None = None,
        image: str | None = None,
    ):
        orchestrator = AzureMLOrchestrator(
            subscription_id=subscription_id,
            resource_group=resource_group,
            workspace_name=workspace_name,
            compute=compute,
            environment=environment,
            pipeline_module=pipeline_module,
            code=code,
            datastore=datastore,
            image=image,
        )
        artifact_store = AzureBlobArtifactStore(
            account_url=account_url,
            container_name=container_name,
        )
        container_registry = ACRContainerRegistry(
            registry_name=registry_name,
            login_server=login_server,
        )

        if metadata_store is None:
            metadata_store = SQLiteMetadataStore()

        super().__init__(
            name=name,
            executor=None,
            artifact_store=artifact_store,
            metadata_store=metadata_store,
            container_registry=container_registry,
            orchestrator=orchestrator,
        )

        self.subscription_id = subscription_id
        self.workspace_name = workspace_name

    def validate(self) -> bool:
        self.orchestrator.validate()
        self.artifact_store.validate()
        self.container_registry.validate()
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": "azure",
            "subscription_id": self.subscription_id,
            "workspace_name": self.workspace_name,
            "orchestrator": self.orchestrator.to_dict(),
            "artifact_store": self.artifact_store.to_dict(),
            "container_registry": self.container_registry.to_dict(),
        }
