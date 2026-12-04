'use strict';

function fact(list, key, value) {
    const wrap = el('div');
    wrap.append(el('dt', key), el('dd', value));
    list.append(wrap);
}
function size(n) {
    if (n === null || n === undefined) return '';
    if (n < 1024) return n + ' B';
    const level = Math.min(3, Math.floor(Math.log(n) / Math.log(1024)));
    return Number((n / 1024 ** level).toFixed(1)) + ' ' + ['B', 'KiB', 'MiB', 'GiB'][level];
}
function profileFocus(container) {
    const node = document.activeElement;
    if (!container.contains(node) || !node.dataset.profileControl) return null;
    return { key: node.dataset.profileControl, start: node.selectionStart, end: node.selectionEnd };
}
function restoreProfileFocus(container, savedFocus) {
    if (!savedFocus) return false;
    const node = [...container.querySelectorAll('[data-profile-control]')].find(
        (n) => n.dataset.profileControl === savedFocus.key
    );
    if (!node) return false;
    node.focus({ preventScroll: true });
    if (Number.isInteger(savedFocus.start)) node.setSelectionRange(savedFocus.start, savedFocus.end);
    return true;
}
const inspectedSamples = new Map();
const columnQueries = new Map();
function curveCard(series, scope) {
    const figure = el('figure', undefined, 'curve');
    const points = series.points,
        first = points[0],
        last = points.at(-1);
    const xs = points.map((p) => p.x),
        ys = points.map((p) => p.y);
    const xMin = Math.min(...xs),
        xMax = Math.max(...xs),
        yMin = Math.min(...ys),
        yMax = Math.max(...ys);
    const chart = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    chart.setAttribute('viewBox', '0 0 220 54');
    chart.setAttribute('preserveAspectRatio', 'none');
    const key = JSON.stringify([scope, series.name]);
    chart.dataset.profileControl = 'sample:' + key;
    chart.setAttribute('role', 'slider');
    chart.setAttribute('tabindex', '0');
    chart.setAttribute('aria-label', 'Inspect ' + series.name + ' samples');
    chart.setAttribute('aria-valuemin', '1');
    chart.setAttribute('aria-valuemax', String(points.length));
    const guide = document.createElementNS(chart.namespaceURI, 'title');
    guide.textContent = 'Move to inspect a sample. Click to pin. Use arrow keys, Home and End to navigate.';
    chart.append(guide);
    function shape(tag, attrs) {
        const node = document.createElementNS(chart.namespaceURI, tag);
        for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
        chart.append(node);
        return node;
    }
    const x = (p) => (xMax === xMin ? 110 : 5 + (210 * (p.x - xMin)) / (xMax - xMin));
    const y = (p) => (yMax === yMin ? 27 : 48 - (42 * (p.y - yMin)) / (yMax - yMin));
    shape('path', { d: 'M5 6H215 M5 27H215 M5 48H215', class: 'gridline' });
    let area = '';
    for (let i = 0; i < points.length; i++) {
        const point = points[i],
            firstInSegment = i === 0 || point.segment !== points[i - 1].segment;
        if (firstInSegment) area += 'M' + x(point) + ' 48 ';
        area += 'L' + x(point) + ' ' + y(point) + ' ';
        if (i === points.length - 1 || point.segment !== points[i + 1].segment)
            area += 'L' + x(point) + ' 48 Z ';
    }
    shape('path', { d: area, class: 'sample-area' });
    shape('path', {
        d: points
            .map((p, i) => (i && p.segment === points[i - 1].segment ? 'L' : 'M') + x(p) + ' ' + y(p))
            .join(' '),
        class: 'series',
    });
    const ruler = shape('line', { y1: 4, y2: 49, class: 'sample-ruler' });
    const marker = shape('circle', { r: 3.2, class: 'last-point' });
    const caption = el('figcaption'),
        value = el('strong'),
        coordinate = el('small'),
        latest = el('button', 'Latest', 'quiet');
    latest.dataset.profileControl = 'latest:' + key;
    latest.setAttribute('aria-label', 'Return ' + series.name + ' to latest sample');
    const footer = el('div', undefined, 'sample-controls');
    caption.append(el('strong', series.name), value);
    footer.append(coordinate, latest);
    const range = el(
        'small',
        'Range ' +
            yMin +
            '–' +
            yMax +
            (series.count > points.length
                ? ' · ' + points.length + ' of ' + series.count + ' samples plotted'
                : '')
    );
    let index = points.length - 1,
        pinned = inspectedSamples.has(key);
    function show(i) {
        index = Math.max(0, Math.min(points.length - 1, i));
        const point = points[index],
            pos = x(point);
        ruler.setAttribute('x1', pos);
        ruler.setAttribute('x2', pos);
        marker.setAttribute('cx', pos);
        marker.setAttribute('cy', y(point));
        value.textContent = String(point.y);
        coordinate.textContent = series.axis + ' ' + point.x + ' · ' + (index + 1) + ' / ' + points.length;
        chart.setAttribute('aria-valuenow', String(index + 1));
        chart.setAttribute('aria-valuetext', series.axis + ' ' + point.x + ', ' + point.y);
        latest.disabled = !pinned;
        figure.classList.toggle('sample-pinned', pinned);
    }
    function pin(i) {
        pinned = true;
        show(i);
        inspectedSamples.set(key, { x: points[index].x, y: points[index].y });
    }
    function reset() {
        pinned = false;
        inspectedSamples.delete(key);
        show(points.length - 1);
    }
    function nearest(event) {
        const box = chart.getBoundingClientRect();
        const pos = ((event.clientX - box.left) * 220) / Math.max(1, box.width);
        let best = 0;
        for (let i = 1; i < points.length; i++)
            if (Math.abs(x(points[i]) - pos) < Math.abs(x(points[best]) - pos)) best = i;
        return best;
    }
    chart.onpointermove = (event) => {
        if (!pinned) show(nearest(event));
    };
    chart.onpointerleave = () => {
        if (!pinned) show(points.length - 1);
    };
    chart.onclick = (event) => {
        pin(nearest(event));
        chart.focus({ preventScroll: true });
    };
    chart.onkeydown = (event) => {
        const positions = {
            ArrowLeft: index - 1,
            ArrowDown: index - 1,
            ArrowRight: index + 1,
            ArrowUp: index + 1,
            Home: 0,
            End: points.length - 1,
            PageUp: index + 10,
            PageDown: index - 10,
        };
        if (event.key === 'Escape') reset();
        else if (Object.hasOwn(positions, event.key)) pin(positions[event.key]);
        else return;
        event.preventDefault();
    };
    latest.onclick = () => {
        reset();
        chart.focus({ preventScroll: true });
    };
    if (pinned) {
        const sample = inspectedSamples.get(key);
        const exact = points.findIndex((p) => p.x === sample.x && p.y === sample.y);
        if (exact >= 0) show(exact);
        else reset();
    } else reset();
    figure.append(caption, chart, footer, range);
    return figure;
}
function columnProfile(columns, scope) {
    const section = el('section', undefined, 'dataset-profile');
    section.append(el('h3', 'Column statistics'));
    const table = el('table', undefined, 'metrics'),
        header = table.createTHead().insertRow(),
        body = table.createTBody();
    const available = [
        ['name', 'Column'],
        ['type', 'Type'],
        ['count', 'Count'],
        ['missing', 'Missing'],
        ['mean', 'Mean'],
        ['std', 'Std. dev.'],
        ['min', 'Min'],
        ['median', 'Median'],
        ['max', 'Max'],
        ['unique', 'Unique'],
    ].filter(
        ([key]) =>
            key === 'name' || columns.some((c) => c[key] !== undefined && c[key] !== null && c[key] !== '')
    );
    const state = columnQueries.get(scope) || {
        query: '',
        sort: null,
        descending: false,
        limit: 30,
        selected: null,
    };
    columnQueries.set(scope, state);
    const filter = el('input');
    filter.dataset.profileControl = JSON.stringify([scope, 'filter']);
    filter.type = 'search';
    filter.className = 'column-filter';
    filter.placeholder = 'Filter columns';
    filter.setAttribute('aria-label', 'Filter dataset columns');
    filter.value = state.query;
    const info = el('small', undefined, 'muted column-count');
    info.setAttribute('role', 'status');
    const tools = el('div', undefined, 'profile-tools');
    tools.append(filter, info);
    const wrap = el('div', undefined, 'profile-table');
    wrap.append(table);
    const more = el('button', 'Show more columns', 'quiet'),
        details = el('div', undefined, 'column-inspector');
    const heads = new Map();
    for (const [key, label] of available) {
        const th = el('th'),
            button = el('button', label, 'quiet');
        th.scope = 'col';
        button.dataset.profileControl = JSON.stringify([scope, 'sort', key]);
        button.setAttribute('aria-label', 'Sort columns by ' + label);
        button.onclick = () => {
            state.descending = state.sort === key ? !state.descending : !['name', 'type'].includes(key);
            state.sort = key;
            state.limit = 30;
            render();
        };
        th.append(button);
        header.append(th);
        heads.set(key, th);
    }
    function inspect(c) {
        details.replaceChildren();
        details.hidden = !c;
        if (!c) return;
        details.append(el('strong', c.name), el('span', c.type || '', 'muted'));
        const facts = el('dl', undefined, 'artifact-facts');
        for (const [key, label] of available)
            if (!['name', 'type'].includes(key) && c[key] != null && c[key] !== '')
                fact(facts, label, String(c[key]));
        details.append(facts);
        if (!Number.isFinite(c.min) || !Number.isFinite(c.max) || c.min > c.max) return;
        const chart = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        chart.setAttribute('viewBox', '0 0 220 20');
        chart.setAttribute('role', 'img');
        chart.setAttribute('aria-label', c.name + ' ranges from ' + c.min + ' to ' + c.max);
        const line = document.createElementNS(chart.namespaceURI, 'path');
        line.setAttribute('d', 'M6 10H214 M6 6V14 M214 6V14');
        chart.append(line);
        for (const key of ['mean', 'median'])
            if (Number.isFinite(c[key]) && c[key] >= c.min && c[key] <= c.max) {
                const dot = document.createElementNS(chart.namespaceURI, 'circle');
                dot.setAttribute(
                    'cx',
                    c.max === c.min ? 110 : 6 + (208 * (c[key] - c.min)) / (c.max - c.min)
                );
                dot.setAttribute('cy', '10');
                dot.setAttribute('r', key === 'mean' ? '4' : '2');
                const title = document.createElementNS(chart.namespaceURI, 'title');
                title.textContent = key + ' ' + c[key];
                dot.append(title);
                chart.append(dot);
            }
        details.append(chart);
    }
    function render() {
        const term = state.query.trim().toLocaleLowerCase();
        const result = columns.filter((c) =>
            [c.name, c.type].some((v) =>
                String(v || '')
                    .toLocaleLowerCase()
                    .includes(term)
            )
        );
        if (state.sort)
            result.sort((a, b) => {
                const x = a[state.sort],
                    y = b[state.sort];
                if (x == null || x === '') return y == null || y === '' ? 0 : 1;
                if (y == null || y === '') return -1;
                const cmp =
                    typeof x === 'number' && typeof y === 'number'
                        ? x - y
                        : String(x).localeCompare(String(y), undefined, { numeric: true });
                return state.descending ? -cmp : cmp;
            });
        heads.forEach((th, key) => {
            if (key === state.sort)
                th.setAttribute('aria-sort', state.descending ? 'descending' : 'ascending');
            else th.removeAttribute('aria-sort');
        });
        body.replaceChildren();
        const sample = result.slice(0, state.limit);
        for (const c of sample) {
            const row = body.insertRow();
            for (const [key] of available) {
                const td = row.insertCell();
                if (key === 'name') {
                    const button = el('button', c.name, 'column-name');
                    button.dataset.profileControl = JSON.stringify([scope, 'column', c.name]);
                    button.setAttribute('aria-label', 'Inspect column ' + c.name);
                    button.setAttribute('aria-pressed', String(state.selected === c.name));
                    button.onclick = () => {
                        state.selected = state.selected === c.name ? null : c.name;
                        for (const peer of body.querySelectorAll('button'))
                            peer.setAttribute(
                                'aria-pressed',
                                String(peer === button && state.selected !== null)
                            );
                        inspect(state.selected === null ? null : c);
                    };
                    td.append(button);
                } else td.textContent = c[key] ?? '—';
            }
        }
        info.textContent = sample.length + ' / ' + columns.length;
        if (!result.length) {
            const td = body.insertRow().insertCell();
            td.colSpan = available.length;
            td.textContent = 'No matching columns.';
        }
        more.hidden = sample.length >= result.length;
        inspect(sample.find((c) => c.name === state.selected));
    }
    filter.oninput = () => {
        state.query = filter.value;
        state.limit = 30;
        render();
    };
    more.onclick = () => {
        state.limit += 30;
        render();
    };
    render();
    section.append(tools, details, wrap, more);
    return section;
}

function appendArtifactProfile(body, asset) {
    const facts = el('dl', undefined, 'artifact-facts');
    for (const [label, value] of [
        ['Producer', asset.step],
        ['Declared output', asset.output],
        ...asset.facts,
    ])
        if (value) fact(facts, label, value);
    if (facts.children.length) body.append(facts);
    if (asset.curves.length) {
        body.append(el('h3', 'Training history'));
        const charts = el('div', undefined, 'curves');
        for (const curve of asset.curves) charts.append(curveCard(curve, 'artifact:' + asset.key));
        body.append(charts);
    }
    if (asset.columns.length) body.append(columnProfile(asset.columns, asset.key));
    if (asset.value) body.append(el('pre', asset.value, 'asset-value'));
    if (!body.childElementCount) body.append(el('p', 'No additional metadata was recorded.', 'muted'));
}
