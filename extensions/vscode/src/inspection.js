'use strict';
const numeric = (v) => typeof v === 'number' && Number.isFinite(v);
const object = (v) => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});
const shown = (v) => (v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));
const available = (pairs) =>
    pairs.filter(([, v]) => v !== null && v !== undefined && v !== '').map(([key, v]) => [key, shown(v)]);

function sampledSeries(name, axis, coordinates, values) {
    const hasAxis =
        Array.isArray(coordinates) && coordinates.length === values.length && coordinates.every(numeric);
    let segment = 0;
    const points = [];
    values.forEach((value, i) => {
        if (numeric(value)) points.push({ x: hasAxis ? coordinates[i] : i + 1, y: value, segment });
        else segment++;
    });
    if (!points.length) return undefined;
    // Bound the SVG size while retaining each bucket's extrema, including short-lived spikes.
    const stride = Math.ceil(points.length / 120);
    const plot = [];
    for (let i = 0; i < points.length; i += stride) {
        const bucket = points.slice(i, i + stride);
        let low = 0,
            high = 0;
        bucket.forEach((p, j) => {
            if (p.y < bucket[low].y) low = j;
            if (p.y > bucket[high].y) high = j;
        });
        for (const j of [...new Set([0, low, high, bucket.length - 1])].sort((a, b) => a - b))
            plot.push(bucket[j]);
    }
    return { name, axis: hasAxis ? axis : 'Observation', points: plot, count: points.length };
}
function trainingCurves(history) {
    const epochs = Array.isArray(history?.epochs) ? history.epochs : history?.epoch;
    return Object.entries(object(history))
        .filter(([name, values]) => !['epoch', 'epochs'].includes(name) && Array.isArray(values))
        .map(([name, values]) => sampledSeries(name, 'Epoch', epochs, values))
        .filter(Boolean);
}
function describeArtifact(asset, index) {
    const a = object(asset);
    const props = { ...object(a.metadata?.properties), ...object(a.properties) };
    const stats = { ...object(a.statistics), ...object(props.statistics), ...props };
    const columns = object(stats.column_stats);
    const schema = object(a.schema ?? props.schema);
    const names = new Set([
        ...(Array.isArray(stats.columns) ? stats.columns : []),
        ...Object.keys(columns),
        ...Object.keys(schema),
    ]);
    const type = shown(a.type || a.asset_type || a.materializer);
    const facts = available([
        ['Framework', props.framework ?? a.framework],
        ['Architecture', props.architecture ?? a.architecture],
        ['Parameters', props.parameters ?? props.total_params],
        ['Trainable parameters', props.trainable_parameters ?? props.trainable_params],
        ['Layers', props.num_layers],
        ['Layer types', Array.isArray(props.layer_types) ? props.layer_types.join(', ') : undefined],
        ['Input shape', props.input_shape ?? a.input_shape],
        ['Output shape', props.output_shape ?? a.output_shape],
        ['Rows', stats.samples ?? stats.num_rows ?? a.num_rows],
        ['Columns', stats.num_columns ?? a.num_columns ?? (names.size || undefined)],
        ['Features', stats.num_features],
        ['Shape', stats.shape],
        ['Target', stats.label_column],
        ['Format', a.format ?? stats.format],
        ['Version', a.version ?? props.version],
        ['Materializer', a.materializer],
    ]);
    return {
        key: shown(a.artifact_id || a.id || 'record-' + index),
        name: shown(a.name || a.artifact_id || a.id || (typeof asset === 'string' ? asset : 'Artifact')),
        step: shown(a.step_name || a.step),
        output: shown(a.output_name),
        type,
        size: numeric(a.size_bytes) ? a.size_bytes : null,
        path: shown(a.path || a.artifact_uri || a.uri),
        uri: shown(a.artifact_uri || a.uri),
        facts,
        columns: [...names].map((name) => {
            const c = object(columns[name]);
            return {
                name: shown(name),
                type: shown(c.dtype ?? schema[name]),
                count: c.count,
                missing: c.missing ?? c.null_count,
                mean: c.mean,
                std: c.std,
                min: c.min,
                median: c.median,
                max: c.max,
                unique: c.unique,
            };
        }),
        curves: trainingCurves(a.training_history ?? props.training_history),
        value:
            typeof a.value === 'string' && !['model', 'dataset'].includes(type.toLowerCase())
                ? a.value.slice(0, 1000)
                : '',
    };
}

function performance(step) {
    const sample = { ...object(step.metrics), ...object(step.telemetry) };
    const req = object(step.resources);
    return available([
        [
            'Worker RAM (last sample)',
            numeric(sample.memory_mb) ? Number(sample.memory_mb.toFixed(2)) + ' MiB' : null,
        ],
        [
            'Worker CPU (last sample)',
            numeric(sample.cpu_percent) ? Number(sample.cpu_percent.toFixed(2)) + '%' : null,
        ],
        ['Requested memory', req.memory],
        [
            'Worker CPU (interval average)',
            numeric(sample.average_cpu_percent) ? Number(sample.average_cpu_percent.toFixed(2)) + '%' : null,
        ],
        [
            'Worker CPU time',
            numeric(sample.process_cpu_seconds) ? Number(sample.process_cpu_seconds.toFixed(4)) + ' s' : null,
        ],
        ['Requested CPU', req.cpu],
        ['Requested GPU', req.gpu],
    ]);
}
module.exports = { describeArtifact, performance, trainingCurves, sampledSeries };
