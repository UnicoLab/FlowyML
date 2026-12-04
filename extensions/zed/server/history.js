(() => {
    'use strict';
    const mode = document.body.dataset.page;
    const selection = new URLSearchParams(location.search);
    const anchor = (path, params = selection) => path + '?' + params.toString();
    const post = (data) => window.dispatchEvent(new MessageEvent('message', { data }));
    let model,
        state = {},
        timer;
    async function read(path) {
        const response = await fetch(path);
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Could not load the run.');
        return data;
    }
    async function loadRun() {
        clearTimeout(timer);
        try {
            model = FlowyRunModel.describeRun(await read(anchor('record.json')));
            const watching = FlowyRunModel.activeStatus(model.status);
            if (mode === 'run')
                post({
                    run: { ...model, hasDag: !!model.dag },
                    watching,
                    artifact: selection.get('artifact'),
                });
            else if (model.dag) post({ graph: model.dag });
            else post({ error: 'This run has no recorded DAG.' });
            if (watching) timer = setTimeout(loadRun, 3000);
        } catch (error) {
            post({ error: error.message });
        }
    }
    window.acquireVsCodeApi = function acquireVsCodeApi() {
        return {
            getState: () => state,
            setState: (value) => {
                state = value;
            },
            postMessage: async (message) => {
                const params = new URLSearchParams(selection);
                params.delete('artifact');
                if (message.action === 'ready' || message.action === 'refresh') return loadRun();
                if (message.action === 'dag') location.href = anchor('recorded', params);
                if (message.action === 'overview') location.href = anchor('run', params);
                if (message.action === 'artifact') {
                    params.set('artifact', message.key);
                    location.href = anchor('run', params);
                }
                if (message.action === 'logs') {
                    if (message.step) params.set('step', message.step);
                    location.href = anchor('logs', params);
                }
                if (message.action === 'json') {
                    params.set('full', '1');
                    window.open(anchor('record.json', params), '_blank', 'noopener');
                }
                if (message.action === 'copy') {
                    await navigator.clipboard.writeText(selection.get('run'));
                    post({ copied: true });
                }
                if (message.action === 'source') {
                    const node = model?.dag?.nodes?.[message.index];
                    const step = message.step || node?.stepName || node?.label;
                    const response = await fetch('action', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ action: 'stepSource', step }),
                    });
                    if (!response.ok) post({ error: 'Open the pipeline source in Zed to locate this step.' });
                }
            },
        };
    };
    if (mode === 'recent') {
        const status = document.querySelector('[role=status]');
        status.textContent = 'Loading runs…';
        read('runs.json')
            .then((rows) => {
                status.textContent = rows.length ? '' : 'No runs recorded in this workspace.';
                const list = document.querySelector('.history ul');
                for (const row of rows) {
                    const li = document.createElement('li'),
                        a = document.createElement('a'),
                        metadata = document.createElement('small');
                    a.textContent = row.pipeline_name || row.run_id;
                    a.href = anchor(
                        'run',
                        new URLSearchParams({ run: row.run_id, project: row.project || '' }),
                    );
                    metadata.textContent = [row.status, row.project, row.run_id].filter(Boolean).join(' · ');
                    li.append(a, metadata);
                    list.append(li);
                }
            })
            .catch((error) => {
                status.textContent = error.message;
            });
    }
    if (mode === 'logs') {
        const target = document.querySelector('pre');
        const status = document.querySelector('[role=status]');
        status.textContent = [selection.get('run'), selection.get('step')].filter(Boolean).join(' · ');
        const stream = new EventSource(anchor('worker-stream'));
        stream.onmessage = ({ data }) => {
            target.append(document.createTextNode(JSON.parse(data)));
            while (target.childNodes.length > 2000) target.firstChild.remove();
        };
        stream.addEventListener('done', () => {
            status.textContent += ' · finished';
            stream.close();
        });
        stream.onerror = () => {
            status.textContent += ' · disconnected';
            stream.close();
        };
        window.addEventListener('pagehide', () => stream.close());
    }
})();
