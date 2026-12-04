'use strict';
const vscode = require('vscode');
const path = require('node:path');
const readline = require('node:readline');
const { spawn } = require('node:child_process');
const { readNotebook, writeNotebook, freshId } = require('./format');
const { interpreter, environment, trusted } = require('./python');

const type = 'flowyml.notebook';
const kind = (c) =>
    c.kind === vscode.NotebookCellKind.Markup ? 'markdown' : c.languageId === 'sql' ? 'sql' : 'code';

const serializer = {
    deserializeNotebook(bytes) {
        const source = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
        const { cells, prefix, eol } = readNotebook(source);
        const data = new vscode.NotebookData(
            cells.map(({ type, text, ...format }) => {
                const cell = new vscode.NotebookCellData(
                    type === 'markdown' ? vscode.NotebookCellKind.Markup : vscode.NotebookCellKind.Code,
                    text,
                    type === 'code' ? 'python' : type
                );
                cell.metadata = { flowyml: format };
                return cell;
            })
        );
        data.metadata = { flowyml: { prefix, eol } };
        return data;
    },
    serializeNotebook(data) {
        const cells = data.cells.map((c) => ({ ...c.metadata?.flowyml, type: kind(c), text: c.value }));
        return Buffer.from(writeNotebook({ ...data.metadata?.flowyml, cells }), 'utf8');
    },
};

