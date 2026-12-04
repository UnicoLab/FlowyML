import assert from 'node:assert/strict';
import test from 'node:test';

const routing = new URL('../src/utils/api.js', import.meta.url);
globalThis.window = { location: { origin: 'https://dashboard.example' } };

async function freshApi(name) {
    const url = new URL(routing);
    url.searchParams.set('case', name);
    return import(url);
}

test('discovery retries once and dispatches a mutation only to the confirmed remote project', async t => {
    const calls = [];
    let attempts = 0;
    t.mock.method(globalThis, 'fetch', async (url, options) => {
        if (url === '/api/config') {
            if (++attempts === 1) return new Response(null, { status: 503 });
            return Response.json({ execution_mode: 'remote', remote_server_url: 'https://remote.example/team/' });
        }
        calls.push([url, options.method]);
        return new Response(null);
    });
    const { fetchApi } = await freshApi(t.name);
    await fetchApi('/api/runs/one/stop', { method: 'POST' });
    assert.equal(attempts, 2);
    assert.deepEqual(calls, [['https://remote.example/team/api/runs/one/stop', 'POST']]);
});

test('a configuration outage blocks an unresolved mutation and the next request can recover', async t => {
    const calls = [];
    let up = false;
    t.mock.method(globalThis, 'fetch', async url => {
        if (url === '/api/config') return up ? Response.json({ execution_mode: 'local' }) : new Response(null, { status: 503 });
        calls.push(url);
        return new Response(null);
    });
    const { fetchApi } = await freshApi(t.name);
    await assert.rejects(fetchApi('/api/runs/one/stop', { method: 'POST' }), /503/);
    assert.deepEqual(calls, []);
    up = true;
    await fetchApi('/api/runs/one');
    assert.deepEqual(calls, ['/api/runs/one']);
});

test('one aborted caller leaves shared discovery available to other requests', async t => {
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    const calls = [];
    t.mock.method(globalThis, 'fetch', async url => {
        calls.push(url);
        if (url === '/api/config') return pending;
        return new Response(null);
    });
    const { fetchApi } = await freshApi(t.name);
    const controller = new AbortController();
    const cancelled = fetchApi('/api/runs/one/stop', { method: 'POST', signal: controller.signal });
    const healthy = fetchApi('/api/runs/one');
    controller.abort();
    await assert.rejects(cancelled, { name: 'AbortError' });
    assert.deepEqual(calls, ['/api/config']);
    finish(Response.json({ execution_mode: 'remote', remote_server_url: '' }));
    await healthy;
    assert.deepEqual(calls, ['/api/config', '/api/runs/one']);
});

test('stalled discovery has a deadline and a later attempt can resolve the project route', async t => {
    const realTimer = setTimeout;
    t.mock.method(globalThis, 'setTimeout', (callback, delay, ...args) => realTimer(callback, Math.min(delay, 5), ...args));
    let attempts = 0;
    const calls = [];
    t.mock.method(globalThis, 'fetch', async (url, { signal }) => {
        if (url === '/api/config') {
            if (++attempts === 1) return new Promise((_, reject) => {
                signal.addEventListener('abort', () => reject(signal.reason), { once: true });
            });
            return Response.json({ execution_mode: 'remote', remote_server_url: '/project/' });
        }
        calls.push(url);
        return new Response(null);
    });
    const { fetchApi } = await freshApi(t.name);
    await fetchApi('/api/runs/one');
    assert.equal(attempts, 2);
    assert.deepEqual(calls, ['/project/api/runs/one']);
});
