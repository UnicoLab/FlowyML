# CHANGELOG

<!-- version list -->

## v2.3.0 (2026-12-04)

### Features

- **platform**: Ship remote run sync, Light pipelines and interactive VS Code Studio
  ([`4c65a57`](https://github.com/UnicoLab/FlowyML/commit/4c65a57f0e73997e5724234e9e47de1e641a2da8))


## v2.2.1 (2026-08-27)

### Bug Fixes

- **api**: Bound pagination inputs and stop leaking internals in error responses
  ([`79a01ee`](https://github.com/UnicoLab/FlowyML/commit/79a01ee7f097d2f69a31342634a4965a0be2b493))

- **api**: Look runs up in every store, and share one implementation
  ([`d198a11`](https://github.com/UnicoLab/FlowyML/commit/d198a11179f573ae11a7815bd23d8b2f0654b5de))

- **api**: Read the configured database, and report storage failures honestly
  ([`459f408`](https://github.com/UnicoLab/FlowyML/commit/459f408ae1ed73b76e3abcca76e31d61369a0ad9))

- **assets**: Confine artifact file access to the artifacts directory
  ([`a9e67c7`](https://github.com/UnicoLab/FlowyML/commit/a9e67c760e91e51f20a20725eab92f1d03a2dbc8))

- **assets**: Keep artifact ids addressable and locate model files correctly
  ([`3ae81e2`](https://github.com/UnicoLab/FlowyML/commit/3ae81e2422356271086259bff4755b2b562ceb0f))

- **auth**: Keep /api/config reachable before login, and surface startup failures
  ([`fd39ed4`](https://github.com/UnicoLab/FlowyML/commit/fd39ed44b02558ce02b95b69d729a38d3cd3d6d3))

- **ci**: Pin GitPython so the release pipeline can start
  ([`308d202`](https://github.com/UnicoLab/FlowyML/commit/308d202e0cfd7025a22a73adc65d0793e9c5bef0))

- **ci**: Regenerate the lock file, restore Python 3.10 support, and make pre-commit pass
  ([`0756129`](https://github.com/UnicoLab/FlowyML/commit/07561294f71e9eb4f86b1a0c7a6b97a64228ede5))

- **ci**: Repair the PR-title check, which could never pass
  ([`529417d`](https://github.com/UnicoLab/FlowyML/commit/529417dad2a67b4c464a0b2b150429329b9727b5))

- **cli**: Report the real version instead of a hardcoded 0.1.0
  ([`e83ff61`](https://github.com/UnicoLab/FlowyML/commit/e83ff61603087302ccd7247ec86db740eff8b2a7))

- **explorer**: Bound the in-memory exploration session state
  ([`8b640a6`](https://github.com/UnicoLab/FlowyML/commit/8b640a685fd94d1eb0a1ebd2e760466667130d93))

- **packaging**: Ship UI/CLI deps unconditionally and make component registration durable
  ([`13f1e0b`](https://github.com/UnicoLab/FlowyML/commit/13f1e0b64bef467448d7c8f8e65d568032c74149))

- **plugins**: Validate package names before handing them to pip
  ([`986a248`](https://github.com/UnicoLab/FlowyML/commit/986a248d7be01d179008dfde82f5e93c64c6c6e8))

- **release**: Let semantic-release actually bump the sidebar version
  ([`9177c9b`](https://github.com/UnicoLab/FlowyML/commit/9177c9b3070e00a37f669afd612c3d9411bd4e45))

- **runs**: Confine step-log file paths to the runs directory
  ([`2732031`](https://github.com/UnicoLab/FlowyML/commit/2732031e07babbb315f972a728801a1127f64a6a))

- **runs**: Release heartbeat tracking state and bound the last query params
  ([`b0c6c20`](https://github.com/UnicoLab/FlowyML/commit/b0c6c20816044b89171d24b646f9ae8fb8486d89))

- **ui**: Make the backend fail closed and implement the endpoints the UI calls
  ([`9b92fcd`](https://github.com/UnicoLab/FlowyML/commit/9b92fcd0760b64e86c82ec76707cf60c9cee0e54))

- **ui**: Stop a single bad timestamp from taking down a page; add frontend tests
  ([`1bf01ec`](https://github.com/UnicoLab/FlowyML/commit/1bf01ec7dc9511d6cf57679b852f6050ff6449eb))

- **ws**: Require authentication on the log-streaming WebSockets
  ([`d863fd7`](https://github.com/UnicoLab/FlowyML/commit/d863fd72bdc44a6a98ced3599b96a5cb0e5b0d3b))

### Code Style

- Rename InvalidPackageName to InvalidPackageNameError for ruff N818
  ([`7a2ba35`](https://github.com/UnicoLab/FlowyML/commit/7a2ba350767ba2a8abeca39f064c35270f88d6a6))

### Continuous Integration

- Install only the extras the tests use, and drop the stale asyncio_mode option
  ([`05eeaee`](https://github.com/UnicoLab/FlowyML/commit/05eeaeedfbaf2407ff9a1f0bac9996069bdf1bce))

### Documentation

- Document the production security requirements
  ([`27a51a5`](https://github.com/UnicoLab/FlowyML/commit/27a51a514ecfe200992c33e18094fa5e5c8bfeee))

### Performance Improvements

- **ui**: Cut initial bundle from 7.9 MB to 394 KB and fix redirected API calls
  ([`7f5b0c7`](https://github.com/UnicoLab/FlowyML/commit/7f5b0c79f95209e4b52b2c18bd970220c6ddfb8b))

### Testing

- Give each xdist worker its own cache directory
  ([`6cbcfa2`](https://github.com/UnicoLab/FlowyML/commit/6cbcfa291bb78864cf0541ee1e8f64ea3408d4f9))

- Reset the cached metadata store between tests
  ([`f3db8d4`](https://github.com/UnicoLab/FlowyML/commit/f3db8d4f49b6e202f8e9dfa48428e9523b456ffc))


## v2.2.0 (2026-07-09)

### Bug Fixes

- Add always() to release pipeline so SKIP_RELEASE works correctly
  ([`467f89b`](https://github.com/UnicoLab/FlowyML/commit/467f89b5451821ca5137cc57513dbbb5b4edc1ca))

- Update recovery version to 2.1.1 for PyPI publish
  ([`926cb6b`](https://github.com/UnicoLab/FlowyML/commit/926cb6b2f236eaf6b4dfb1f42e60e88a8b7dd245))

- **core**: Restore integrations re-exports, versioning, templates, and evals scorer adapters
  ([`2a9eee7`](https://github.com/UnicoLab/FlowyML/commit/2a9eee731e9b44bf9af15aab660233d09f6ac1be))

### Build System

- Ignore .venv virtualenv directory in git
  ([`01d9e02`](https://github.com/UnicoLab/FlowyML/commit/01d9e0279553424b922108ef73ab651bdb4a4646))

- Regenerate poetry.lock after dependency relaxation
  ([`0e64d0a`](https://github.com/UnicoLab/FlowyML/commit/0e64d0a74cd5cbd2bc42eb0b7deb9e614198f507))

### Continuous Integration

- Retrigger CI after poetry.lock fix
  ([`6d1d1b2`](https://github.com/UnicoLab/FlowyML/commit/6d1d1b20869087ad6d4450dd81a7f016c5a6e53c))

### Documentation

- Document model serving/deployment, governed stacks, model flavors, azure ML, and deploy/serve CLI
  ([`908ce40`](https://github.com/UnicoLab/FlowyML/commit/908ce404363c6ec347e38136ea40c9df65627399))

- **examples**: Add production-serving example and align example imports with integrations
  re-exports
  ([`1b867b9`](https://github.com/UnicoLab/FlowyML/commit/1b867b92dec4f69ef3a86cf8358baf6da4d2b306))

### Features

- **deployment**: Add model serving & deployment layer (FastAPI/Triton/TF-Serving runtimes,
  local-docker/k8s/openshift targets, bundling, batch, champion-challenger promotion,
  deploy/serve/deployment CLI)
  ([`5196e64`](https://github.com/UnicoLab/FlowyML/commit/5196e649f58a3a3e9e772b4f44bee9e5cd7fd390))

- **models**: Add rule-based and PyMC/Bayesian model flavors with PyMC materializer
  ([`59a2c47`](https://github.com/UnicoLab/FlowyML/commit/59a2c4746a17fab19f5e6592a094037896b14d06))

- **registry**: Add Azure ML / MLflow / Vertex / SageMaker model registry plugins with Azure ML
  stack support
  ([`7d18104`](https://github.com/UnicoLab/FlowyML/commit/7d181047cb9001fdcdb2712439411f036f205188))

- **stacks**: Wire model deployer & registry as governed stack components with enterprise policy
  allow-lists
  ([`b596cfa`](https://github.com/UnicoLab/FlowyML/commit/b596cfa2224c9789e8e8a47cf2b156bf76c6bef1))

### Refactoring

- Relax all dependency constraints and fix lint errors
  ([`dc82bf3`](https://github.com/UnicoLab/FlowyML/commit/dc82bf30bff742436331eb24cf9a54f83365749a))

### Testing

- Add deployment, stack-wiring, enterprise policy, and core regression tests
  ([`f2d4f30`](https://github.com/UnicoLab/FlowyML/commit/f2d4f30c6ec970a701ad22caa5d3699bcd348f34))


## v2.1.0 (2026-06-05)

### Features

- **Enterprise Stack Registry & Governed Execution Layer**: Platform teams can
  centrally define, approve, version, and govern execution stacks while data
  scientists consume them without changing pipeline code.
  - `StackDefinition` (Pydantic): declarative YAML manifests (`apiVersion`,
    `kind`, `metadata`, `spec`) with 12+ runtime config fields
  - `StackResolver`: resolve stacks from GitHub, GitLab, local paths, HTTP URLs
  - `StackRegistry`: centralized registry with version pinning and approval
  - Enterprise CLI: `flowyml enterprise stack list/show/validate/apply`
  - `ProjectConfig`: org-level governance YAML with allowed stacks, default
    Docker settings, and image policies
  - `ImagePolicy` + `ImagePolicyValidator`: enforce base images, required labels,
    and registry allowlists

- **Docker Build & Push Lifecycle**: Zero-config Docker image management for
  remote pipeline execution.
  - `DockerImageBuilder`: 7 dependency managers auto-detected (conda, uv, poetry,
    pipenv, setup.py, pip, freeze)
  - Multi-stage builds with BuildKit cache, non-root user, HEALTHCHECK
  - GPU/CUDA support with automatic base image selection
  - Content-hash, git-sha, latest tag strategies
  - 4 container registries: Docker Hub, ACR, ECR, GCR
  - CLI: `flowyml docker build/push/generate/inspect/login`

- **Enterprise Secrets Management**: Unified secrets layer with 6 providers.
  - `SecretsProvider` protocol with factory function `get_secrets_provider()`
  - `EnvSecretsProvider` and `LocalSecretsProvider` (zero external deps)
  - `VaultSecretsProvider` (HashiCorp Vault via `hvac`)
  - `AzureKeyVaultProvider` (Azure Key Vault via `azure-keyvault-secrets`)
  - `AWSSecretsManagerProvider` (AWS Secrets Manager via `boto3`)
  - `GCPSecretManagerProvider` (GCP Secret Manager via `google-cloud-secret-manager`)
  - `StackDefinition.get_secrets_provider()` bridge method for stack-aware resolution

- **Databricks Backend Adapter**: Full Databricks SDK integration for remote
  pipeline execution on Databricks.
  - `prepare()`: Get-or-create clusters, reuse RUNNING, restart TERMINATED
  - `submit()`: Submit pipelines as Databricks Job Runs via `python_wheel_task`
  - `status()`: Map Databricks lifecycle/result states to `RunStatus`
  - `logs()`: Stream notebook output, job logs, and error traces
  - `cancel()`: Cancel running jobs via `WorkspaceClient.jobs.cancel_run()`

- **AzureML Backend Adapter Completion**: Fully implemented all methods.
  - `prepare()`: Compute target creation via `AmlCompute` + environment registration
  - `submit()`: Command job submission via `MLClient.jobs.create_or_update()`
  - `status()`: AzureML status mapping to `RunStatus`
  - `logs()`: Streaming via `MLClient.jobs.stream()`
  - `cancel()`: Cancellation via `MLClient.jobs.cancel()`

- **Transparent Dual-Write Experiment Tracking**: Automatic dual-write to
  FlowyML internal store and external trackers.
  - `Pipeline.run()` auto-starts/ends external tracker runs
  - `PipelinePluginIntegration` enhanced with lazy tracker resolution
  - Auto-forwards params, metrics, and `Metrics` assets to configured tracker
  - Always writes to FlowyML internal store (SQLite) for UI dashboard
  - External tracker (MLflow/WandB) resolved from stack/plugin config

- **DockerHub Container Registry**: New `DockerHubContainerRegistry` component
  using `--password-stdin` for secure authentication

- **GCP Stack Refactor**: `_auto_build_and_push` now delegates to
  `DockerImageBuilder` for consistent builds; fixed `context_dir` bug

### Bug Fixes

- Fix `compute.target` → `compute.size` in Azure stack (`to_stack()`)
- Fix `dependency_lock_file` being silently overwritten by `dependency_file`
- Fix `python_version` not propagated to Docker base image
- Fix `pyproject.toml` falsely implying Poetry (now requires `poetry.lock`)
- Fix `create_docker_config_from_dict` mutating caller's dict
- Fix `docker login` not specifying registry host explicitly
- Fix unquoted ENV values in generated Dockerfiles
- Remove unreachable dead code in entrypoint and label generators
- Fix Databricks adapter `_STATUS_MAP` → `status_map` (N806 lint compliance)

### Documentation

- New: `SKILLS.md` — comprehensive AI agent reference for FlowyML architecture
- New: `docs/guides/docker.md` — comprehensive Docker Image Management guide
- Updated: `docs/reference/cli.md` — Docker CLI commands section
- Updated: `docs/integrations/docker.md` — Docker Build & Push CLI section
- Updated: `docs/FEATURES.md` — Feature #23 Docker Build & Push
- Updated: `docs/QUICK_REFERENCE.md` — Docker decision guide and quick ref
- Updated: `docs/guides/pipeline-dependencies.md` — corrected outdated claim
- Major documentation overhaul — redesigned landing page, restructured navigation
- 50+ docs files updated with premium hero sections, new Why FlowyML & Glossary pages

## v1.10.0 (2026-05-12)

### Bug Fixes

- DataFrame serialization crash, sub-pipeline output_mapping, project config auto-discovery
  ([`9d01141`](https://github.com/UnicoLab/FlowyML/commit/9d01141ae21ae1784850a41959f4de81ed8503de))

- Mark MonitorThread as daemon + widen fastapi version pin
  ([`39bfef9`](https://github.com/UnicoLab/FlowyML/commit/39bfef97aca50164eff509b776104895e163bc8b))

- Resolve 20 test failures, harden cache isolation, and stabilize CI pipeline
  ([`a4212ab`](https://github.com/UnicoLab/FlowyML/commit/a4212ab35b6331d31083e922bfea641c56a11da8))

- Update sidebar version to v1.9.2, rebuild frontend dist
  ([`d292c2e`](https://github.com/UnicoLab/FlowyML/commit/d292c2e85bdc78033ba7492ad15c8b530f4aba09))

### Chores

- Save last release version for recovery [skip ci]
  ([`d27eae5`](https://github.com/UnicoLab/FlowyML/commit/d27eae5e1fb135b919755ef3895a8f5f75000fd5))

### Features

- Multi-cloud observability providers (GCP, AWS, Azure)
  ([`927ae54`](https://github.com/UnicoLab/FlowyML/commit/927ae549e6cbc7b866c8f5033706271d7aa6ea8d))

- Production-grade remote pipeline observability
  ([`1dea74a`](https://github.com/UnicoLab/FlowyML/commit/1dea74a1c3e9833de110f222612061ead946d9d8))


## v1.9.2 (2026-03-28)

### Bug Fixes

- Add frontend build step to release pipeline to include frontend assets in PyPI package
  ([`e2dcd79`](https://github.com/UnicoLab/FlowyML/commit/e2dcd797c6c3fb65798cea5f611225af6d5d0ef2))

### Chores

- Save last release version for recovery [skip ci]
  ([`a9e9e96`](https://github.com/UnicoLab/FlowyML/commit/a9e9e961ddd8660ee2a9e82e8899182ce96995b3))


## v1.9.1 (2026-03-23)

### Bug Fixes

- Bumping version
  ([`0cb4589`](https://github.com/UnicoLab/FlowyML/commit/0cb4589c2d582df9516cf6afd33115a61692abc0))

- Update doc links, fix sidebar logo clipping, make rich a core dep
  ([`a50727b`](https://github.com/UnicoLab/FlowyML/commit/a50727b518442b3ba979610581aee5c77885511a))

### Chores

- Save last release version for recovery [skip ci]
  ([`d23ac28`](https://github.com/UnicoLab/FlowyML/commit/d23ac286826946d1117bb84f409beb2e500e323b))


## v1.9.0 (2026-03-23)

### Bug Fixes

- Aligning packages data
  ([`1c22633`](https://github.com/UnicoLab/FlowyML/commit/1c226337915b749630102c3eec3b6397e77033ba))

- Distributed tests system
  ([`ebf8141`](https://github.com/UnicoLab/FlowyML/commit/ebf814185f1b0acaec9885ee0ee57bb3bfa24cb0))

- Formatting
  ([`a467d92`](https://github.com/UnicoLab/FlowyML/commit/a467d92d156d99530d16f7446ca76e85a16225e8))

- Testing and everything else
  ([`6511648`](https://github.com/UnicoLab/FlowyML/commit/651164868b453d4f1354dca12a8c2fbb84c110d5))

### Chores

- Save last release version for recovery [skip ci]
  ([`1e94c0c`](https://github.com/UnicoLab/FlowyML/commit/1e94c0cf5f6336088927a7d0b54690441e21bf6b))

### Continuous Integration

- Add workflow_dispatch to PR preview workflow
  ([`8b7f3e3`](https://github.com/UnicoLab/FlowyML/commit/8b7f3e3a9a1052e79f3b0c5d303d48f36a897c15))

### Documentation

- Adding gui overview
  ([`03f486b`](https://github.com/UnicoLab/FlowyML/commit/03f486bfd870af262e0ee31d76d6e19a39b42d97))

### Features

- Adding checkpoint and prompt artifacts + docs alignment
  ([`55a40bc`](https://github.com/UnicoLab/FlowyML/commit/55a40bcdd344645de2bfa4fb5c7fe8afe4a6d1e8))

- Adding evals and GenAI observability features
  ([`3948e56`](https://github.com/UnicoLab/FlowyML/commit/3948e5640fbc53eda1461b8cef6ba9d0cdce9b08))

- Adding new features and improvement for stability
  ([`ded6126`](https://github.com/UnicoLab/FlowyML/commit/ded612604547163bb0696a7af8d528e655edf595))

- Automatic steps discovery and steps registry with filtering
  ([`f56b059`](https://github.com/UnicoLab/FlowyML/commit/f56b0591b0c2ec24aecfe3b6a22f6c5e859fa4e0))

### Refactoring

- Cli and fixing errors
  ([`dae0d2e`](https://github.com/UnicoLab/FlowyML/commit/dae0d2e02012ab19db610e2310a339c3eece8988))

- Improving documentation
  ([`ef6b4cd`](https://github.com/UnicoLab/FlowyML/commit/ef6b4cd390af39db0a9c30ca9cc2beb2cdcaee09))


## v1.8.0 (2026-01-31)

### Features

- **Type-Based Artifact Routing**: ZenML-like functionality without ZenML dependency. Define artifact types in code, automatically route to configured infrastructure.
  - New core types: `Model`, `Dataset`, `Metrics`, `Parameters`
  - Automatic storage based on type annotations
  - Path templating with `{run_id}`, `{step_name}`, `{artifact_name}`

- **Multi-Stack Configuration**: Named stack support for different environments.
  - Stack switching via `FLOWYML_STACK` environment variable
  - Context manager `use_stack()` for programmatic switching
  - CLI commands: `flowyml stack list/show/set`

- **Model Registry Plugins**: Native model registration without external frameworks.
  - Vertex AI Model Registry (`vertex_model_registry`)
  - SageMaker Model Registry (`sagemaker_model_registry`)
  - Auto-registration when `register: true` in config

- **Model Deployer Plugins**: Deploy models to cloud endpoints.
  - Vertex AI Endpoints (`vertex_endpoint`)
  - SageMaker Endpoints (`sagemaker_endpoint`)
  - **Conditional Deployment**: `deploy_condition` (manual/auto/on_approval)
  - **Metrics-Based Auto-Deploy**: `deploy_min_metrics` thresholds

- **Experiment Tracker Integration**: Auto-log metrics and parameters.
  - MLflow integration (`mlflow`)
  - Weights & Biases integration (`wandb`)
  - `Metrics` and `Parameters` types auto-logged

- **Orchestrator Enhancements**: Type-aware remote execution.
  - `run_with_routing()` method for Vertex AI and SageMaker
  - `configure_model_deployment()` for post-pipeline deployment
  - Routing configuration injection into remote pipelines

- **Artifact Store Enhancements**: Type-aware saving.
  - `save_typed_artifact()` method for GCS and S3 plugins
  - Proper serialization for Model, Dataset, Metrics, Parameters
  - Parquet support for DataFrames

### Documentation

- New guide: `docs/plugins/type_routing.md` - Comprehensive type-based routing guide
- Updated: `docs/plugins/stack-configuration.md` - Multi-stack support
- Updated: `docs/plugins/native-plugins.md` - New registry and deployer plugins

### Breaking Changes

- None. This is a backward-compatible feature release.

---

## v1.7.2 (2025-12-11)

### Bug Fixes

- Add Keras training pipeline example and enhance model asset with training history support
  ([`c07bec4`](https://github.com/UnicoLab/FlowyML/commit/c07bec41b2c3196828d3ff2bd9b566016eebb724))

- Add new integrations for PyTorch and Scikit-learn in documentation
  ([`aeec1f9`](https://github.com/UnicoLab/FlowyML/commit/aeec1f9bef79c1e1f297118225ab7bea9ac3a1fe))

- Clarify Assets interface data field in assets documentation
  ([`75d555f`](https://github.com/UnicoLab/FlowyML/commit/75d555f608e9534a96e2db3a8f5a109a50beea26))

- Enhance AssetDetailsPanel with toggle functionality for asset list visibility
  ([`2066a9f`](https://github.com/UnicoLab/FlowyML/commit/2066a9f8982ee0b6f5c1f7d2f7d96b0e0d08228f))

- Enhance Dataset and Model assets with automatic statistics and metadata extraction
  ([`e61decb`](https://github.com/UnicoLab/FlowyML/commit/e61decb46bdba727d6a2487f6acc2c6178b4b4c8))

- Enhance DatasetViewer and ArtifactViewer for improved dataset handling
  ([`3e1264b`](https://github.com/UnicoLab/FlowyML/commit/3e1264bc6fa07d8ab37b002ed6de8f1ac0d25597))

- Enhance DatasetViewer for improved TensorFlow dataset handling
  ([`dbdae52`](https://github.com/UnicoLab/FlowyML/commit/dbdae521ff138a16ed0b889cc5687b583912ea19))

- Introduce DatasetViewer component and enhance artifact selection logic
  ([`110ef26`](https://github.com/UnicoLab/FlowyML/commit/110ef26400d0e960e56aba4d061ba57856467086))

- Update frontend components and dependencies for improved functionality
  ([`36c4893`](https://github.com/UnicoLab/FlowyML/commit/36c4893e267ffe5b714db6acbbd17966d7b205bb))

### Chores

- Save last release version for recovery [skip ci]
  ([`c025f3e`](https://github.com/UnicoLab/FlowyML/commit/c025f3e55c54f1a77b69ad0e46e86bdd7f9c9658))


## v1.7.1 (2025-12-10)

### Chores

- Save last release version for recovery [skip ci]
  ([`44565bc`](https://github.com/UnicoLab/FlowyML/commit/44565bc0bd1fe9784f940274e2c1aefe3d04a6a9))


## v1.7.0 (2025-12-10)

### Bug Fixes

- Introduce quick commands for managing the flowyml UI server, including start, stop, and status
  functionalities, enhancing user experience with detailed feedback and options for automatic
  browser opening.
  ([`6fe2145`](https://github.com/UnicoLab/FlowyML/commit/6fe214589f586759312ea536fc6b7fa9c5379a86))

### Chores

- Save last release version for recovery [skip ci]
  ([`07be0b0`](https://github.com/UnicoLab/FlowyML/commit/07be0b000479b457b02ba0262e262c33dc095fbd))

### Features

- Enhance PipelineDisplay with optional UI and run URLs for improved user experience during pipeline
  execution. Add methods to display clickable links in both rich and simple modes.
  ([`ecf0412`](https://github.com/UnicoLab/FlowyML/commit/ecf0412ad9a17d3d923795cc5ba1a956a41e8dfe))


## v1.6.0 (2025-12-09)

### Chores

- Save last release version for recovery [skip ci]
  ([`65d5243`](https://github.com/UnicoLab/FlowyML/commit/65d524381903ca6071a421df1650ca9f667b486e))

### Features

- Add data setter to FeatureSet for improved data management and enhance metadata handling in
  LocalOrchestrator for better attribute access and clarity.
  ([`a9e72b4`](https://github.com/UnicoLab/FlowyML/commit/a9e72b4ee6ce076538f3f38a504d3fa242be6f21))

- Enhance experiment tracking and control flow capabilities in pipelines, introducing automatic
  logging of metrics and conditional execution with If statements for improved flexibility and
  usability.
  ([`c50edff`](https://github.com/UnicoLab/FlowyML/commit/c50edff3d8979804293041633fa2af2ab9661d8f))

- Enhance testing capabilities by enabling parallel execution for all test types in Makefile and
  updating pytest configuration in pyproject.toml. Update poetry.lock to reflect changes in optional
  dependencies and improve feature set initialization in featureset.py.
  ([`fc828fb`](https://github.com/UnicoLab/FlowyML/commit/fc828fbf4721ecdd3dda8837c97ff716ce9371d6))

- Implement rich display system for pipeline execution, enhancing CLI output with execution group
  color coding and improved step status visualization.
  ([`aa411a1`](https://github.com/UnicoLab/FlowyML/commit/aa411a1922730c004a160e0871086267a0b162a7))

- Update checkpointing functionality to be enabled by default, enhancing pipeline resilience and
  simplifying user experience. Improve documentation with automatic checkpointing details and
  execution history tracking in the scheduler.
  ([`0c8b2fb`](https://github.com/UnicoLab/FlowyML/commit/0c8b2fb1060eadacf98bfc8544079b211b95f2d4))


## v1.5.0 (2025-12-08)

### Chores

- Save last release version for recovery [skip ci]
  ([`38abf2e`](https://github.com/UnicoLab/FlowyML/commit/38abf2e15026ac1f23c7a5073e618b000d7ec90b))

### Features

- Add project filtering to global stats, inject heartbeat timestamps into runs, and improve artifact
  viewer UI with dark mode support.
  ([`d6ad5c6`](https://github.com/UnicoLab/FlowyML/commit/d6ad5c60c2fe430d81df76065ad3c0763a8c24ab))

- Implement experiment comparison feature with multi-selection UI and a new dedicated comparison
  page.
  ([`6fcb613`](https://github.com/UnicoLab/FlowyML/commit/6fcb613faf885046959e3663cb8db738e7697230))

- Implement real-time run visualization using websockets and React Flow.
  ([`a618895`](https://github.com/UnicoLab/FlowyML/commit/a618895425f56f3c2c13731c859e7c5e5f592c9a))

- Implement run stopping, real-time step log streaming, and execution heartbeat integration.
  ([`3545f7e`](https://github.com/UnicoLab/FlowyML/commit/3545f7eabe80a0f2ba4f627284c36fe37b2418e6))

- Improve UI data handling robustness, update backend retry policy, and add dead step marking for
  runs.
  ([`cf15ac0`](https://github.com/UnicoLab/FlowyML/commit/cf15ac0a4d8ae04f4422787c9969388212ce3c29))

- Introduce run comparison page and enable inline artifact content viewing.
  ([`92690aa`](https://github.com/UnicoLab/FlowyML/commit/92690aab88278610d89115ff73f35d4459767f7e))


## v1.4.0 (2025-12-02)

### Bug Fixes

- Add Python 3.10 compatibility for UTC import from datetime.
  ([`b100fe1`](https://github.com/UnicoLab/FlowyML/commit/b100fe1d627e148965064092f0bcd95c6d987549))

### Chores

- Save last release version for recovery [skip ci]
  ([`a7dfa33`](https://github.com/UnicoLab/FlowyML/commit/a7dfa333d2d5f9b24beee4ec423154396dc984c3))

### Features

- Add remote execution and logging, implement Docker deployment, and enhance backend API with asset
  management and statistics.
  ([`33fe5de`](https://github.com/UnicoLab/FlowyML/commit/33fe5de07b3753677dd71827be9a7c206eeca45b))

### Refactoring

- Relocate `SQLMetadataStore` import to address E402 linting.
  ([`f754fb5`](https://github.com/UnicoLab/FlowyML/commit/f754fb5490b2d650e9c4779e9037dba12a12fbad))


## v1.3.0 (2025-12-01)

### Bug Fixes

- Add Pipeline Dependencies guide and enhance resource and docker configuration handling in the
  pipeline
  ([`f87fe6c`](https://github.com/UnicoLab/FlowyML/commit/f87fe6cc5899a3b43523502f2a29d57c78de7fe8))

- Enhance LocalArtifactStore to save fallback data with improved metadata structure and update
  cloudpickle materializer registration logic.
  ([`ad3e04f`](https://github.com/UnicoLab/FlowyML/commit/ad3e04f87cf0b11a66d61a8b6b6d77a976d630ee))

- Replace `Never` type hint with `NoReturn` in `alerts.py`.
  ([`944deed`](https://github.com/UnicoLab/FlowyML/commit/944deed0b683cc1c8a0ede710b4bfede7db4d67d))

### Chores

- Save last release version for recovery [skip ci]
  ([`e79b4ea`](https://github.com/UnicoLab/FlowyML/commit/e79b4eabb22ddf51c1db11e84ac617d179422df9))

### Features

- Add artifact download functionality across UI components, enhancing user experience for asset
  management
  ([`e98c8d6`](https://github.com/UnicoLab/FlowyML/commit/e98c8d6d497e19cda4f75a65f8dc8b0678f54a5c))

- Add data seeding and verification scripts, and enhance UI API to list experiments and pipelines
  across all projects.
  ([`e8bde5a`](https://github.com/UnicoLab/FlowyML/commit/e8bde5ae0bba693281089c056882dcec6224bbda))

- Add project detail pages with new UI components and update frontend build assets.
  ([`9b086b9`](https://github.com/UnicoLab/FlowyML/commit/9b086b9732a4ddbdda0ea27870c6fdae265f235f))

- Add remote services configuration to backend and update header component to display remote
  services links in UI
  ([`e1b2bea`](https://github.com/UnicoLab/FlowyML/commit/e1b2beae90d94761a62173d984592a11eb379435))

- Add step start/end hooks to orchestrator and create a TODO list for future development.
  ([`611d85f`](https://github.com/UnicoLab/FlowyML/commit/611d85fb41c5472db192cc30dda426b56b6316f1))

- Add support for AWS and Azure stacks, including artifact stores and container registries,
  enhancing cloud deployment capabilities
  ([`92d3abd`](https://github.com/UnicoLab/FlowyML/commit/92d3abd43e187ea9aef88b6e02c4bfc4f15d50de))

- Enhance token management UI by adding permission chips with icons and styles for better visual
  representation of permissions.
  ([`c4af947`](https://github.com/UnicoLab/FlowyML/commit/c4af947ba1af2f753261112f94b87db2a45f2221))

- Implement a toast notification system and integrate it into the pipeline details panel for status
  updates.
  ([`0999576`](https://github.com/UnicoLab/FlowyML/commit/0999576f846913c801317d5f4341df63ac619033))

- Implement asset statistics dashboard, hierarchical view, and search functionality with supporting
  backend API endpoints.
  ([`46c4dd5`](https://github.com/UnicoLab/FlowyML/commit/46c4dd5bca060f565124d37b27b502aae5983383))

- Implement core orchestrator system for pipeline execution, integrating local and remote
  orchestrators with pipeline and cloud stacks, and remove rebranding script and materializer tests.
  ([`0c9c50e`](https://github.com/UnicoLab/FlowyML/commit/0c9c50e08ff7a7da58a2cb4cae9cf641c2d97f83))

- Implement model metrics logging and retrieval API, enhancing project performance tracking
  capabilities
  ([`890b01e`](https://github.com/UnicoLab/FlowyML/commit/890b01e9a6155207549be7d9bba63d23c374790d))

- Integrate project context across backend data models and enhance frontend asset and pipeline views
  with project filtering and UI refinements.
  ([`40baed6`](https://github.com/UnicoLab/FlowyML/commit/40baed6c386dc1727d02159d5d918411d89ee8f9))

- Introduce asset lineage graph component, update asset pages and backend, and add TODO list.
  ([`14acaec`](https://github.com/UnicoLab/FlowyML/commit/14acaecab7262c0c50fec28eef100a2512c7418c))

- Introduce cloudpickle materializer and overhaul plugin system documentation.
  ([`a93bff9`](https://github.com/UnicoLab/FlowyML/commit/a93bff92a2baded52d121c6b092019f47a0e4335))

- Introduce dedicated detail panels and a navigation tree for experiments, runs, and pipelines.
  ([`4b347d8`](https://github.com/UnicoLab/FlowyML/commit/4b347d8c6d4cfd11fee0811ac93c4ba7940add91))

- Introduce detailed project views with new components and update build assets.
  ([`62f1327`](https://github.com/UnicoLab/FlowyML/commit/62f13270aee7476372bfaaf69b4825d8048d7776))

- Introduce observability page with new orchestrator and cache metrics endpoints.
  ([`7bfa6c4`](https://github.com/UnicoLab/FlowyML/commit/7bfa6c4e4a52a29373607784f3bf6ef887482b13))

- Introduce ZenML integration UI, Keras training history documentation, and a project TODO list.
  ([`ed93b4e`](https://github.com/UnicoLab/FlowyML/commit/ed93b4ebc0b3b176fd2b34092748170e6be38824))

- Refactor Pipeline class to improve stack handling and add support for active stack switching
  ([`7dcbe48`](https://github.com/UnicoLab/FlowyML/commit/7dcbe48e293f72d163b87f63d265684ab2297b8c))

- Refactor sidebar navigation to group links into categories for improved organization and
  usability.
  ([`f0dfa82`](https://github.com/UnicoLab/FlowyML/commit/f0dfa82b3b49cd1523449c07db5563d72ef2561f))

- Update frontend assets with new JavaScript and CSS files, replacing outdated versions to enhance
  UI performance and styling.
  ([`ace9018`](https://github.com/UnicoLab/FlowyML/commit/ace90184015264630ffbf6ffe29205ed5c87bfcd))

- Update frontend assets, modify the assets page component, and add a TODO list for future UI/UX
  improvements.
  ([`aec2049`](https://github.com/UnicoLab/FlowyML/commit/aec204965baf2a6564a66de01c9ec6227e558189))

- Update frontend build artifacts, modify project UI components, and add a TODO file.
  ([`9f16e11`](https://github.com/UnicoLab/FlowyML/commit/9f16e115024007c14dec034a492295ba8dce2b46))

- Update frontend build assets, add a new backend client router, and revise the license copyright.
  ([`1ab9fe1`](https://github.com/UnicoLab/FlowyML/commit/1ab9fe1abcb8dc3124e4dc01a4972db2f3ad658b))


## v1.2.0 (2025-11-29)

### Bug Fixes

- Add project TODO list and update build configuration to include frontend assets and correct
  package name in manifest.
  ([`da53f05`](https://github.com/UnicoLab/FlowyML/commit/da53f05523fa1e02cdc7eb0caf3acbcba82dd16b))

### Documentation

- Update and expand FlowyML documentation with new feature highlights, detailed explanations, and a
  project TODO list.
  ([`1249a84`](https://github.com/UnicoLab/FlowyML/commit/1249a8485755dbeb6d765d8bf7c30014aeb8982c))

### Features

- Add TODO list and improve `Never` type import compatibility for older Python versions.
  ([`c18593d`](https://github.com/UnicoLab/FlowyML/commit/c18593dc80ae04efdc255c03ee988f2b5889a4ff))


## v1.1.0 (2025-11-29)

### Documentation

- Replace changelog with a new project TODO list.
  ([`ce2a2e6`](https://github.com/UnicoLab/FlowyML/commit/ce2a2e6e7fa50e992b68c98af1feb1393ffac8af))


## v1.0.0 (2025-11-29)

- Initial Release
