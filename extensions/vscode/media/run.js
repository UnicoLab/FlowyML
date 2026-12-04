'use strict';
const vscode = acquireVsCodeApi();
const get = (id) => document.getElementById(id);
const tabs = [...document.querySelectorAll('[role="tab"]')];
const saved = vscode.getState()?.runUI || {};
let tab = tabs.some((t) => t.dataset.tab === saved.tab) ? saved.tab : 'steps',
    run,
    lastContent;
const expanded = new Map(saved.expanded || []);
let failuresOnly = !!saved.failuresOnly;
const failed = (step) => !!step.error || ['error', 'failed', 'timed_out', 'aborted'].includes(step.status);
function remember() {
    vscode.setState({
        ...vscode.getState(),
        runUI: { tab, failuresOnly, expanded: [...expanded], assets: [...openAssets] },
    });
}
function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
}
function state(node, status) {
    const group = statusGroup(status);
    node.textContent = statusLabel(status);
    node.className = 'state ' + group;
    return group;
}
function time(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime())
        ? value
        : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
}

function steps(data) {
    const fragment = document.createDocumentFragment();
    if (!data.length)
        return el(
            'p',
            run.auditOnly
                ? 'This audit record has no step execution details.'
                : 'No steps have been recorded for this run.',
            'empty'
        );
    const longest = run.steps.reduce((n, step) => Math.max(n, step.duration || 0), 0);
    for (const step of data) {
        const row = el('details', undefined, 'step'),
            summary = el('summary'),
            badge = el('span'),
            body = el('div', undefined, 'step-body');
        row.dataset.state = state(badge, step.status);
        summary.dataset.step = step.name;
        const elapsed = el('span', undefined, 'duration muted');
        if (longest > 0 && step.duration !== null) {
            const meter = el('meter', undefined, badge.className.split(' ')[1]);
            meter.min = 0;
            meter.max = longest;
            meter.value = step.duration;
            meter.setAttribute('aria-hidden', 'true');
            elapsed.title = 'Duration relative to the longest recorded step';
            elapsed.append(meter);
        }
        elapsed.append(el('span', duration(step.duration)));
        summary.append(el('span', step.name, 'step-name'), badge, elapsed);
        if (step.error) body.append(el('pre', step.error, 'failure'));
        const info = el('dl', undefined, 'step-info');
        for (const [name, value] of [
            ['Inputs', step.inputs.join(', ')],
            ['Outputs', step.outputs.join(', ')],
            ['Group', step.group],
            ['Worker', step.worker],
            ['Cache', step.cache],
            ...step.performance,
            ['Retries', step.retries],
        ]) {
            if (value) fact(info, name, value);
        }
        if (info.children.length) body.append(info);
        const logs = el('button', 'Follow step logs');
        logs.dataset.step = step.name;
        logs.onclick = () => vscode.postMessage({ action: 'logs', step: step.name });
        logs.dataset.action = 'logs';
        const source = el('button', 'Find source', 'quiet');
        source.title = 'Find this step in the current workspace';
        source.dataset.step = step.name;
        source.dataset.action = 'source';
        source.onclick = () => vscode.postMessage({ action: 'source', step: step.name });
        const actions = el('div', undefined, 'step-actions');
        actions.append(logs, source);
        body.append(actions);
        row.append(summary, body);
        const initiallyOpen = expanded.get(step.name) ?? failed(step);
        row.open = initiallyOpen;
        row.ontoggle = () => {
            if (row.isConnected && (row.open !== initiallyOpen || expanded.has(step.name))) {
                expanded.set(step.name, row.open);
                remember();
            }
        };
        fragment.append(row);
    }
    return fragment;
}
function metrics(data) {
    if (!data.length) return el('p', 'No metrics have been recorded for this run.', 'empty');
    const table = el('table', undefined, 'metrics'),
        head = table.createTHead().insertRow(),
        body = table.createTBody();
    const columns = [['name', 'Metric']];
    if (data.some((r) => r.summary !== undefined)) columns.push(['summary', 'Summary']);
    if (data.some((r) => r.samples))
        columns.push(['latest', 'Latest sample'], ['step', 'At step'], ['samples', 'Samples']);
    for (const [key, title] of columns) {
        const th = el('th', title, key === 'name' ? '' : 'number');
        th.scope = 'col';
        head.append(th);
    }
    for (const item of data) {
        const row = body.insertRow();
        for (const [key] of columns) {
            const value = item[key];
            row.append(
                el(
                    'td',
                    value === undefined || value === null || value === '' ? '—' : value,
                    key === 'name' ? '' : 'number'
                )
            );
        }
    }
    const trends = data.filter((m) => m.trend);
    if (!trends.length) return table;
    const section = el('div', undefined, 'metric-overview'),
        charts = el('div', undefined, 'curves');
    for (const metric of trends) charts.append(curveCard(metric.trend, 'metric:' + run.id));
    section.append(charts, table);
    return section;
}
const openAssets = new Set(saved.assets || []);
function artifacts(data) {
    if (!data.length) return el('p', 'No artifacts have been recorded for this run.', 'empty');
    const list = el('div', undefined, 'asset-list');
    for (const asset of data) {
        const line = el('details', undefined, 'asset'),
            head = el('summary'),
            body = el('div', undefined, 'asset-detail');
        line.dataset.key = asset.key;
        head.append(
            el('strong', asset.name),
            el('span', [asset.type, asset.step, size(asset.size)].filter(Boolean).join(' · '), 'secondary')
        );
        if (asset.path) head.append(el('code', asset.path, 'muted'));
        line.append(head, body);
        function populate() {
            if (body.childElementCount) return;
            appendArtifactProfile(body, asset);
        }
        line.open = openAssets.has(asset.key);
        if (line.open) populate();
        line.ontoggle = () => {
            if (!line.isConnected) return;
            if (line.open) {
                populate();
                openAssets.add(asset.key);
            } else openAssets.delete(asset.key);
            remember();
        };
        list.append(line);
    }
    return list;
}
function renderTab() {
    if (!run) return;
    for (const button of tabs) {
        const key = button.dataset.tab;
        button.setAttribute('aria-selected', String(key === tab));
        button.tabIndex = key === tab ? 0 : -1;
        button.querySelector('.count').textContent = run[key].length;
    }
    const hasFailures = run.steps.some(failed);
    if (!hasFailures) failuresOnly = false;
    const filter = get('failures');
    filter.hidden = tab !== 'steps' || !hasFailures;
    filter.setAttribute('aria-pressed', String(failuresOnly));
    const collection = tab === 'steps' && failuresOnly ? run.steps.filter(failed) : run[tab];
    const content = get('content'),
        key = tab + JSON.stringify(collection);
    content.setAttribute('aria-labelledby', 'tab-' + tab);
    if (lastContent === key) return;
    lastContent = key;
    const focused = content.contains(document.activeElement) ? document.activeElement : null;
    const previousControl = profileFocus(content);
    const body = { steps, metrics, artifacts }[tab](collection);
    content.replaceChildren(body);
    if (!restoreProfileFocus(content, previousControl) && focused?.dataset.step) {
        const same = [...content.querySelectorAll('[data-step]')].find(
            (n) =>
                n.tagName === focused.tagName &&
                n.dataset.step === focused.dataset.step &&
                n.dataset.action === focused.dataset.action
        );
        (same || content).focus({ preventScroll: true });
    }
}
get('failures').onclick = () => {
    failuresOnly = !failuresOnly;
    remember();
    renderTab();
};
function selectTab(key) {
    tab = key;
    remember();
    renderTab();
}
tabs.forEach((button, index) => {
    button.onclick = () => selectTab(button.dataset.tab);
    button.onkeydown = (e) => {
        const i = { ArrowLeft: (index + 2) % 3, ArrowRight: (index + 1) % 3, Home: 0, End: 2 }[e.key];
        if (i === undefined) return;
        e.preventDefault();
        selectTab(tabs[i].dataset.tab);
        tabs[i].focus();
    };
});
function render(data) {
    run = data;
    get('dag').hidden = !run.hasDag;
    get('logs').disabled = run.auditOnly;
    get('logs').title = run.auditOnly
        ? 'This entry contains an audit record only.'
        : 'Stream job and worker output';
    get('run-title').textContent = run.title;
    document.body.dataset.state = state(get('run-status'), run.status);
    get('run-status').hidden = false;
    get('run-id').textContent = run.id;
    get('id-row').hidden = false;
    const facts = get('facts');
    facts.replaceChildren();
    for (const [key, value] of [
        ['Stack', run.stack],
        [
            'Cached steps',
            run.steps.length ? run.steps.filter((step) => step.cache).length + ' / ' + run.steps.length : '',
        ],
        ['Project', run.project],
        ['Environment', run.environment],
        ['Started', run.started && time(run.started)],
        ['Duration', run.duration !== null ? duration(run.duration) : ''],
    ]) {
        if (value) fact(facts, key, value);
    }
    facts.hidden = !facts.children.length;
    get('run-errors').textContent = [run.error, run.syncError && 'Sync error · ' + run.syncError]
        .filter(Boolean)
        .join('\n');
    get('overview').hidden = false;
    renderTab();
}
get('dag').onclick = () => vscode.postMessage({ action: 'dag' });
get('logs').onclick = () => vscode.postMessage({ action: 'logs' });
get('json').onclick = () => vscode.postMessage({ action: 'json' });
get('refresh').onclick = () => vscode.postMessage({ action: 'refresh' });
get('copy').onclick = () => vscode.postMessage({ action: 'copy' });
let copyTimer;
window.addEventListener('message', ({ data }) => {
    if (data.copied) {
        get('copy').textContent = 'Copied';
        get('copy').setAttribute('aria-label', 'Run ID copied');
        clearTimeout(copyTimer);
        copyTimer = setTimeout(() => {
            get('copy').textContent = 'Copy';
            get('copy').setAttribute('aria-label', 'Copy run ID');
        }, 1600);
        return;
    }
    if (data.title && !run) get('run-title').textContent = data.title;
    if (data.run) render(data.run);
    if (data.artifact && run?.artifacts.some((a) => a.key === data.artifact)) {
        openAssets.add(data.artifact);
        selectTab('artifacts');
        const record = [...get('content').querySelectorAll('details.asset')].find(
            (r) => r.dataset.key === data.artifact
        );
        if (record) {
            record.open = true;
            record.scrollIntoView({ block: 'nearest' });
            record.querySelector('summary').focus({ preventScroll: true });
        }
    }
    get('issue').textContent = data.error || '';
    get('activity').textContent = data.loading
        ? run
            ? 'Refreshing…'
            : 'Loading recorded run…'
        : data.error
          ? run
              ? 'Showing the last loaded record.'
              : 'Run details unavailable.'
          : data.watching
            ? 'Watching recorded status'
            : '';
});
vscode.postMessage({ action: 'ready', page: 'run' });
