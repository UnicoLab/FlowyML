const terminal = new Set(['completed', 'success', 'succeeded', 'failed', 'cached', 'skipped', 'cancelled', 'canceled', 'stopped']);

export function isTerminalRunStatus(status) {
    return terminal.has(status?.toLowerCase());
}

export function needsRunRefresh(run) {
    return !isTerminalRunStatus(run.status) || Boolean(run.cloud_sync_pending) ||
        (run.is_remote && run.cloud_sync_complete === false) ||
        (run.remote_platform === 'azure_ml' && !run.cloud_sync_complete);
}

export function stepStatus(step) {
    if (step.status) return step.status;
    if (step.skipped) return 'skipped';
    if (step.cached) return 'cached';
    if (step.error) return 'failed';
    if (step.success) return 'completed';
    return step.running ? 'running' : 'pending';
}

export function platformName(platform) {
    return { azure_ml: 'Azure ML', vertex_ai: 'Vertex AI', sagemaker: 'SageMaker', aws_batch: 'AWS Batch', databricks: 'Databricks' }[platform] || platform || 'Remote';
}
