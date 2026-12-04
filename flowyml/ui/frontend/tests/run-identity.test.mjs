import test from 'node:test';
import assert from 'node:assert/strict';
import { assetApiPath, comparedRuns, comparisonPath, producerProject, runApiPath, runPath, runKey } from '../src/utils/runPath.js';

const id = 'execution #? &, + 20% µ';
const alpha = 'Alpha #? & β';
const beta = 'Beta +?';

test('legacy, unassigned, and named run links are distinct', () => {
    const encoded = encodeURIComponent(id);
    assert.equal(runPath(id), '/runs/' + encoded);
    assert.equal(runPath(id, null), '/runs/' + encoded + '?project=');
    const link = new URL(runPath(id, alpha), 'http://localhost');
    assert.equal(decodeURIComponent(link.pathname.slice(6)), id);
    assert.equal(link.searchParams.get('project'), alpha);
    const log = new URL(runApiPath(id, beta, '/logs/tail', { offset: 75, step: 'train #?' }), 'http://localhost');
    assert.deepEqual(Object.fromEntries(log.searchParams), { offset: '75', step: 'train #?', project: beta });
    assert.equal(log.pathname, '/api/runs/' + encoded + '/logs/tail');
});

test('same-ID comparisons preserve owner, order, commas and older URLs', () => {
    const runs = [{ run_id:id, project:beta }, { run_id:id, project:alpha }, { run_id:id, project:null }, { run_id:'old' }];
    const url = new URL(comparisonPath(runs), 'http://localhost');
    assert.deepEqual(comparedRuns(url.searchParams), runs);
    assert.deepEqual(comparedRuns(new URLSearchParams({ runs:'a,b' })), [{run_id:'a'}, {run_id:'b'}]);
    assert.deepEqual(comparedRuns(new URLSearchParams({run1:'a',run2:'b'})), [{run_id:'a'}, {run_id:'b'}]);
    assert.equal(new Set(runs.map(runKey)).size, 4);
});

test('assets keep their namespace even when the producer belongs elsewhere', () => {
    const asset = { artifact_id:'same #?', project:alpha, run_project:null };
    assert.equal(producerProject(asset), null);
    assert.equal(producerProject({...asset, run_project:beta}), beta);
    assert.equal(producerProject({project:alpha}), alpha);
    const url = new URL(assetApiPath(asset.artifact_id, asset.project, '/download'), 'http://localhost');
    assert.equal(url.pathname, '/api/assets/same%20%23%3F/download');
    assert.equal(url.searchParams.get('project'), alpha);
});
