"""FlowyML local pipelines and optional tracking and orchestration SDK."""

from importlib import import_module
from importlib.util import find_spec

__version__ = "2.3.0"
__author__ = "flowyml Team"

# This namespace declaration also lets static API tools discover the SDK in another source root.
__path__ = __import__("pkgutil").extend_path(__path__, __name__)

_SDK_EXPORTS = [
    # Core
    "Context",
    "context",
    "step",
    "Step",
    "StepRegistry",
    "get_registered_steps",
    "clear_step_registry",
    "Pipeline",
    "Executor",
    "LocalExecutor",
    "CacheStrategy",
    # Conditional & Control Flow
    "Condition",
    "ConditionalBranch",
    "Switch",
    "If",
    "when",
    "unless",
    # Parallel Execution
    "ParallelExecutor",
    "DataParallelExecutor",
    "BatchExecutor",
    "parallel_map",
    # Error Handling
    "CircuitBreaker",
    "ExponentialBackoff",
    "RetryConfig",
    "FallbackHandler",
    "retry",
    "on_failure",
    # Assets
    "Asset",
    "Dataset",
    "Model",
    "Metrics",
    "Artifact",
    "FeatureSet",
    "Report",
    "Prompt",
    "Checkpoint",
    "AssetRegistry",
    # Stacks
    "Stack",
    "LocalStack",
    "ResourceConfig",
    "DockerConfig",
    "use_stack",
    # Enterprise Stacks (when available)
    "StackDefinition",
    "EnterpriseStackRegistry",
    "PolicyEngine",
    "StackResolver",
    # Docker Image Builder (when available)
    "DockerImageBuilder",
    "ImagePolicy",
    "ImagePolicyValidator",
    "DockerHubContainerRegistry",
    # Tracking
    "Experiment",
    "Run",
    "AutoTracker",
    "sync_run",
    "RunSyncError",
    # Registry
    "ModelRegistry",
    "ModelVersion",
    "ModelStage",
    # Storage
    "ArtifactStore",
    "LocalArtifactStore",
    "MetadataStore",
    "SQLiteMetadataStore",
    "materializer_registry",
    "Materializer",
    "core_materializer_registry",
    # Monitoring & Integrations
    "trace_llm",
    "tracer",
    "detect_drift",
    "compute_stats",
    "FlowymlKerasCallback",
    # GenAI Observability (base — always available)
    "BaseTracer",
    "TraceSession",
    "TraceSpan",
    "trace_genai",
    "observe_genai",
    "log_llm_call",
    "log_tool_call",
    "log_embedding_call",
    "span",
    # GenAI Observability (LangGraph/LangChain — optional)
    "FlowyMLCallbackHandler",
    "trace_graph",
    "observe",
    "instrument_graph",
    "trace_chain",
    "observe_chain",
    "instrument_chain",
    # GenAI Observability (OpenAI — optional)
    "TracedOpenAI",
    "patch_openai",
    "trace_openai",
    # Advanced Features
    "PipelineScheduler",
    "approval",
    "ApprovalStep",
    "PipelineCheckpoint",
    "checkpoint_enabled_pipeline",
    "create_from_template",
    "list_templates",
    "TEMPLATES",
    "ModelLeaderboard",
    "compare_runs",
    "NotificationManager",
    "configure_notifications",
    "get_notifier",
    "ConsoleNotifier",
    "SlackNotifier",
    "EmailNotifier",
    # Versioning & Projects
    "VersionedPipeline",
    "PipelineVersion",
    "PipelineSnapshot",
    "freeze_pipeline",
    "Project",
    "ProjectManager",
    # Map Tasks & Dynamic Workflows
    "map_task",
    "MapTaskStep",
    "MapTaskResult",
    "dynamic",
    "DynamicStep",
    "SubPipelineStep",
    "sub_pipeline",
    # Artifact Catalog
    "ArtifactCatalog",
    "CatalogBackend",
    "LocalCatalogBackend",
    # Advanced Caching
    "ContentBasedCache",
    "SharedCache",
    "SmartCache",
    "memoize",
    # Debugging
    "StepDebugger",
    "PipelineDebugger",
    "debug_step",
    "trace_step",
    "profile_step",
    "inspect_step",
    # Performance
    "LazyValue",
    "lazy_property",
    "ParallelExecutor",
    "IncrementalComputation",
    "GPUResourceManager",
    "optimize_dataframe",
    "batch_iterator",
    # Registry
    "pipeline_registry",
    "register_pipeline",
    # Evaluations
    "evaluate",
    "evaluate_traces",
    "EvalResult",
    "EvalDataset",
    "EvalSuite",
    "EvalRun",
    "EvalAssert",
    "EvalStep",
    "EvalSchedule",
    "JudgeArena",
    "TraceBridge",
    "Scorer",
    "ScorerFeedback",
    "make_judge",
    "make_scorer",
    "get_scorer",
]

__all__ = ["light", *_SDK_EXPORTS] if find_spec("flowyml._sdk") else ["light"]


def __getattr__(name):
    if name == "light":
        return import_module("flowyml.light")
    if name not in _SDK_EXPORTS:
        raise AttributeError(f"module 'flowyml' has no attribute {name!r}")
    if find_spec("flowyml._sdk") is None:
        raise ImportError(f"{name} requires the SDK. Install it with: python -m pip install flowyml")
    value = getattr(import_module("flowyml._sdk"), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()).union(__all__))
