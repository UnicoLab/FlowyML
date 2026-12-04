'use strict';
const vscode = acquireVsCodeApi();
const get = (id) => document.getElementById(id);
const ns = 'http://www.w3.org/2000/svg';
const saved = vscode.getState()?.graphUI || {};
const card = { width: 196, height: 64, dx: 260, dy: 94, pad: 26 };
let artifactMode = saved.artifactMode ?? document.body.dataset.graphMode === 'artifacts',
    artifactView;
let graph,
    rows = [],
    byId = new Map(),
    edges = [],
    selected = saved.selected;
let width = 0,
    height = 0,
    zoom = saved.zoom || 1,
    fitting = !!saved.fitting,
    matches = [];
let vertical = false,
    ranks = 0,
    breadth = 0;
let pauseMotion = !!saved.pauseMotion,
    initialFit = saved.fitting === undefined,
    viewportBox,
    mapFrame;
get('find').value = saved.query || '';

function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
}
function svg(tag, attrs, parent) {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    parent.append(node);
    return node;
}
function glyph(name) {
    const icon = document.createElementNS(ns, 'svg');
    icon.setAttribute('class', 'icon');
    icon.setAttribute('aria-hidden', 'true');
    svg('use', { href: '#i-' + name }, icon);
    return icon;
}
function roleOf(row) {
    if (row.node.artifact) return 'artifact';
    if (!row.parents.length && row.children.length) return 'source';
    if (row.parents.length > 1) return 'merge';
    if (!row.children.length && row.parents.length) return 'output';
    if (row.children.length > 1) return 'branch';
    return 'step';
}
function roleName(role) {
    return role === 'step' && graph.unit === 'cell' ? 'Cell' : role.charAt(0).toUpperCase() + role.slice(1);
}
function sharedAssets(from, to) {
    if (to.node.inputProducers) {
        return to.node.inputs.filter((name) => to.node.inputProducers[name] === from.node.name);
    }
    return [...new Set(from.node.outputs.filter((name) => to.node.inputs.includes(name)))];
}
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
function updateMotion() {
    const body = document.body,
        button = get('motion');
    const system =
        reduced.matches ||
        ['vscode-reduce-motion', 'vscode-high-contrast', 'vscode-high-contrast-light'].some((c) =>
            body.classList.contains(c)
        );
    if (body.classList.contains('motion-off') !== pauseMotion)
        body.classList.toggle('motion-off', pauseMotion);
    const on = !system && !pauseMotion;
    button.disabled = system;
    button.setAttribute('aria-label', 'Animate connections');
    button.setAttribute('aria-pressed', String(on));
    button.title = system
        ? 'Graph motion is off in this appearance setting'
        : on
          ? 'Pause graph motion'
          : 'Resume graph motion';
    button.querySelector('use').setAttribute('href', on ? '#i-motion' : '#i-pause');
}
get('motion').onclick = () => {
    pauseMotion = !pauseMotion;
    updateMotion();
    remember();
};
reduced.addEventListener('change', updateMotion);
new MutationObserver(updateMotion).observe(document.body, { attributes: true, attributeFilter: ['class'] });
updateMotion();
function remember() {
    vscode.setState({
        ...vscode.getState(),
        graphUI: { artifactMode, selected, zoom, fitting, pauseMotion, query: get('find').value },
    });
}

