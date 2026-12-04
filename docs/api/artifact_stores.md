---
title: "Artifact Stores — FlowyML"
description: "API reference for FlowyML artifact store backends: local filesystem, GCS, S3, and Azure Blob Storage."
---

# Artifact Stores API 📦

Artifact stores handle the **persistence and retrieval** of step outputs — serialized DataFrames, trained models, evaluation reports, and any other binary or structured data produced during a pipeline run. FlowyML provides a local-filesystem backend for development and cloud backends (GCS, S3, Azure Blob Storage) for production. All implementations share the `ArtifactStore` base interface documented below, so you can swap providers with a single configuration change.

Artifact Stores manage the storage and retrieval of step outputs.

## Base Artifact Store

::: flowyml.storage.artifacts.ArtifactStore
    options:
        show_root_heading: false

## Local Artifact Store

After a local pipeline run, each successful step exposes its saved outputs by their declared names. A fresh artifact store can reload the same values through their URIs. Cache hits receive URIs for the current run.

```python
result = pipeline.run()
step_result = result.step_results["prepare"]
frame = pipeline.stack.artifact_store.load(step_result.artifact_uris["data/raw.v1"])
```

`step_result.artifact_uri` reloads the step's complete return value. For steps with multiple outputs, `artifact_uris` lets callers load a single value independently. The run's asset records include the same named paths. The dashboard downloads each local framework bundle as a ZIP with its payload and metadata.

::: flowyml.storage.artifacts.LocalArtifactStore
    options:
        show_root_heading: false

## GCS Artifact Store

::: flowyml.stacks.gcp.GCSArtifactStore
    options:
        show_root_heading: false

---

## See Also

- [Storage API](storage.md) — high-level overview of FlowyML's storage layer
- [Plugins Overview](../plugins/overview.md) — how artifact-store backends are registered as plugins
- [Stack Configuration](../plugins/stack-configuration.md) — configuring storage backends in your stack
