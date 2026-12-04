'use strict';
const vscode = require('vscode');
const path = require('node:path');
const { collect, interpreter, trusted } = require('./python');
const { readNotebook, hasNotebookFormat } = require('./format');
const { studioPanel } = require('./webview');

function registerLiveGraph(ctx, explorer, log, command) {
    const problems = vscode.languages.createDiagnosticCollection('FlowyML graph');
    let panel,
        timer,
        request,
        ready,
        target,
        result,
        current,
        message,
        dismissed,
        manualKey,
        origin,
        lastCursor;
    let watched = new Set(),
        scope = 0,
        generation = 0;

    function send(data) {
        message = data;
        if (ready && panel) panel.webview.postMessage(data);
    }
    function clear() {
        request?.abort();
        request = undefined;
        clearTimeout(timer);
        generation++;
        target = result = current = message = lastCursor = undefined;
        watched = new Set();
        problems.clear();
        if (panel) {
            const closing = panel;
            panel = undefined;
            closing.dispose();
        }
    }
    function activeSource() {
        const notebook = vscode.window.activeNotebookEditor?.notebook;
        if (notebook?.notebookType === 'flowyml.notebook') return notebook;
        const doc = vscode.window.activeTextEditor?.document;
        return doc?.uri.scheme === 'file' ? doc : undefined;
    }
    const keyOf = (doc) => doc && (doc.notebookType ? 'notebook:' : 'source:') + doc.uri.toString();
    function notebookPayload(doc) {
        const native = !!doc.notebookType;
        const cells = native
            ? doc.getCells().map((cell) => ({
                  type:
                      cell.kind === vscode.NotebookCellKind.Code && cell.document.languageId === 'python'
                          ? 'code'
                          : 'other',
                  name: cell.metadata.flowyml?.name,
                  text: cell.document.getText(),
                  document: cell.document,
              }))
            : [];
        if (!native) {
            const parsed = readNotebook(doc.getText());
            let line = parsed.prefix.split('\n').length - 1;
            for (const cell of parsed.cells) {
                line += cell.original.rawMarker.split('\n').length - 1;
                const start = line;
                line += cell.original.rawBody.split('\n').length - 1;
                cells.push({
                    type: cell.type,
                    name: cell.name,
                    text: cell.text,
                    line: start,
                    end: start + cell.text.split('\n').length - 1,
                });
            }
        }
        return cells;
    }
    function cursorNode() {
        const editor = vscode.window.activeTextEditor;
        const notebook = vscode.window.activeNotebookEditor;
        if (target?.notebookType && notebook?.notebook === target)
            return current?.nodes.find((n) => n.cell === notebook.selection.start);
        if (!editor || editor.document !== target) return;
        const line = editor.selection.active.line;
        return current?.nodes.find(
            (n) => n.file === editor.document.uri.fsPath && n.start <= line && line <= n.end
        );
    }
    function followCursor() {
        const node = cursorNode();
        if (node && node.name !== lastCursor && ready) panel?.webview.postMessage({ select: node.name });
        lastCursor = node?.name;
    }
    function display() {
        if (!result?.graphs?.length) return;
        current = result.graphs[scope];
        panel.title = current.name + ' · Live graph';
        const locations = new Map();
        for (const i of current.issues || []) {
            if (!i.file) continue;
            const uri = vscode.Uri.file(i.file);
            const severity = {
                error: vscode.DiagnosticSeverity.Error,
                warning: vscode.DiagnosticSeverity.Warning,
                information: vscode.DiagnosticSeverity.Information,
            }[i.severity];
            const diag = new vscode.Diagnostic(new vscode.Range(i.line, 0, i.line, 1), i.message, severity);
            diag.source = 'FlowyML graph';
            if (!locations.has(i.file)) locations.set(i.file, [uri, []]);
            locations.get(i.file)[1].push(diag);
        }
        problems.clear();
        problems.set([...locations.values()]);
        const cursor = cursorNode()?.name;
        send({
            graph: { ...current, scopes: result.graphs.map((g) => g.name), scope },
            select: cursor !== lastCursor ? cursor : undefined,
        });
        lastCursor = cursor;
    }
    async function jump(node) {
        if (!node || !target) return;
        if (target.notebookType && Number.isInteger(node.cell)) {
            const doc = target;
            const cell = doc.getCells().find((c) => c.document === result?.cells?.[node.cell]?.document);
            if (!cell) {
                await update(doc, true);
                return;
            }
            const range = new vscode.NotebookRange(cell.index, cell.index + 1);
            const editor = await vscode.window.showNotebookDocument(doc, {
                viewColumn: origin,
                preserveFocus: false,
                preview: false,
                selections: [range],
            });
            editor.selections = [range];
            editor.revealRange(range, vscode.NotebookEditorRevealType.InCenterIfOutsideViewport);
        } else if (node.file && Number.isInteger(node.line)) {
            const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(node.file));
            const point = doc.lineAt(Math.min(node.line, doc.lineCount - 1)).range.start;
            await vscode.window.showTextDocument(doc, {
                viewColumn: origin,
                selection: new vscode.Range(point, point),
                preserveFocus: false,
            });
        }
    }
    function ensurePanel(focus) {
        if (panel) {
            if (focus || (!panel.visible && activeSource() === target))
                panel.reveal(panel.viewColumn, !focus);
            return;
        }
        ready = false;
        const created = (panel = studioPanel(
            ctx,
            'flowyml.liveGraph',
            'FlowyML · Live graph',
            { viewColumn: vscode.ViewColumn.Beside, preserveFocus: !focus },
            'graph'
        ));
        created.onDidDispose(() => {
            if (panel !== created) return;
            dismissed = keyOf(target);
            manualKey = undefined;
            panel = undefined;
            clear();
        });
        created.webview.onDidReceiveMessage(async (m) => {
            if (panel !== created) return;
            try {
                if (m?.action === 'ready') {
                    ready = true;
                    if (message) created.webview.postMessage(message);
                } else if (m?.action === 'scope' && Number.isInteger(m.index) && result?.graphs?.[m.index]) {
                    scope = m.index;
                    display();
                } else if (m?.action === 'refresh' && target) await update(target);
                else if (m?.action === 'source' && Number.isInteger(m.index))
                    await jump(current?.nodes[m.index]);
                else if (m?.action === 'issue' && Number.isInteger(m.index))
                    await jump(current?.issues?.[m.index]);
                else if (m?.action === 'build' && current?.symbol && target && !target.notebookType) {
                    const row = await explorer.current(target);
                    const entry = row?.pipelines.find((p) => p.symbol === current?.symbol);
                    if (entry) await vscode.commands.executeCommand('flowyml.showDag', { row, ...entry });
                }
            } catch (e) {
                log.appendLine(String(e));
                vscode.window.showErrorMessage('FlowyML: ' + e.message);
            }
        });
    }
    async function update(doc, focus = false) {
        clearTimeout(timer);
        request?.abort();
        const pass = ++generation;
        if (!doc || doc.isClosed || !vscode.workspace.isTrusted) return;
        const key = keyOf(doc);
        const cfg = vscode.workspace.getConfiguration('flowyml', doc.uri);
        if (!focus && manualKey !== key && (!cfg.get('autoShowGraph', true) || dismissed === key)) return;
        const native = doc.notebookType === 'flowyml.notebook';
        const source = !native && doc.languageId === 'python' ? doc.getText() : '';
        const isNotebook =
            native ||
            /^(?:\uFEFF)?# \/\/\/ flowyml-notebook[ \t]*\r?$/m.test(source) ||
            (manualKey === key && hasNotebookFormat(source));
        if (
            !isNotebook &&
            !/(?:^|;)\s*(?:from\s+flowyml(?:\s|\.)|import\s+[^#;\n]*\bflowyml\b)/m.test(source)
        ) {
            if (target) clear();
            return;
        }
        const same = key === keyOf(target);
        if (!same) {
            // An older graph must never be shown under a different source filename.
            result = current = message = undefined;
            problems.clear();
            scope = 0;
            watched = new Set();
            if (panel) send({ reset: true, loading: path.basename(doc.uri.path) });
        }
        target = doc;
        const editor = native ? vscode.window.activeNotebookEditor : vscode.window.activeTextEditor;
        if (editor && (editor.document === doc || editor.notebook === doc)) origin = editor.viewColumn;
        const abort = (request = new AbortController());
        const cwd =
            vscode.workspace.getWorkspaceFolder(doc.uri)?.uri.fsPath ||
            (doc.uri.scheme === 'file' ? path.dirname(doc.uri.fsPath) : ctx.extensionPath);
        try {
            const python = await interpreter(doc.uri);
            if (pass !== generation) return;
            let response;
            if (isNotebook) {
                const cells = notebookPayload(doc);
                const input = JSON.stringify({
                    name: path.basename(doc.uri.path),
                    cells: cells.map(({ type, name, text }, index) => ({ type, name, text, index })),
                });
                const graph = await collect(python, ['-I', ctx.asAbsolutePath('python/cell_graph.py')], {
                    cwd,
                    input,
                    signal: abort.signal,
                    log,
                });
                if (!native)
                    for (const node of graph.nodes) {
                        node.file = doc.uri.fsPath;
                        node.line = cells[node.cell].line;
                        node.start = node.line;
                        node.end = cells[node.cell].end;
                        delete node.cell;
                    }
                response = { graphs: [{ ...graph, preview: true }], cells };
            } else {
                const buffers = Object.fromEntries(
                    vscode.workspace.textDocuments
                        .filter(
                            (d) =>
                                d.uri.scheme === 'file' &&
                                (d === doc ||
                                    (d.languageId === 'python' &&
                                        d.isDirty &&
                                        vscode.workspace.getWorkspaceFolder(d.uri)?.uri.toString() ===
                                            vscode.workspace.getWorkspaceFolder(doc.uri)?.uri.toString()))
                        )
                        .map((d) => [d.uri.fsPath, d.getText()])
                );
                response = await collect(
                    python,
                    ['-I', '-S', ctx.asAbsolutePath('python/source_preview.py')],
                    {
                        cwd,
                        input: JSON.stringify({ file: doc.uri.fsPath, root: cwd, buffers }),
                        signal: abort.signal,
                        log,
                    }
                );
            }
            if (pass !== generation || doc.isClosed) return;
            watched = new Set(response.files || []);
            if (response.error) {
                const line = response.line || 0;
                problems.clear();
                problems.set(vscode.Uri.file(response.file || doc.uri.fsPath), [
                    new vscode.Diagnostic(new vscode.Range(line, 0, line, 1), response.error),
                ]);
                ensurePanel(focus);
                send({ error: response.error, name: path.basename(doc.uri.path) });
                return;
            }
            if (!response.graphs.length) {
                clear();
                return;
            }
            const selected = current?.symbol;
            result = response;
            const previous = same && current ? response.graphs.findIndex((g) => g.symbol === selected) : -1;
            scope =
                previous >= 0
                    ? previous
                    : Math.max(
                          0,
                          response.graphs.findIndex((g) => g.nodes.length)
                      );
            ensurePanel(focus);
            display();
            return current;
        } catch (e) {
            if (pass !== generation || abort.signal.aborted) return;
            log.appendLine(String(e));
            if (panel || focus || isNotebook) {
                ensurePanel(focus);
                send({ error: e.message, name: path.basename(doc.uri.path) });
            }
        }
    }
    function schedule(doc) {
        if (!doc) return;
        clearTimeout(timer);
        request?.abort();
        generation++;
        timer = setTimeout(() => update(doc), 320);
    }
    function follow() {
        const doc = activeSource();
        if (!doc) return; // Keyboard focus can temporarily be in the graph or terminal.
        if (keyOf(doc) !== dismissed) dismissed = undefined;
        if (keyOf(doc) !== manualKey) manualKey = undefined;
        if (
            !vscode.workspace.getConfiguration('flowyml', doc.uri).get('autoShowGraph', true) &&
            keyOf(doc) !== manualKey
        ) {
            if (target) clear();
            return;
        }
        if (doc !== target || !request) schedule(doc);
        else if (panel && !panel.visible) panel.reveal(panel.viewColumn, true);
    }
    const refreshFile = (uri) => {
        if (target && watched.has(uri.fsPath)) schedule(activeSource() || target);
    };
    const watcher = vscode.workspace.createFileSystemWatcher('**/*.py');
    ctx.subscriptions.push(
        problems,
        watcher,
        watcher.onDidChange(refreshFile),
        watcher.onDidDelete(refreshFile),
        watcher.onDidCreate(refreshFile),
        vscode.window.onDidChangeActiveTextEditor(follow),
        vscode.window.onDidChangeActiveNotebookEditor(follow),
        vscode.window.onDidChangeTextEditorSelection(followCursor),
        vscode.window.onDidChangeNotebookEditorSelection(followCursor),
        vscode.workspace.onDidGrantWorkspaceTrust(follow),
        vscode.workspace.onDidChangeConfiguration((e) => {
            if (e.affectsConfiguration('flowyml.autoShowGraph')) {
                manualKey = dismissed = undefined;
                clear();
                follow();
            } else if (e.affectsConfiguration('flowyml.pythonPath') && target) schedule(target);
        }),
        vscode.workspace.onDidChangeTextDocument(({ document, contentChanges }) => {
            if (!contentChanges.length) return;
            if (document === activeSource()) schedule(document);
            else if (
                target &&
                (document === target ||
                    watched.has(document.uri.fsPath) ||
                    (target.notebookType && target.getCells().some((c) => c.document === document)))
            )
                schedule(activeSource() || target);
        }),
        vscode.workspace.onDidChangeNotebookDocument((e) => {
            if (e.notebook === target && (e.contentChanges.length || e.cellChanges.some((c) => c.document)))
                schedule(target);
        }),
        vscode.workspace.onDidCloseTextDocument((d) => {
            if (d === target) {
                clear();
                follow();
            }
        }),
        vscode.workspace.onDidCloseNotebookDocument((d) => {
            if (d === target) {
                clear();
                follow();
            }
        }),
        { dispose: clear }
    );
    function open(doc) {
        trusted();
        if (!doc) return;
        dismissed = undefined;
        manualKey = keyOf(doc);
        return update(doc, true);
    }
    command('showLiveGraph', () => open(activeSource() || target));
    command('showNotebookDag', (supplied) =>
        open(supplied?.notebookType ? supplied : vscode.window.activeNotebookEditor?.notebook)
    );
    follow();
}

module.exports = { registerLiveGraph };
