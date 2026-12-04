"""Select a named compute pool while retaining FlowyML's Azure ML execution contract."""

from typing import Any

from flowyml.core.remote_orchestrator import RemoteOrchestrator
from flowyml.core.submission_result import SubmissionResult
from flowyml.stacks.components import DockerConfig, ResourceConfig


class AzurePoolOrchestrator(RemoteOrchestrator):
    def __init__(
        self,
        *,
        pool: str,
        compute_pools: dict[str, str],
        name: str = "azure_pool_orchestrator",
        **azure_config: Any,
    ):
        # Provider imports register built-ins. Delay this until entry-point discovery finishes.
        from flowyml.stacks.azure import AzureMLOrchestrator

        super().__init__(name)
        if not compute_pools.get(pool):
            raise ValueError(f"No Azure ML compute target configured for pool {pool!r}")
        self.pool = pool
        self.compute_pools = dict(compute_pools)
        self.provider = AzureMLOrchestrator(name=name, compute=compute_pools[pool], **azure_config)

    @property
    def compute(self) -> str:
        return self.compute_pools[self.pool]

    def validate(self) -> bool:
        return self.provider.validate()

    def run_pipeline(
        self,
        pipeline: Any,
        run_id: str,
        resources: ResourceConfig | None = None,
        docker_config: DockerConfig | None = None,
        inputs: dict | None = None,
        context: dict | None = None,
        **kwargs: Any,
    ) -> SubmissionResult:
        return self.provider.run_pipeline(
            pipeline=pipeline,
            run_id=run_id,
            resources=resources,
            docker_config=docker_config,
            inputs=inputs,
            context=context,
            **kwargs,
        )

    def get_run_status(self, job_id: str) -> str:
        return self.provider.get_run_status(job_id)

    def to_dict(self) -> dict:
        config = self.provider.to_dict()
        config.pop("compute", None)
        config.update(
            type="azure_pool_orchestrator",
            pool=self.pool,
            compute_pools=self.compute_pools,
            environment=self.provider.environment,
            experiment_name=self.provider.experiment_name,
            code=self.provider.code,
        )
        return config
