'use strict';
const { randomUUID } = require('node:crypto');

const header = /^# \/\/\/ flowyml-notebook[ \t]*\r?\n[\s\S]*?^# \/\/\/[ \t]*(?:\r?\n|$)/m;
const marker = /^# %%(?:[ \t]+\[(\w+)\])?(?:[ \t]+id=([^\s]+))?(?:[ \t]+"([^"\r\n]*)")?[ \t]*(?:\r?\n|$)/gm;
const freshId = () => randomUUID().slice(0, 8);

function hasNotebookFormat(source) {
    return (
        /^(?:\uFEFF)?# \/\/\/ flowyml-notebook[ \t]*\r?$/m.test(source) ||
        /^(?:\uFEFF)?# %%(?:[ \t]+(?:\[(?:code|markdown|sql)\]|id=|"|$)|[ \t]*\r?$)/m.test(source)
    );
}

function decodeBody(raw, type) {
    const lines = raw.replace(/\r\n/g, '\n').split('\n');
    while (lines.length && !lines.at(-1).trim()) lines.pop();
    if (type === 'code') {
        const code = lines.join('\n');
        return code.trim() === 'pass  # empty cell' ? '' : code;
    }
    return lines
        .filter((line) => type !== 'sql' || line.trim() !== '# %%sql')
        .map((line) => (line === '#' ? '' : line.replace(/^# /, '')))
        .join('\n');
}

function readNotebook(source) {
    if (source && !hasNotebookFormat(source)) {
        throw new Error('Choose a FlowyML notebook with a # %% cell marker or a FlowyML notebook header.');
    }
    const eol = source.includes('\r\n') ? '\r\n' : '\n';
    const bom = source.startsWith('\uFEFF') ? '\uFEFF' : '';
    const body = source.slice(bom.length);
    const match = header.exec(body);
    if (body.startsWith('# /// flowyml-notebook') && (!match || match.index !== 0)) {
        throw new Error('The notebook metadata header needs a closing # /// line.');
    }
    const headerText = match?.index === 0 ? match[0] : '';
    const rest = body.slice(headerText.length);
    const matches = [...rest.matchAll(marker)];
    const preamble = rest.slice(0, matches[0]?.index ?? rest.length);
    let prefix = bom + headerText;
    const cells = [];
    function add(type, id, name, rawMarker, rawBody) {
        const text = decodeBody(rawBody, type);
        cells.push({
            type,
            text,
            id: id || freshId(),
            name,
            original: { type, id, name, text, rawMarker, rawBody },
        });
    }
    if (preamble.trim()) add('code', '', '', '', preamble);
    else prefix += preamble;
    matches.forEach((m, i) => {
        const type = m[1] || 'code';
        if (!['code', 'markdown', 'sql'].includes(type))
            throw new Error('Unknown notebook cell type [' + type + '].');
        add(
            type,
            m[2] || '',
            m[3] || '',
            m[0],
            rest.slice(m.index + m[0].length, matches[i + 1]?.index ?? rest.length)
        );
    });
    return { prefix, eol, cells };
}

function writeNotebook({ prefix, eol = '\n', cells }) {
    let source = prefix ?? '# /// flowyml-notebook' + eol + '# version: 1' + eol + '# ///' + eol + eol;
    const taken = new Set();
    for (const cell of cells) {
        const old = cell.original;
        const id = cell.id && !taken.has(cell.id) ? cell.id : freshId();
        taken.add(id);
        const sameMarker =
            old &&
            old.type === cell.type &&
            old.name === cell.name &&
            (!old.id || old.id === id) &&
            (!cell.id || cell.id === id);
        // Keep identifiers, comments, empty cells, line endings and separators byte-for-byte on an unchanged save.
        let start = sameMarker
            ? old.rawMarker
            : '# %% [' +
              cell.type +
              '] id=' +
              id +
              (cell.name ? ' "' + cell.name.replace(/["\r\n]/g, ' ') + '"' : '') +
              eol;
        if (!start && source.trim() && !source.trimEnd().endsWith('# ///') && !old?.rawMarker) {
            start = '# %% [code] id=' + id + eol;
        }
        let content;
        if (sameMarker && cell.text === old.text) {
            content = old.rawBody;
        } else {
            const lines = cell.text.replace(/\r\n/g, '\n').split('\n');
            if (cell.type === 'code') content = lines.join(eol);
            else
                content =
                    (cell.type === 'sql' ? '# %%sql' + eol : '') +
                    lines.map((line) => (line ? '# ' + line : '#')).join(eol);
            content += eol + eol;
        }
        if (source && source !== '\uFEFF' && !source.endsWith('\n')) source += eol;
        if (start && !start.endsWith('\n') && content) start += eol;
        source += start + content;
    }
    return source;
}
module.exports = { readNotebook, writeNotebook, hasNotebookFormat, freshId };
