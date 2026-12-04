'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { readNotebook, writeNotebook } = require('../src/format');
const source =
    '# /// flowyml-notebook\n# name: Data check\n# experiment: keep me\n# ///\n\n' +
    '# %% [code] id=a "Load"\nx = 2\n\n# %% [markdown] id=b\n# ## Results\n#\n# Notes\n\n' +
    '# %% [sql] id=c "Query"\n# %%sql\n# SELECT 1\n';
for (const [label, text] of [
    ['unix', source],
    ['windows', '\uFEFF' + source.replaceAll('\n', '\r\n')],
    ['implicit', 'import os\n\n# %%\nprint(os.name)'],
    ['header only', '# /// flowyml-notebook\n# ///\n'],
    ['marker after BOM', '\uFEFF# %%\nx = 2'],
    ['blank cells', '# %% [code]\npass  # empty cell\n\n# %%'],
]) {
    test('byte-exact round trip: ' + label, () => assert.equal(writeNotebook(readNotebook(text)), text));
}
test('editing one SQL cell preserves metadata, other cells and Python comments', () => {
    const n = readNotebook(source);
    n.cells[2].text = 'SELECT 2\nFROM items';
    const out = writeNotebook(n);
    assert.ok(out.startsWith(source.slice(0, source.indexOf('# SELECT 1'))));
    assert.deepEqual(
        readNotebook(out).cells.map((c) => [c.type, c.name, c.text]),
        n.cells.map((c) => [c.type, c.name, c.text])
    );
});
test('inserting and duplicating cells produces distinct reloadable IDs', () => {
    const n = readNotebook(source);
    n.cells.push({ ...n.cells[0] }, { type: 'markdown', text: 'Hi' });
    const rows = readNotebook(writeNotebook(n)).cells;
    assert.equal(new Set(rows.map((c) => c.id)).size, rows.length);
    assert.equal(rows.at(-1).text, 'Hi');
});
test('normal Python files and a broken header stay out of the notebook editor', () => {
    assert.throws(() => readNotebook('print(1)\n'), /Choose a FlowyML/);
    assert.throws(() => readNotebook('# /// flowyml-notebook\n# name: broken\n'), /closing/);
});