function escape(value) {
    return String(value ?? '').replace(
        /[&<>"']/g,
        (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]
    );
}

function outputItem(output) {
    const item = vscode.NotebookCellOutputItem;
    const value = String(output.data ?? '');
    switch (output.output_type) {
        case 'error':
            return [item.stderr(value)];
        case 'image': {
            const match = /^data:(image\/(?:png|jpeg|gif|webp));base64,(.*)$/s.exec(value);
            return [
                new item(Buffer.from(match ? match[2] : value, 'base64'), match ? match[1] : 'image/png'),
            ];
        }
        case 'html':
            return [item.text(value, 'text/html')];
        case 'dataframe': {
            try {
                const rows = JSON.parse(value);
                if (!Array.isArray(rows) || !rows.length) return [item.text(value)];
                const columns = Object.keys(rows[0]);
                const head = columns.map((c) => '<th>' + escape(c) + '</th>').join('');
                const body = rows
                    .map(
                        (r) => '<tr>' + columns.map((c) => '<td>' + escape(r[c]) + '</td>').join('') + '</tr>'
                    )
                    .join('');
                return [
                    item.text(
                        '<table><thead><tr>' + head + '</tr></thead><tbody>' + body + '</tbody></table>',
                        'text/html'
                    ),
                    item.text(value),
                ];
            } catch {
                return [item.text(value)];
            }
        }
        case 'json':
        case 'asset':
        case 'chart':
        case 'widget':
            try {
                return [item.json(JSON.parse(value)), item.text(value)];
            } catch {
                return [item.text(value)];
            }
        default:
            return [item.text(value)];
    }
}

class Session {
    constructor(python, script, cwd, log) {
        this.child = spawn(python, ['-u', script], { cwd, env: environment(), windowsHide: true });
        this.stderr = '';
        this.child.stderr.setEncoding('utf8').on('data', (s) => {
            this.stderr = (this.stderr + s).slice(-6000);
            log.append(s);
        });
        readline.createInterface({ input: this.child.stdout }).on('line', (line) => {
            try {
                const event = JSON.parse(line);
                if (event.event === 'failure') this.pending?.reject(new Error(event.message));
                else if (event.event === 'done') this.pending?.resolve();
                else this.pending?.onEvent(event);
            } catch (e) {
                this.stop(e);
            }
        });
        this.child.stdin.on('error', (e) => this.stop(e));
        this.child.on('error', (e) => this.stop(e));
        this.child.on('close', () =>
            this.stop(new Error(this.stderr.trim().split('\n').at(-1) || 'Notebook kernel stopped.'))
        );
    }
    request(message, onEvent) {
        if (this.closed) return Promise.reject(this.closed);
        return new Promise((resolve, reject) => {
            this.pending = { resolve, reject, onEvent };
            this.child.stdin.write(JSON.stringify(message) + '\n');
        }).finally(() => {
            this.pending = undefined;
        });
    }
    stop(reason = new Error('Notebook kernel restarted.')) {
        this.closed ||= reason;
        this.pending?.reject(this.closed);
        if (!this.child.killed) this.child.kill();
    }
}

function registerNotebook(ctx, log, command) {
    const controller = vscode.notebooks.createNotebookController('flowyml.kernel', type, 'FlowyML Notebook');
    controller.supportedLanguages = ['python', 'sql'];
    controller.description = 'Runs cells in the selected Python environment';
    controller.supportsExecutionOrder = true;
    const prefer = (doc) => {
        if (doc.notebookType === type)
            controller.updateNotebookAffinity(doc, vscode.NotebookControllerAffinity.Preferred);
    };
    vscode.workspace.notebookDocuments.forEach(prefer);
    ctx.subscriptions.push(vscode.workspace.onDidOpenNotebookDocument(prefer));
    const states = new Map();
    const reset = (doc) => {
        const state = states.get(doc);
        if (state) {
            state.closed = true;
            state.session?.stop();
            states.delete(doc);
        }
    };

    async function perform(doc, chosen, mode, state) {
        if (state.closed || !chosen.length) return;
        trusted();
        const python = await interpreter(doc.uri);
        if (state.closed) return;
        if (!state.session || state.session.closed || state.python !== python) {
            state.session?.stop();
            state.python = python;
            const cwd =
                doc.uri.scheme === 'file'
                    ? path.dirname(doc.uri.fsPath)
                    : vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
            state.session = new Session(python, ctx.asAbsolutePath('python/kernel.py'), cwd, log);
            state.count = 0;
        }
        const session = state.session;
        const byId = new Map(),
            ids = [];
        const cells = doc.getCells().map((c) => {
            let id = c.metadata.flowyml?.id || String(c.index);
            while (byId.has(id)) id += '-' + c.index;
            byId.set(id, c);
            if (chosen.includes(c)) ids.push(id);
            return {
                id,
                text: c.document.getText(),
                type: kind({ kind: c.kind, languageId: c.document.languageId }),
            };
        });
        const running = new Map(),
            updates = [];
        try {
            await session.request({ mode, ids, cells }, (e) => {
                const cell = byId.get(e.id);
                if (!cell) return;
                if (e.event === 'start') {
                    const exec = controller.createNotebookCellExecution(cell);
                    exec.executionOrder = ++state.count;
                    exec.start(Date.now());
                    const cancellation = exec.token.onCancellationRequested(() => reset(doc));
                    running.set(e.id, { exec, cancellation });
                }
                if (e.event === 'output' && running.has(e.id)) {
                    const { exec, cancellation } = running.get(e.id);
                    running.delete(e.id);
                    const outputs = e.result.outputs.map((o) => new vscode.NotebookCellOutput(outputItem(o)));
                    updates.push(
                        Promise.resolve(exec.replaceOutput(outputs)).finally(() => {
                            exec.end(e.result.success, Date.now());
                            cancellation.dispose();
                        })
                    );
                }
            });
        } finally {
            for (const { exec, cancellation } of running.values()) {
                cancellation.dispose();
                exec.end(false, Date.now());
            }
            await Promise.all(updates);
        }
    }

    function enqueue(doc, chosen, mode) {
        if (!doc || doc.notebookType !== type) return;
        let state = states.get(doc);
        if (!state) {
            state = { queue: Promise.resolve(), count: 0 };
            states.set(doc, state);
        }
        state.queue = state.queue
            .then(() => perform(doc, chosen, mode, state))
            .catch((e) => {
                if (!state.closed) {
                    log.appendLine(String(e));
                    vscode.window.showErrorMessage(
                        'FlowyML Notebook: ' +
                            e.message +
                            ' Check that flowyml-notebook is installed in your selected Python environment.'
                    );
                }
            });
        return state.queue;
    }

    controller.executeHandler = (chosen, doc) => {
        const runnable = doc.getCells().filter((c) => c.kind === vscode.NotebookCellKind.Code);
        return enqueue(doc, chosen, runnable.every((c) => chosen.includes(c)) ? 'all' : 'selected');
    };
    controller.interruptHandler = async (doc) => reset(doc);
    command('restartKernel', () => {
        const doc = vscode.window.activeNotebookEditor?.notebook;
        if (doc) reset(doc);
    });
    command('runReactive', (c) => {
        const editor = vscode.window.activeNotebookEditor;
        const cell = c?.cell?.document
            ? c.cell
            : c?.notebook && c.document
              ? c
              : editor && editor.selection.start < editor.notebook.cellCount
                ? editor.notebook.cellAt(editor.selection.start)
                : undefined;
        if (cell && cell.kind === vscode.NotebookCellKind.Code)
            return enqueue(cell.notebook, [cell], 'reactive');
    });
    command('newNotebook', async () => {
        const data = serializer.deserializeNotebook(
            Buffer.from(
                '# /// flowyml-notebook\n# name: untitled\n# version: 1\n# ///\n\n# %% [code] id=' +
                    freshId() +
                    '\n\n'
            )
        );
        const doc = await vscode.workspace.openNotebookDocument(type, data);
        return vscode.window.showNotebookDocument(doc);
    });
    command('openNotebook', async (arg) => {
        let uri = arg?.scheme ? arg : arg?.uri || vscode.window.activeTextEditor?.document.uri;
        if (!uri || !uri.path.endsWith('.py'))
            uri = (
                await vscode.window.showOpenDialog({
                    canSelectMany: false,
                    filters: { 'Python notebook': ['py'] },
                })
            )?.[0];
        if (!uri) return;
        const textDoc = vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri.toString());
        if (textDoc?.isDirty && !(await textDoc.save())) return;
        return vscode.commands.executeCommand('vscode.openWith', uri, type);
    });
    // Persist IDs on inserted or pasted cells across edits and repeated saves.
    const normalize = async (doc) => {
        if (doc.notebookType !== type || doc.isClosed) return;
        const seen = new Set(),
            edits = [];
        for (const c of doc.getCells()) {
            const info = c.metadata.flowyml || {};
            if (!info.id || seen.has(info.id)) {
                const id = freshId();
                edits.push(
                    vscode.NotebookEdit.updateCellMetadata(c.index, {
                        ...c.metadata,
                        flowyml: { ...info, id, original: undefined },
                    })
                );
                seen.add(id);
            } else seen.add(info.id);
        }
        if (edits.length) {
            const edit = new vscode.WorkspaceEdit();
            edit.set(doc.uri, edits);
            await vscode.workspace.applyEdit(edit);
        }
    };
    ctx.subscriptions.push(
        controller,
        vscode.workspace.registerNotebookSerializer(type, serializer, { transientOutputs: true }),
        vscode.workspace.onDidChangeNotebookDocument((e) => {
            if (e.contentChanges.length) normalize(e.notebook).catch((e) => log.appendLine(String(e)));
        }),
        vscode.workspace.onDidCloseNotebookDocument(reset),
        {
            dispose() {
                for (const doc of states.keys()) reset(doc);
            },
        }
    );
}
module.exports = { registerNotebook, serializer };
