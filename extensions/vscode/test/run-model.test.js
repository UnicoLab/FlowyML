'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { describeRun, activeStatus } = require('../src/runModel');
const { describeArtifact, performance, trainingCurves } = require('../src/inspection');

test('model history preserves epochs, gaps, spikes and zero values in a bounded trace', () => {
    const data = Array(4000).fill(0.25);
    data[310] = 900;
    data[311] = null;
    data[3999] = 0;
    const [curve] = trainingCurves({ epochs: data.map((_, i) => 2 * i), loss: data });
    assert.equal(curve.axis, 'Epoch');
    assert.ok(curve.points.length < 500);
    assert.ok(curve.points.some((p) => p.y === 900));
    assert.deepEqual(curve.points.at(-1), { x: 7998, y: 0, segment: 1 });
});
test('dataset profiles and measured resource values keep zeros and omit absent statistics', () => {
    const asset = describeArtifact(
        {
            type: 'Dataset',
            properties: { samples: 0, columns: ['x'], column_stats: { x: { count: 0, min: 0 } } },
        },
        0
    );
    assert.ok(asset.facts.some(([k, v]) => k === 'Rows' && v === '0'));
    assert.equal(asset.columns[0].min, 0);
    assert.equal(asset.columns[0].mean, undefined);
    const p = Object.fromEntries(
        performance({ metrics: { cpu_percent: 0, memory_mb: 0 }, resources: { memory: '4Gi' } })
    );
    assert.equal(p['Worker CPU (last sample)'], '0%');
    assert.equal(p['Worker RAM (last sample)'], '0 MiB');
    assert.equal(p['Requested memory'], '4Gi');
    assert.deepEqual(performance({}), []);
});

test('the execution owns the status in a combined audit document', () => {
    const r = describeRun({
        pipeline: 'forecast',
        run_id: 'r1',
        stack_name: 'azure',
        status: 'pending',
        started_at: '2025-01-01T10:00:00Z',
        execution: {
            status: 'failed',
            duration: 0,
            steps: {
                fit: { error: 'bad data', retries: 1 },
                future: { success: false },
                warm: { cached: true },
            },
        },
    });
    assert.deepEqual(
        [r.title, r.id, r.status, r.stack, r.duration],
        ['forecast', 'r1', 'failed', 'azure', 0]
    );
    assert.deepEqual(
        r.steps.map((s) => s.status),
        ['failed', 'unknown', 'cached']
    );
    assert.equal(r.steps[0].error, 'bad data');
});
test('summary, last observation and missing metric values remain distinct', () => {
    const model = describeRun({
        metrics: { loss: 0, bias: 0 },
        metric_history: [
            { name: 'loss', value: 1, step: 0 },
            { name: 'loss', value: 0.2, step: 1 },
            { name: 'diverged', value: null, step: 0 },
        ],
    });
    assert.equal(model.metrics[0].trend.axis, 'Step');
    assert.deepEqual(
        model.metrics[0].trend.points.map((p) => [p.x, p.y]),
        [
            [0, 1],
            [1, 0.2],
        ]
    );
    assert.equal(model.metrics[2].trend, undefined);
    assert.deepEqual(
        model.metrics.map(({ trend, ...values }) => values),
        [
            { name: 'loss', summary: '0', latest: '0.2', step: 1, samples: 2 },
            { name: 'bias', summary: '0' },
            { name: 'diverged', latest: '', step: 0, samples: 1 },
        ]
    );
});
test('audit timing uses timezone offsets and never turns absent timing into zero', () => {
    const a = describeRun({
        pipeline: 'trial',
        started_at: '2026-03-10T11:00:00+01:00',
        finished_at: '2026-03-10T10:00:03Z',
        artifacts: [{ name: 'map', path: 'a/file', size_bytes: 0 }],
    });
    assert.equal(a.duration, 3);
    assert.equal(a.artifacts[0].size, 0);
    assert.deepEqual(a.steps, []);
    assert.equal(describeRun({ started_at: 'bad' }).duration, null);
});
test('legacy lists, missing records and provider states can be displayed', () => {
    const r = describeRun(
        { steps: [{ name: 'GPU', status: 'In Progress' }, 'old'], artifacts: null },
        { pipeline_name: 'trial', run_id: 'a', status: 'QUEUED' }
    );
    assert.equal(r.id, 'a');
    assert.ok(activeStatus(r.status));
    assert.ok(activeStatus(r.steps[0].status));
    assert.deepEqual(
        r.steps.map((s) => s.name),
        ['GPU', 'old']
    );
    assert.deepEqual(r.artifacts, []);
    assert.equal(activeStatus('failed'), false);
});

test('recorded dependencies link to the current execution steps by ID or label', () => {
    const r = describeRun({
        status: 'pending',
        pipeline: 'Forecast',
        execution: {
            status: 'failed',
            steps: {
                fit: { status: 'failed', error: 'bad input', duration: 0 },
                build: { cached: true, outputs: ['X'] },
            },
            dag: {
                nodes: [
                    { id: 'load' },
                    { id: 'build' },
                    { id: 'b2', name: 'other' },
                    { id: 'finish', name: 'fit' },
                    { id: 'build' },
                ],
                edges: [
                    { source: 'load', target: 'build' },
                    { source: 'load', target: 'b2' },
                    { source: 'build', target: 'finish' },
                    { source: 'b2', target: 'finish' },
                    { source: 'build', target: 'finish' },
                    { source: 'missing', target: 'finish' },
                    { source: 'load', target: 'missing' },
                    null,
                ],
            },
        },
    });
    assert.equal(r.dag.name, 'Forecast');
    assert.equal(r.dag.runStatus, 'failed');
    const [load, build, other, fit] = r.dag.nodes;
    assert.equal(r.dag.nodes.length, 4);
    assert.equal(load.stepName, undefined);
    assert.deepEqual([build.status, build.outputs, other.dependencies], ['cached', ['X'], ['load']]);
    assert.deepEqual(
        [fit.stepName, fit.dependencies, fit.status, fit.duration, fit.error],
        ['fit', ['build', 'b2'], 'failed', 0, 'bad input']
    );
});

test('old records without a stored graph still show their actual step timeline', () => {
    for (const dag of [undefined, {}, { nodes: [] }]) {
        const run = describeRun({ steps: { a: {}, b: {} }, dag });
        assert.equal(run.dag, null);
        assert.deepEqual(
            run.steps.map((s) => s.name),
            ['a', 'b']
        );
    }
});
