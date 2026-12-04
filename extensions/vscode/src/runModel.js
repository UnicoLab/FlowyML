'use strict';
const { describeArtifact, performance, sampledSeries } = require('./inspection');
const text = (value) =>
    value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
const finite = (value) => (typeof value === 'number' && Number.isFinite(value) ? value : null);
const names = (value) => (Array.isArray(value) ? value.map(text) : []);
const activeStatuses = new Set([
    'pending',
    'queued',
    'submitted',
    'starting',
    'preparing',
    'running',
    'in_progress',
    'canceling',
    'cancelling',
    'stopping',
    'finalizing',
    'provisioning',
    'not_started',
]);
const activeStatus = (status) => activeStatuses.has(status);
function status(value) {
    return (
        text(value)
            .trim()
            .toLowerCase()
            .replace(/[\s-]+/g, '_') || 'unknown'
    );
}

function duration(seconds, start, end) {
    if (finite(seconds) !== null && seconds >= 0) return seconds;
    const diff = (Date.parse(end) - Date.parse(start)) / 1000;
    return Number.isFinite(diff) && diff >= 0 ? diff : null;
}
function metrics(summary, history) {
    const rows = new Map(
        Object.entries(summary || {}).map(([name, value]) => [name, { name, summary: text(value) }])
    );
    const observations = new Map();
    // The SDK returns history by observation step and insertion order within each step.
    for (const point of Array.isArray(history) ? history : []) {
        if (!point?.name) continue;
        const row = rows.get(point.name) || { name: point.name };
        let series = observations.get(point.name);
        if (!series) observations.set(point.name, (series = { steps: [], values: [] }));
        series.steps.push(point.step);
        series.values.push(point.value);
        row.latest = text(point.value);
        row.step = point.step;
        row.samples = (row.samples || 0) + 1;
        rows.set(point.name, row);
    }
    for (const [name, series] of observations) {
        const trend = sampledSeries(name, 'Step', series.steps, series.values);
        if (trend) rows.get(name).trend = trend;
    }
    return [...rows.values()];
}

function recordedGraph(dag, model) {
    if (!Array.isArray(dag?.nodes)) return null;
    const steps = new Map(model.steps.map((s) => [s.name, s]));
    const nodes = new Map();
    const parents = new Map();
    for (const raw of dag.nodes) {
        const id = raw?.id || raw?.name;
        if (typeof id !== 'string' || nodes.has(id)) continue;
        const label = typeof raw.name === 'string' ? raw.name : id;
        const step = steps.get(id) || steps.get(label);
        nodes.set(id, {
            name: id,
            label,
            stepName: step?.name,
            status: step?.status || 'unknown',
            error: step?.error || '',
            duration: step?.duration ?? null,
            group: step?.group || '',
            performance: step?.performance || [],
            cache: step?.cache || '',
            artifacts: [],
            inputs: Array.isArray(raw.inputs) ? names(raw.inputs) : step?.inputs || [],
            outputs: Array.isArray(raw.outputs) ? names(raw.outputs) : step?.outputs || [],
        });
        parents.set(id, new Set());
    }
    if (!nodes.size) return null;
    for (const edge of Array.isArray(dag.edges) ? dag.edges : []) {
        if (nodes.has(edge?.source)) parents.get(edge.target)?.add(edge.source);
    }
    const outputs = new Map();
    for (const n of nodes.values()) {
        const owned = model.artifacts.filter((a) => n.stepName && a.step === n.stepName);
        for (const a of owned) {
            const name =
                a.output ||
                n.outputs.find(
                    (s) =>
                        s === a.name ||
                        a.key === model.id + '_' + n.stepName + '_' + s ||
                        (a.uri &&
                            model.steps.find((step) => step.name === n.stepName)?.outputUris[s] === a.uri)
                ) ||
                (owned.length === 1 && n.outputs.length === 1 ? n.outputs[0] : '');
            if (!name) continue;
            n.artifacts.push({ key: a.key, name, direction: 'Outputs' });
        }
        outputs.set(n.name, n.artifacts.slice());
    }
    for (const n of nodes.values()) {
        for (const parent of parents.get(n.name))
            for (const a of outputs.get(parent) || []) {
                if (n.inputs.includes(a.name)) n.artifacts.push({ ...a, direction: 'Inputs' });
            }
    }
    return {
        name: model.title,
        unit: 'step',
        execution: true,
        artifacts: model.artifacts,
        runStatus: model.status,
        errors: [],
        nodes: [...nodes.values()].map((n) => ({ ...n, dependencies: [...parents.get(n.name)] })),
    };
}

function describeRun(document, summary = {}) {
    // When an audit and an execution coexist the audit is the envelope.
    const run = document.execution || document;
    const started = run.start_time || document.started_at || summary.start_time;
    const ended = run.end_time || document.finished_at;
    const steps = Array.isArray(run.steps)
        ? run.steps.map((s, i) => [s?.name || (typeof s === 'string' ? s : String(i + 1)), s])
        : Object.entries(run.steps || {});
    const artifacts = Array.isArray(run.artifacts) ? run.artifacts : document.artifacts || [];
    const model = {
        auditOnly:
            !document.execution && typeof document.stack_digest === 'string' && document.pipeline != null,
        id: text(run.run_id || document.run_id || summary.run_id),
        title: text(
            run.pipeline_name || document.pipeline || summary.pipeline_name || run.run_id || summary.run_id
        ),
        status: status(run.status || document.status || summary.status),
        stack: text(run.stack_name || document.stack_name || summary.stack_name),
        project: text(run.project ?? document.project ?? summary.project),
        environment: text(run.environment || document.environment || summary.environment),
        started: text(started),
        ended: text(ended),
        duration: duration(run.duration ?? run.duration_seconds, started, ended),
        error: text(run.error || run.error_message),
        syncError: text(run.cloud_sync_error),
        steps: steps.map(([name, value]) => {
            const s = value || {};
            return {
                name,
                status: status(
                    s.status ||
                        (s.cached
                            ? 'cached'
                            : s.error
                              ? 'failed'
                              : s.success === true
                                ? 'completed'
                                : undefined)
                ),
                duration: duration(s.duration ?? s.duration_seconds, s.start_time, s.end_time),
                error: text(s.error),
                inputs: names(s.inputs),
                outputs: names(s.outputs),
                group: text(s.execution_group),
                worker: text(s.cloud_job_name),
                cache: s.cached === true || status(s.status) === 'cached' ? 'Cache hit' : '',
                performance: performance(s),
                outputUris: s.artifact_uris || {},
                retries: finite(s.retries) || 0,
            };
        }),
        metrics: metrics(run.metrics, run.metric_history),
        artifacts: (Array.isArray(artifacts) ? artifacts : []).filter(Boolean).map(describeArtifact),
    };
    model.dag = recordedGraph(run.dag, model);
    return model;
}
module.exports = { describeRun, activeStatus };