function setZoom(value, fit = false) {
    const canvas = get('canvas'),
        old = zoom;
    fitting = fit;
    get('fit').setAttribute('aria-pressed', String(fit));
    zoom = value;
    get('zoom').textContent = Math.round(zoom * 100) + '%';
    get('minus').disabled = zoom <= 0.1;
    get('plus').disabled = zoom >= 2.5;
    Object.assign(get('sizer').style, { width: width * zoom + 'px', height: height * zoom + 'px' });
    get('stage').style.transform = 'scale(' + zoom + ')';
    if (fit) canvas.scrollTo(0, 0);
    else if (old !== zoom) {
        const halfW = canvas.clientWidth / 2,
            halfH = canvas.clientHeight / 2;
        canvas.scrollTo(
            ((canvas.scrollLeft + halfW) * zoom) / old - halfW,
            ((canvas.scrollTop + halfH) * zoom) / old - halfH
        );
    }
    queueMap();
    remember();
}
function fit() {
    const canvas = get('canvas');
    if (width && height && canvas.clientWidth && canvas.clientHeight)
        setZoom(Math.min(1, canvas.clientWidth / width, canvas.clientHeight / height), true);
}
function reveal(row) {
    const canvas = get('canvas'),
        bounds = canvas.getBoundingClientRect(),
        rect = row.button.getBoundingClientRect();
    const move = (start, end, min, max) => (start < min ? start - min : Math.max(0, end - max));
    canvas.scrollBy(
        move(rect.left, rect.right, bounds.left + 8, bounds.right - 8),
        move(rect.top, rect.bottom, bounds.top + 8, bounds.bottom - 8)
    );
}
function artifactStyle(type) {
    const kind = String(type).toLowerCase();
    return ['dataset', 'model', 'metrics', 'variable'].includes(kind) ? kind : 'artifact';
}
function artifactIcon(kind) {
    return { dataset: 'source', model: 'model', metrics: 'activity', variable: 'step' }[kind] || 'output';
}
function relatedSteps(title, neighbors) {
    if (!neighbors.length) return null;
    const section = el('section'),
        list = el('ul', undefined, 'peers');
    section.append(el('h3', title), list);
    for (const neighbor of neighbors) {
        const item = el('li'),
            button = el('button', neighbor.node.label || neighbor.node.name);
        button.dataset.peer = neighbor.node.name;
        button.onclick = () => select(neighbor, { focus: true, reveal: true });
        item.append(button);
        list.append(item);
    }
    return section;
}
function fitLineage(row) {
    const path = [row, ...row.parents, ...row.children];
    const left = Math.min(...path.map((n) => n.x)),
        top = Math.min(...path.map((n) => n.y));
    const right = Math.max(...path.map((n) => n.x + card.width)),
        bottom = Math.max(...path.map((n) => n.y + card.height));
    const canvas = get('canvas');
    setZoom(
        Math.max(
            0.1,
            Math.min(
                1.35,
                canvas.clientWidth / (right - left + 36),
                canvas.clientHeight / (bottom - top + 36)
            )
        )
    );
    centerAt((right + left) / 2, (top + bottom) / 2);
}
function artifactDetail(row) {
    const a = row.node.artifact,
        pane = get('detail'),
        head = el('header');
    pane.dataset.role = 'artifact';
    pane.dataset.kind = artifactStyle(a.type);
    delete pane.dataset.state;
    const kind = el('span', undefined, 'node-kind');
    kind.append(glyph(artifactIcon(pane.dataset.kind)), document.createTextNode(a.type));
    head.append(kind, el('h2', row.node.label));
    if (a.declared?.description) head.append(el('p', a.declared.description));
    if (a.declared?.pythonType) head.append(el('code', a.declared.pythonType, 'artifact-type'));
    const fitPath = el('button', 'Fit artifact path', 'quiet');
    fitPath.prepend(glyph('fit'));
    fitPath.dataset.action = 'fit-artifact';
    fitPath.onclick = () => fitLineage(row);
    head.append(fitPath);
    pane.replaceChildren(head);
    if (!row.parents.length)
        pane.append(
            el(
                'p',
                a.origin === 'input'
                    ? 'Supplied by the pipeline caller.'
                    : a.candidates.length > 1
                      ? 'Multiple steps declare this name. The producer is ambiguous.'
                      : graph.unit === 'cell'
                        ? 'No earlier cell in this graph provides this variable.'
                        : 'No producer is visible in this graph.',
                'muted origin-note'
            )
        );
    for (const section of [
        relatedSteps('Produced by', row.parents),
        relatedSteps('Consumed by', row.children),
    ])
        if (section) pane.append(section);
    if (!row.children.length && row.parents.length)
        pane.append(el('p', 'Final output · no downstream consumer in this graph.', 'muted origin-note'));
    for (const record of a.records) {
        const section = el('section', undefined, 'inline-profile');
        section.append(el('h3', record.name));
        if (record.path || record.size != null)
            section.append(
                el('p', [record.path, size(record.size)].filter(Boolean).join(' · '), 'muted record-path')
            );
        const profile = el('div', undefined, 'asset-detail');
        appendArtifactProfile(profile, record);
        const open = el('button', 'Open in run overview', 'quiet asset-link');
        open.dataset.action = 'open:' + record.key;
        open.onclick = () => vscode.postMessage({ action: 'artifact', key: record.key });
        section.append(profile, open);
        pane.append(section);
    }
}
function setMode(expanded, target) {
    if (!graph) return;
    if (!expanded && byId.get(selected)?.node.artifact) {
        const row = byId.get(selected);
        selected = row.parents[0]?.node.name || row.children[0]?.node.name;
    }
    artifactMode = expanded;
    if (target) selected = target;
    render(graph);
    const current = byId.get(selected);
    if (current) reveal(current);
}
function tracePort(node, direction, name) {
    const target = artifactView.ports.get(node.name)?.[direction].get(name);
    if (target) setMode(true, target);
}
function detail(row) {
    if (row.node.artifact) {
        artifactDetail(row);
        return;
    }
    delete get('detail').dataset.kind;
    const node = row.node,
        head = el('header');
    const role = el('span', undefined, 'node-kind');
    role.append(glyph(row.role), document.createTextNode(roleName(row.role)));
    head.append(role, el('h2', node.label || node.name));
    if (node.group) head.append(el('p', node.group));
    if (node.file || Number.isInteger(node.cell)) {
        const jump = el('button', Number.isInteger(node.cell) ? 'Open cell' : 'Go to source', 'primary');
        jump.onclick = () => vscode.postMessage({ action: 'source', index: row.index });
        head.append(jump);
    }
    const pane = get('detail');
    pane.dataset.role = row.role;
    pane.replaceChildren(head);
    if (graph.execution) {
        pane.dataset.state = statusGroup(node.status) || 'idle';
        const status = el('span', statusLabel(node.status), 'execution-state');
        if (node.duration !== null) status.append(document.createTextNode(' · ' + duration(node.duration)));
        head.append(status);
        if (node.error) head.append(el('pre', node.error, 'execution-error'));
        if (node.stepName) {
            const actions = el('div', undefined, 'execution-actions');
            for (const [action, title] of [
                ['logs', 'Follow step logs'],
                ['source', 'Find source'],
            ]) {
                const button = el('button', title, action === 'logs' ? 'primary' : 'quiet');
                button.dataset.action = action;
                button.onclick = () => vscode.postMessage({ action, step: node.stepName });
                actions.append(button);
            }
            head.append(actions);
        }
    } else delete pane.dataset.state;
    const findings = graph.issues?.filter((issue) => issue.node === node.name) || [];
    if (findings.length) {
        const checks = el('section', undefined, 'node-checks');
        checks.append(el('h3', 'Connection checks'));
        for (const f of findings) checks.append(el('p', f.message));
        pane.append(checks);
    }
    const performance = [...(node.performance || [])];
    if (!graph.execution) {
        for (const [key, label] of [
            ['cpu', 'Requested CPU'],
            ['memory', 'Requested memory'],
            ['gpu', 'Requested GPU'],
        ]) {
            const value = node.resources?.[key];
            if (value != null)
                performance.push([label, typeof value === 'object' ? JSON.stringify(value) : String(value)]);
        }
    }
    if (performance.length || (node.cache != null && node.cache !== '')) {
        const section = el('section'),
            facts = el('dl', undefined, 'node-facts');
        section.append(el('h3', graph.execution ? 'Performance' : 'Step settings'));
        for (const [label, value] of [
            ...(node.cache != null && node.cache !== ''
                ? [
                      [
                          graph.execution ? 'Cache' : 'Cache policy',
                          node.cache === false ? 'Off' : node.cache === true ? 'On' : node.cache,
                      ],
                  ]
                : []),
            ...performance,
        ]) {
            facts.append(el('dt', label), el('dd', value));
        }
        section.append(facts);
        pane.append(section);
    }
    for (const [title, values] of [
        ['Upstream', row.parents],
        ['Downstream', row.children],
        ['Inputs', node.inputs],
        ['Outputs', node.outputs],
        ['Context parameters', node.contextParams || []],
    ]) {
        if (!values.length) continue;
        const section = el('section'),
            peers = title === 'Upstream' || title === 'Downstream';
        if (peers) section.dataset.relation = title.toLowerCase();
        section.append(el('h3', title));
        const list = el('ul', undefined, peers ? 'peers' : 'names');
        for (const value of values) {
            const item = el('li');
            if (peers) {
                const button = el('button', value.node.label || value.node.name);
                if (graph.execution && value.node.status)
                    button.append(el('small', statusLabel(value.node.status), 'peer-state'));
                button.dataset.peer = value.node.name;
                button.onclick = () => select(value, { reveal: true, focus: true });
                item.append(button);
                const assets = title === 'Upstream' ? sharedAssets(value, row) : sharedAssets(row, value);
                if (assets.length) item.append(el('code', assets.join(' · '), 'connection-names'));
            } else if (title === 'Context parameters') {
                item.append(el('code', value));
            } else {
                const trace = el('button', value, 'trace-port');
                trace.title = 'Trace ' + (title === 'Inputs' ? 'input ' : 'output ') + value;
                trace.setAttribute('aria-label', trace.title);
                trace.onclick = () => tracePort(node, title, value);
                item.append(trace);
                const artifacts =
                    node.artifacts?.filter((a) => a.direction === title && a.name === value) || [];
                if (artifacts.length) {
                    for (const a of artifacts) {
                        const button = el('button', 'Inspect', 'asset-link');
                        button.title = 'Inspect recorded artifact ' + value;
                        button.setAttribute('aria-label', button.title);
                        button.onclick = () => vscode.postMessage({ action: 'artifact', key: a.key });
                        item.append(button);
                    }
                }
            }
            list.append(item);
        }
        section.append(list);
        pane.append(section);
    }
}
function select(row, options = {}) {
    if (!row) return;
    selected = row.node.name;
    const peers = new Set([...row.parents, ...row.children]);
    get('stage').classList.toggle('tracing-artifact', !!row.node.artifact);
    for (const r of rows) {
        r.button.setAttribute('aria-pressed', String(r === row));
        r.button.classList.toggle('adjacent', peers.has(r));
        r.button.tabIndex = r === row ? 0 : -1;
        r.mini?.classList.toggle('selected', r === row);
        r.mini?.classList.toggle('traced', !!row.node.artifact && peers.has(r));
    }
    for (const { from, to, path, group } of edges) {
        const related = from === row || to === row;
        path.classList.toggle('related', related);
        group.setAttribute(
            'class',
            related ? 'link related ' + (to === row ? 'incoming' : 'outgoing') : 'link'
        );
        path.setAttribute(
            'marker-end',
            !related || group.dataset.route === 'inactive'
                ? 'url(#arrow)'
                : to === row
                  ? 'url(#incoming-arrow)'
                  : 'url(#outgoing-arrow)'
        );
    }
    detail(row);
    if (options.reveal) reveal(row);
    if (options.focus) row.button.focus({ preventScroll: true });
    showCount();
    remember();
}
function showCount() {
    const active = !!get('find').value.trim(),
        index = matches.findIndex((r) => r.node.name === selected);
    get('matches').textContent = !active
        ? ''
        : !matches.length
          ? 'No matches'
          : index < 0
            ? String(matches.length) + ' found'
            : index + 1 + ' / ' + matches.length;
    get('find-actions').hidden = !active || !matches.length;
    get('prev').disabled = get('next').disabled = matches.length <= 1;
}
function search(jump) {
    const query = get('find').value.trim().toLocaleLowerCase();
    matches = query ? rows.filter((row) => row.search.includes(query)) : [];
    const found = new Set(matches);
    for (const row of rows) row.button.classList.toggle('match', found.has(row));
    if (jump && matches.length) select(matches[0], { reveal: true });
    else showCount();
    remember();
}
function cycle(direction) {
    if (!matches.length) return;
    const index = matches.findIndex((row) => row.node.name === selected);
    const next =
        index < 0
            ? direction > 0
                ? 0
                : matches.length - 1
            : (index + direction + matches.length) % matches.length;
    select(matches[next], { reveal: true });
}
function verticalFitsBetter() {
    const canvas = get('canvas'),
        w = canvas.clientWidth,
        h = canvas.clientHeight;
    if (!ranks || !w || !h || w >= 680) return false;
    const availableScale = (columns, levels, dx, dy) =>
        Math.min(
            w / (2 * card.pad + card.width + (columns - 1) * dx),
            h / (2 * card.pad + card.height + (levels - 1) * dy)
        );
    return availableScale(breadth, ranks, 224, 108) > availableScale(ranks, breadth, card.dx, card.dy) * 1.1;
}
function edgePath(parent, row) {
    const lane = row.detours.get(parent);
    if (lane !== undefined) {
        const u1 = vertical ? parent.y + card.height : parent.x + card.width;
        const u2 = (vertical ? row.y : row.x) - 4;
        const v1 = vertical ? parent.x + card.width / 2 : parent.y + card.height / 2;
        const v2 = vertical ? row.x + card.width / 2 : row.y + card.height / 2;
        const point = (u, v) => (vertical ? v + ' ' + u : u + ' ' + v);
        return [
            'M' + point(u1, v1),
            'Q' + point(u1 + 18, v1) + ' ' + point(u1 + 18, v1 + 14),
            'L' + point(u1 + 18, lane - 10),
            'Q' + point(u1 + 18, lane) + ' ' + point(u1 + 30, lane),
            'L' + point(u2 - 30, lane),
            'Q' + point(u2 - 18, lane) + ' ' + point(u2 - 18, lane - 10),
            'L' + point(u2 - 18, v2 + 14),
            'Q' + point(u2 - 18, v2) + ' ' + point(u2, v2),
        ].join(' ');
    }
    if (vertical) {
        const x1 = parent.x + card.width / 2,
            x2 = row.x + card.width / 2,
            y1 = parent.y + card.height,
            y2 = row.y - 4;
        return (
            'M' +
            x1 +
            ' ' +
            y1 +
            ' C' +
            x1 +
            ' ' +
            (y1 + 24) +
            ', ' +
            x2 +
            ' ' +
            (y2 - 24) +
            ', ' +
            x2 +
            ' ' +
            y2
        );
    }
    const x1 = parent.x + card.width,
        x2 = row.x - 4,
        y1 = parent.y + card.height / 2,
        y2 = row.y + card.height / 2;
    return (
        'M' + x1 + ' ' + y1 + ' C' + (x1 + 39) + ' ' + y1 + ', ' + (x2 - 39) + ' ' + y2 + ', ' + x2 + ' ' + y2
    );
}
function layout(data) {
    rows = data.nodes.map((node, index) => ({
        node,
        index,
        parents: [],
        children: [],
        col: 0,
        depth: 0,
        detours: new Map(),
        search: [
            node.label,
            node.artifact ? '' : node.name,
            node.group,
            node.status,
            node.artifact?.type,
            node.artifact?.declared?.description,
            node.artifact?.declared?.pythonType,
            ...node.inputs,
            ...node.outputs,
            ...(node.contextParams || []),
        ]
            .filter(Boolean)
            .join('\n')
            .toLocaleLowerCase(),
    }));
    byId = new Map(rows.map((row) => [row.node.name, row]));
    for (const row of rows) {
        for (const id of row.node.dependencies) {
            const parent = byId.get(id);
            if (parent) {
                row.parents.push(parent);
                parent.children.push(row);
            }
        }
    }
    const ready = rows.filter((row) => !row.parents.length),
        remaining = rows.map((row) => row.parents.length);
    let last = 0;
    for (let i = 0; i < ready.length; i++) {
        const row = ready[i];
        last = Math.max(last, row.col + 1);
        for (const child of row.children) {
            child.col = Math.max(child.col, row.col + 1);
            if (--remaining[child.index] === 0) ready.push(child);
        }
    }
    // Keep invalid/cyclic SDK graphs inspectable in a final column.
    const counts = new Map();
    for (const row of rows) {
        if (remaining[row.index]) row.col = last;
        row.depth = counts.get(row.col) || 0;
        counts.set(row.col, row.depth + 1);
    }
    ranks = rows.reduce((n, r) => Math.max(n, r.col + 1), 0);
    breadth = rows.reduce((n, r) => Math.max(n, r.depth + 1), 0);
    vertical = verticalFitsBetter();
    get('stage').classList.toggle('vertical', vertical);
    for (const row of rows) {
        const centered = row.depth + (breadth - counts.get(row.col)) / 2;
        row.x = card.pad + (vertical ? centered * 224 : row.col * card.dx);
        row.y = card.pad + (vertical ? row.col * 108 : centered * card.dy);
    }
    width = rows.reduce((n, r) => Math.max(n, r.x + card.width + card.pad), 0);
    height = rows.reduce((n, r) => Math.max(n, r.y + card.height + card.pad), 0);
    // Give long connections a clear lane beyond the cards they would otherwise pass through.
    const lanes = [];
    const base = vertical ? width : height;
    for (const row of rows) {
        for (const parent of row.parents) {
            if (row.col - parent.col < 2) continue;
            const side = (r) => (vertical ? r.x : r.y);
            const extent = vertical ? card.width : card.height;
            const low = Math.min(side(row), side(parent)) + extent / 2;
            const high = Math.max(side(row), side(parent)) + extent / 2;
            if (
                !rows.some(
                    (r) =>
                        r.col > parent.col &&
                        r.col < row.col &&
                        side(r) < high + 8 &&
                        side(r) + extent > low - 8
                )
            )
                continue;
            let lane = lanes.findIndex((spans) =>
                spans.every(([start, end]) => row.col < start || parent.col > end)
            );
            if (lane < 0) lane = lanes.push([]) - 1;
            lanes[lane].push([parent.col, row.col]);
            row.detours.set(parent, base + 14 * lane);
        }
    }
    if (lanes.length) {
        const extra = card.pad + 14 * (lanes.length - 1);
        if (vertical) width += extra;
        else height += extra;
    }
}
function render(data) {
    graph = data;
    artifactView = artifactGraph(data);
    get('mode-steps').setAttribute('aria-pressed', String(!artifactMode));
    get('mode-artifacts').setAttribute('aria-pressed', String(artifactMode));
    get('mode-steps').querySelector('span').textContent = data.unit === 'cell' ? 'Cells' : 'Steps';
    get('mode-artifacts').querySelector('span').textContent =
        data.unit === 'cell' ? 'Variables' : 'Artifacts';
    document.body.dataset.view = data.preview ? 'preview' : data.execution ? 'execution' : 'definition';
    const stage = get('stage'),
        canvasFocused = stage.contains(document.activeElement),
        focusedDetail = get('detail').contains(document.activeElement) ? document.activeElement : null;
    const previousControl = profileFocus(get('detail'));
    const isCell = data.unit === 'cell',
        type = isCell ? 'cell' : 'step';
    get('back').hidden = !data.execution;
    get('build').hidden = !(data.preview && data.symbol);
    const scopes = data.scopes || [];
    const scope = get('scope');
    scope.hidden = scopes.length < 2;
    scope.replaceChildren(
        ...scopes.map((s, index) => {
            const option = el('option', s);
            option.value = String(index);
            return option;
        })
    );
    scope.value = String(data.scope || 0);
    const issues = data.issues || [];
    get('checks').hidden = !issues.length;
    get('check-count').textContent = issues.length + (issues.length === 1 ? ' finding' : ' findings');
    get('check-list').replaceChildren(
        ...issues.map((issue, index) => {
            const item = el('li');
            const button = el('button', issue.severity + ' · ' + issue.message, 'quiet');
            button.onclick = () => {
                if (issue.node) select(byId.get(issue.node), { reveal: true });
                vscode.postMessage({ action: 'issue', index });
            };
            item.append(button);
            return item;
        })
    );
    get('refresh').title = data.execution ? 'Reload the recorded run' : 'Rebuild the graph';
    get('find').placeholder = data.execution
        ? 'Find a step, status or asset'
        : isCell
          ? 'Find a cell or variable'
          : 'Find a step or asset';
    get('find').setAttribute(
        'aria-label',
        data.execution ? 'Find a step, status or asset' : 'Find a node or asset'
    );
    get('title').textContent = data.name;
    get('errors').textContent = data.errors.join('\n');
    stage.replaceChildren();
    get('detail').replaceChildren();
    edges = [];
    layout(artifactMode ? artifactView : data);
    const total = data.nodes.reduce((n, row) => n + row.dependencies.length, 0);
    get('status').textContent =
        (data.execution
            ? 'Run · ' + statusLabel(data.runStatus) + ' · '
            : data.preview
              ? 'Source preview · '
              : '') +
        data.nodes.length +
        ' ' +
        type +
        (data.nodes.length === 1 ? '' : 's') +
        ' · ' +
        total +
        (total === 1 ? ' dependency' : ' dependencies') +
        (artifactMode
            ? ' · ' +
              artifactView.count +
              ' ' +
              (isCell ? 'variable' : 'artifact') +
              (artifactView.count === 1 ? '' : 's')
            : '');
    get('empty').hidden = !!rows.length;
    get('empty').textContent = isCell
        ? 'No Python cells to show.'
        : data.preview
          ? 'No step declarations could be resolved in this view.'
          : 'This pipeline has no steps.';
    Object.assign(stage.style, { width: width + 'px', height: height + 'px' });
    const drawing = svg('svg', { width, height, class: 'wires', 'aria-hidden': 'true' }, stage),
        defs = svg('defs', {}, drawing);
    for (const id of ['arrow', 'incoming-arrow', 'outgoing-arrow']) {
        const marker = svg(
            'marker',
            { id, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 5, markerHeight: 5, orient: 'auto' },
            defs
        );
        svg('path', { d: 'M0 0 L10 5 L0 10 z', class: 'arrow ' + id.split('-')[0] }, marker);
    }
    for (const row of rows) {
        for (const parent of row.parents) {
            const group = svg('g', { class: 'link' }, drawing),
                d = edgePath(parent, row);
            if (row.detours.has(parent)) group.dataset.detour = 'true';
            if (data.execution && !artifactMode) {
                const next = statusGroup(row.node.status);
                group.dataset.route =
                    ['good', 'cached'].includes(statusGroup(parent.node.status)) && next
                        ? next === 'live'
                            ? 'active'
                            : 'recorded'
                        : 'inactive';
            }
            const path = svg('path', { d, class: 'edge' }, group);
            svg('path', { d, class: 'flow-line', pathLength: 100 }, group);
            const assets = sharedAssets(parent, row);
            if (!artifactMode && assets.length) {
                const mid = path.getPointAtLength(path.getTotalLength() / 2);
                const label = svg(
                    'text',
                    { x: mid.x, y: mid.y - 5, class: 'asset-label', 'text-anchor': 'middle' },
                    group
                );
                const first = assets[0],
                    limit = vertical ? 18 : 10;
                label.textContent =
                    (first.length > limit ? first.slice(0, limit - 1) + '…' : first) +
                    (assets.length > 1 ? ' +' + (assets.length - 1) : '');
                svg('title', {}, group).textContent = assets.join(', ');
                if (assets.length === 1) {
                    label.classList.add('trace-label');
                    label.onclick = () => tracePort(parent.node, 'Outputs', first);
                }
            }
            edges.push({ from: parent, to: row, path, group });
        }
        const n = row.node,
            button = (row.button = el('button', undefined, 'node'));
        button.classList.toggle('root', !row.parents.length);
        button.classList.toggle('leaf', !row.children.length);
        Object.assign(button.style, { left: row.x + 'px', top: row.y + 'px' });
        row.role = roleOf(row);
        button.dataset.role = row.role;
        button.title = (n.label || n.name) + ' · ' + roleName(row.role);
        const findings = issues.filter((issue) => issue.node === n.name);
        if (findings.length) {
            const mark = el('span', '!', 'finding');
            mark.setAttribute('aria-label', findings.length + ' graph findings');
            button.append(mark);
            button.title += '\n' + findings.map((f) => f.message).join('\n');
        }
        let subtitle = n.outputs.length ? n.outputs.join(' · ') : n.group || 'No outputs';
        if (data.execution && !n.artifact) {
            button.dataset.state = statusGroup(n.status) || 'idle';
            subtitle = statusLabel(n.status) + (n.duration === null ? '' : ' · ' + duration(n.duration));
            button.title += ' · ' + subtitle;
        }
        const tile = el('span', undefined, 'node-icon'),
            copy = el('span', undefined, 'node-copy');
        if (n.artifact) {
            button.dataset.kind = artifactStyle(n.artifact.type);
            const context = !row.parents.length
                ? n.artifact.origin === 'input'
                    ? 'Pipeline input'
                    : 'Unresolved input'
                : !row.children.length
                  ? 'Final output'
                  : row.children.length + (row.children.length === 1 ? ' consumer' : ' consumers');
            subtitle = n.artifact.type + ' · ' + context;
            button.title = [n.label, subtitle, n.artifact.declared?.description].filter(Boolean).join(' · ');
        }
        tile.append(glyph(n.artifact ? artifactIcon(button.dataset.kind) : row.role));
        copy.append(el('strong', n.label || n.name), el('small', subtitle));
        button.append(tile, copy);
        button.onclick = () => select(row);
        button.onkeydown = (e) => {
            let next;
            if (e.key === (vertical ? 'ArrowUp' : 'ArrowLeft')) next = row.parents[0];
            else if (e.key === (vertical ? 'ArrowDown' : 'ArrowRight')) next = row.children[0];
            else if (
                e.key === (vertical ? 'ArrowLeft' : 'ArrowUp') ||
                e.key === (vertical ? 'ArrowRight' : 'ArrowDown')
            ) {
                const offset = e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 1;
                next = rows.find((r) => r.col === row.col && r.depth === row.depth + offset);
            } else return;
            e.preventDefault();
            select(next, { focus: true, reveal: true });
        };
        stage.append(button);
    }
    const map = get('map');
    map.replaceChildren();
    map.setAttribute('viewBox', '0 0 ' + Math.max(1, width) + ' ' + Math.max(1, height));
    for (const row of rows) {
        row.mini = svg(
            'rect',
            {
                x: row.x,
                y: row.y,
                width: card.width,
                height: card.height,
                rx: 9,
                class: 'map-node ' + row.role,
            },
            map
        );
        if (row.button.dataset.state) row.mini.dataset.state = row.button.dataset.state;
        if (row.button.dataset.kind) row.mini.dataset.kind = row.button.dataset.kind;
    }
    viewportBox = svg('rect', { class: 'map-window' }, map);
    if (initialFit && data.preview && rows.length) {
        const canvas = get('canvas');
        fitting = Math.min(canvas.clientWidth / width, canvas.clientHeight / height) >= 0.65;
        initialFit = false;
    }
    if (fitting && rows.length) fit();
    else setZoom(zoom);
    search(false);
    const previous = byId.get(selected);
    const alert =
        data.execution &&
        (rows.find((r) => r.button.dataset.state === 'bad') ||
            rows.find((r) => r.button.dataset.state === 'live'));
    select(previous || matches[0] || alert || rows[0], {
        focus: canvasFocused,
        reveal: !previous && !!alert,
    });
    if (focusedDetail && !restoreProfileFocus(get('detail'), previousControl)) {
        const { action, peer } = focusedDetail.dataset;
        const next = [...get('detail').querySelectorAll('button')].find(
            (b) => (action && b.dataset.action === action) || (peer && b.dataset.peer === peer)
        );
        next?.focus({ preventScroll: true });
    }
}
function updateMap() {
    const canvas = get('canvas'),
        mini = get('minimap');
    const overflow =
        !!rows.length &&
        (canvas.scrollWidth > canvas.clientWidth + 2 || canvas.scrollHeight > canvas.clientHeight + 2);
    mini.hidden = !overflow;
    canvas.classList.toggle('pannable', overflow);
    if (!overflow || !viewportBox) return;
    const rect = get('stage').getBoundingClientRect(),
        view = canvas.getBoundingClientRect();
    const x = Math.max(0, (view.left - rect.left) / zoom),
        y = Math.max(0, (view.top - rect.top) / zoom);
    for (const [key, val] of Object.entries({
        x,
        y,
        width: Math.max(0, Math.min(width - x, canvas.clientWidth / zoom)),
        height: Math.max(0, Math.min(height - y, canvas.clientHeight / zoom)),
    }))
        viewportBox.setAttribute(key, val);
}
function queueMap() {
    if (!mapFrame)
        mapFrame = requestAnimationFrame(() => {
            mapFrame = undefined;
            updateMap();
        });
}
const canvas = get('canvas'),
    mini = get('minimap');
