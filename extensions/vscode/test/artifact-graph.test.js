'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { artifactGraph } = require('../media/artifactGraph');

const step = (name, inputs, outputs, dependencies, extra = {}) => ({
    name,
    inputs,
    outputs,
    dependencies,
    ...extra,
});
test('a shared output fans out, a control edge survives, and pipeline inputs remain independent', () => {
    const source = {
        pipelineInputs: ['seed'],
        nodes: [
            step('load', ['seed'], ['samples'], []),
            step('gate', [], [], []),
            step('fit', ['samples'], ['model'], ['load', 'gate']),
            step('validate', ['samples', 'missing'], [], ['load']),
        ],
    };
    const view = artifactGraph(source);
    const port = (name, direction, asset) => view.ports.get(name)[direction].get(asset);
    const sample = port('load', 'Outputs', 'samples');
    assert.equal(view.count, 4);
    assert.deepEqual(view.nodes.find((n) => n.name === 'fit').dependencies, [sample, 'gate']);
    assert.equal(port('validate', 'Inputs', 'samples'), sample);
    const origin = (id) => view.nodes.find((n) => n.name === id).artifact.origin;
    assert.equal(origin(port('load', 'Inputs', 'seed')), 'input');
    assert.equal(origin(port('validate', 'Inputs', 'missing')), 'unresolved');
    assert.deepEqual(source.nodes[2].dependencies, ['load', 'gate']);
});
test('two notebook writers get distinct variable nodes and readers follow the reactive binding', () => {
    const nodes = [
        step('a', [], ['x'], []),
        step('b', ['x'], ['x'], ['a'], { inputProducers: { x: 'a' } }),
        step('c', ['x'], [], ['b'], { inputProducers: { x: 'b' } }),
    ];
    const { ports } = artifactGraph({ unit: 'cell', nodes });
    assert.notEqual(ports.get('a').Outputs.get('x'), ports.get('b').Outputs.get('x'));
    assert.equal(ports.get('b').Inputs.get('x'), ports.get('a').Outputs.get('x'));
    assert.equal(ports.get('c').Inputs.get('x'), ports.get('b').Outputs.get('x'));
});
test('duplicate output names do not borrow a different producer’s stored dataset', () => {
    const record = { key: 'data-A', type: 'Dataset', columns: [{ name: 'units' }] };
    const nodes = [
        step('A', [], ['data'], [], { artifacts: [{ direction: 'Outputs', name: 'data', key: record.key }] }),
        step('B', [], ['data'], []),
        step('reader', ['data'], [], []),
    ];
    const { nodes: expanded, ports } = artifactGraph({ nodes, artifacts: [record] });
    const lookup = (n, d) => expanded.find((row) => row.name === ports.get(n)[d].get('data')).artifact;
    assert.deepEqual(lookup('A', 'Outputs').records, [record]);
    assert.deepEqual(lookup('B', 'Outputs').records, []);
    assert.deepEqual(lookup('reader', 'Inputs').candidates, ['A', 'B']);
    assert.equal(lookup('reader', 'Inputs').origin, 'unresolved');
});
