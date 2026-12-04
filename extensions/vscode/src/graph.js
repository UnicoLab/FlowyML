'use strict';
const vscode = require('vscode');
const { studioPanel } = require('./webview');
const { collect, interpreter } = require('./python');

async function reveal(uri, line = 0) {
    const doc = await vscode.workspace.openTextDocument(uri);
    const point = doc.lineAt(Math.max(0, Math.min(line, doc.lineCount - 1))).range.start;
    const editor = await vscode.window.showTextDocument(doc, {
        preview: true,
        viewColumn: vscode.ViewColumn.One,
        selection: new vscode.Range(point, point),
    });
    editor.revealRange(new vscode.Range(point, point), vscode.TextEditorRevealType.InCenterIfOutsideViewport);
}

async function saved(ref) {
    const root = vscode.workspace.getWorkspaceFolder(vscode.Uri.file(ref.row.file));
    const dirty = vscode.workspace.textDocuments.filter(
        (d) =>
            d.isDirty &&
            d.uri.scheme === 'file' &&
            d.languageId === 'python' &&
            (d.uri.fsPath === ref.row.file ||
                (root && vscode.workspace.getWorkspaceFolder(d.uri)?.uri.toString() === root.uri.toString()))
    );
    if (!dirty.length) return true;
    if (
        (await vscode.window.showWarningMessage(
            'Save ' + dirty.length + ' modified Python file(s) before loading this pipeline?',
            'Save and Continue'
        )) !== 'Save and Continue'
    )
        return false;
    return (await Promise.all(dirty.map((d) => d.save()))).every(Boolean);
}

function registerGraph(ctx, explorer, log, command) {
    const panels = new Map();
    const script = ctx.asAbsolutePath('python/pipeline.py');
    async function prepare(arg) {
        const ref = await explorer.target(arg);
        if (!ref || !(await saved(ref))) return;
        const uri = vscode.Uri.file(ref.row.file);
        return { ref, uri, cwd: explorer.folder(uri), python: await interpreter(uri) };
    }
    async function show(arg) {
        const chosen = await prepare(arg);
        if (!chosen) return;
        const { ref, uri, python, cwd } = chosen;
        const key = JSON.stringify([uri.toString(), ref.symbol]);
        let view = panels.get(key);
        if (view) view.panel.reveal(view.panel.viewColumn);
        else {
            const panel = studioPanel(
                ctx,
                'flowyml.dag',
                ref.name + ' · DAG',
                vscode.ViewColumn.Beside,
                'graph'
            );
            view = { panel, ref, ready: false };
            panels.set(key, view);
            panel.onDidDispose(() => {
                view.abort?.abort();
                panels.delete(key);
            });
            panel.webview.onDidReceiveMessage(async (m) => {
                if (m?.action === 'ready') {
                    view.ready = true;
                    if (view.data) panel.webview.postMessage(view.data);
                }
                if (m?.action === 'source' && Number.isInteger(m.index)) {
                    const n = view.graph?.nodes[m.index];
                    if (n?.file)
                        await reveal(vscode.Uri.file(n.file), n.line).catch((e) =>
                            vscode.window.showErrorMessage(e.message)
                        );
                }
                if (m?.action === 'refresh') {
                    vscode.commands.executeCommand('flowyml.showDag', ref);
                }
            });
        }
        view.abort?.abort();
        const abort = (view.abort = new AbortController());
        const update = (data) => {
            if (!abort.signal.aborted) {
                view.data = data;
                if (view.ready) view.panel.webview.postMessage(data);
            }
        };
        update({ loading: ref.name });
        try {
            const graph = await collect(python, [script, 'graph', uri.fsPath, ref.symbol], {
                cwd,
                signal: abort.signal,
                log,
            });
            if (!abort.signal.aborted) {
                explorer.problems.set(
                    uri,
                    graph.errors.map(
                        (e) => new vscode.Diagnostic(new vscode.Range(ref.line, 0, ref.line, 1), e)
                    )
                );
                view.graph = graph;
                update({ graph });
            }
        } catch (e) {
            if (!abort.signal.aborted) update({ error: e.message, name: ref.name });
        }
        return view.data?.graph;
    }
    command('showDag', (arg) => show(arg));
    for (const [action, debug] of [
        ['runPipeline', false],
        ['debugPipeline', true],
    ]) {
        command(action, async (arg) => {
            const pick = await prepare(arg);
            if (!pick) return;
            const { ref, uri, cwd, python } = pick;
            const folder = vscode.workspace.getWorkspaceFolder(uri);
            const args = [debug ? 'debug' : 'run', uri.fsPath, ref.symbol];
            if (debug) {
                if (!vscode.extensions.getExtension('ms-python.debugpy')) {
                    vscode.window
                        .showErrorMessage(
                            'Install Python Debugger to debug FlowyML steps.',
                            'Open Python Debugger'
                        )
                        .then((choice) => {
                            if (choice) vscode.commands.executeCommand('extension.open', 'ms-python.debugpy');
                        });
                    return;
                }
                return vscode.debug.startDebugging(folder, {
                    type: 'debugpy',
                    request: 'launch',
                    name: 'FlowyML · ' + ref.name,
                    program: script,
                    python,
                    args,
                    cwd,
                    console: 'integratedTerminal',
                    justMyCode: false,
                });
            }
            const task = new vscode.Task(
                { type: 'flowyml', file: uri.fsPath, entrypoint: ref.symbol },
                folder || vscode.TaskScope.Global,
                ref.name,
                'FlowyML',
                new vscode.ProcessExecution(python, [script, ...args], { cwd }),
                []
            );
            task.presentationOptions = {
                reveal: vscode.TaskRevealKind.Always,
                panel: vscode.TaskPanelKind.Dedicated,
            };
            return vscode.tasks.executeTask(task);
        });
    }
    ctx.subscriptions.push({
        dispose() {
            for (const v of panels.values()) v.panel.dispose();
        },
    });
}
module.exports = { registerGraph, reveal };