canvas.addEventListener('scroll', queueMap, { passive: true });
let drag;
canvas.onpointerdown = (e) => {
    if (
        e.button !== 0 ||
        !e.isPrimary ||
        e.pointerType === 'touch' ||
        e.target.closest('button, .trace-label') ||
        !canvas.classList.contains('pannable')
    )
        return;
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, left: canvas.scrollLeft, top: canvas.scrollTop };
    canvas.setPointerCapture(e.pointerId);
    canvas.classList.add('dragging');
    e.preventDefault();
};
canvas.onpointermove = (e) => {
    if (drag?.id === e.pointerId)
        canvas.scrollTo(drag.left + drag.x - e.clientX, drag.top + drag.y - e.clientY);
};
canvas.onlostpointercapture = () => {
    drag = undefined;
    canvas.classList.remove('dragging');
};
function centerAt(x, y) {
    const view = canvas.getBoundingClientRect(),
        stage = get('stage').getBoundingClientRect();
    canvas.scrollBy(
        stage.left + x * zoom - view.left - canvas.clientWidth / 2,
        stage.top + y * zoom - view.top - canvas.clientHeight / 2
    );
}
mini.onclick = (e) => {
    if (!e.detail) {
        const row = byId.get(selected);
        if (row) centerAt(row.x + card.width / 2, row.y + card.height / 2);
        return;
    }
    const matrix = get('map').getScreenCTM();
    if (!matrix) return;
    const point = new DOMPoint(e.clientX, e.clientY).matrixTransform(matrix.inverse());
    centerAt(point.x, point.y);
};
mini.onkeydown = (e) => {
    const moves = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    if (moves[e.key]) {
        e.preventDefault();
        const [x, y] = moves[e.key];
        canvas.scrollBy((x * canvas.clientWidth) / 2, (y * canvas.clientHeight) / 2);
    }
};
get('find').oninput = () => search(true);
get('find').onkeydown = (e) => {
    if (e.key === 'Enter') {
        e.preventDefault();
        cycle(e.shiftKey ? -1 : 1);
    }
    if (e.key === 'Escape') {
        e.preventDefault();
        get('find').value = '';
        search(false);
    }
};
document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' && !e.altKey && !e.shiftKey) {
        e.preventDefault();
        get('find').focus();
        get('find').select();
    }
});
get('mode-steps').onclick = () => setMode(false);
get('mode-artifacts').onclick = () => setMode(true);
get('next').onclick = () => cycle(1);
get('prev').onclick = () => cycle(-1);
get('minus').onclick = () => setZoom(Math.max(0.1, +(zoom - 0.15).toFixed(2)));
get('plus').onclick = () => setZoom(Math.min(2.5, +(zoom + 0.15).toFixed(2)));
get('zoom').onclick = () => setZoom(1);
get('fit').onclick = fit;
get('scope').onchange = () => vscode.postMessage({ action: 'scope', index: Number(get('scope').value) });
get('build').onclick = () => vscode.postMessage({ action: 'build' });
get('back').onclick = () => vscode.postMessage({ action: 'overview' });
get('refresh').onclick = () => vscode.postMessage({ action: 'refresh' });
new ResizeObserver(() => {
    if (rows.length && verticalFitsBetter() !== vertical) render(graph);
    else if (fitting && rows.length) fit();
    queueMap();
}).observe(get('canvas'));
window.addEventListener('message', ({ data }) => {
    if (data.reset) {
        initialFit = true;
        graph = undefined;
        rows = [];
        edges = [];
        byId.clear();
        matches = [];
        selected = undefined;
        get('stage').replaceChildren();
        get('detail').replaceChildren();
        get('checks').hidden = get('scope').hidden = get('build').hidden = get('minimap').hidden = true;
        get('empty').hidden = true;
        get('find').value = '';
        showCount();
    }
    if (data.graph) render(data.graph);
    if (data.select !== undefined && !(data.graph && byId.get(selected)?.node.artifact))
        select(byId.get(data.select), { reveal: true });
    else if (!data.graph) {
        if (!graph) get('title').textContent = data.loading || data.name || 'Pipeline DAG';
        get('status').textContent = data.error
            ? graph
                ? 'Showing the previous graph'
                : 'Graph unavailable'
            : 'Building graph…';
        get('errors').textContent = data.error || '';
    }
});
vscode.postMessage({ action: 'ready', page: 'graph' });
