'use strict';
const vscode = require('vscode');
const path = require('node:path');
const { collect, interpreter } = require('./python');
const { hasNotebookFormat } = require('./format');
const ignored =
    '**/{.git,.venv,venv,env,node_modules,site-packages,__pycache__,.flowyml,.vscode-test,dist,build}/**';

class Explorer {
    constructor(ctx, log) {
        this.ctx = ctx;
        this.log = log;
        this.disk = new Map();
        this.open = new Map();
        this.cache = new WeakMap();
        this.changed = new vscode.EventEmitter();
        this.onDidChangeTreeData = this.changed.event;
        this.problems = vscode.languages.createDiagnosticCollection('FlowyML');
        this.generation = 0;
        ctx.subscriptions.push(this.changed, this.problems, {
            dispose: () => {
                clearTimeout(this.timer);
                this.abort?.abort();
            },
        });
    }
    folder(uri) {
        return vscode.workspace.getWorkspaceFolder(uri)?.uri.fsPath || path.dirname(uri.fsPath);
    }
    async analyze(uri, items, signal) {
        if (!items.length) return [];
        const python = await interpreter(uri);
        return collect(python, ['-I', '-S', this.ctx.asAbsolutePath('python/outline.py')], {
            cwd: this.folder(uri),
            input: JSON.stringify(items),
            signal,
            log: this.log,
        });
    }
    async folderRows(folder, signal) {
        const scope = folder.uri.toString();
        const belongs = (uri) => vscode.workspace.getWorkspaceFolder(uri)?.uri.toString() === scope;
        const uris = await vscode.workspace.findFiles(new vscode.RelativePattern(folder, '**/*.py'), ignored);
        const files = new Map(uris.filter(belongs).map((uri) => [uri.fsPath, { file: uri.fsPath }]));
        for (const doc of vscode.workspace.textDocuments) {
            if (doc.isDirty && doc.languageId === 'python' && doc.uri.scheme === 'file' && belongs(doc.uri)) {
                files.set(doc.uri.fsPath, { file: doc.uri.fsPath, text: doc.getText() });
            }
        }
        return this.analyze(folder.uri, [...files.values()], signal);
    }
    async findStep(folderUri, name) {
        const folder = vscode.workspace.getWorkspaceFolder(folderUri);
        if (!folder || folder.uri.toString() !== folderUri.toString())
            throw new Error('Open the workspace that owns this run.');
        const rows = await this.folderRows(folder);
        const choices = rows.flatMap((row) =>
            row.steps
                .filter((step) => step.name === name)
                .map((step) => ({
                    label: vscode.workspace.asRelativePath(row.file),
                    description: 'Line ' + (step.line + 1),
                    uri: vscode.Uri.file(row.file),
                    line: step.line,
                }))
        );
        if (!choices.length) {
            vscode.window.showInformationMessage(
                'No step named “' + name + '” was found in ' + folder.name + '.'
            );
            return;
        }
        if (choices.length === 1) return choices[0];
        return vscode.window.showQuickPick(choices, { placeHolder: 'Choose the source for ' + name });
    }
    schedule() {
        clearTimeout(this.timer);
        this.generation++;
        this.abort?.abort();
        this.timer = setTimeout(() => this.scan(), 250);
    }
    async scan() {
        if (!vscode.workspace.isTrusted) return;
        this.started = true;
        this.abort?.abort();
        const abort = (this.abort = new AbortController());
        const revision = ++this.generation;
        const next = new Map(),
            errors = [];
        await Promise.all(
            (vscode.workspace.workspaceFolders || []).map(async (f) => {
                try {
                    for (const row of await this.folderRows(f, abort.signal)) next.set(row.file, row);
                } catch (e) {
                    if (!abort.signal.aborted) errors.push(f.name + ': ' + e.message);
                }
            })
        );
        if (revision !== this.generation) return;
        this.errors = errors;
        errors.forEach((e) => this.log.appendLine(e));
        this.disk = next;
        this.changed.fire();
    }
    current(doc) {
        const version = doc.version,
            text = doc.getText();
        const hit = this.cache.get(doc);
        if (hit?.version === version && hit.trusted === vscode.workspace.isTrusted) return hit.value;
        const value = (async () => {
            let item;
            if (
                hasNotebookFormat(text) &&
                (/^# \/\/\/ flowyml-notebook/m.test(text) || !/\bflowyml\b/.test(text))
            ) {
                item = { notebook: true, file: doc.uri.fsPath, steps: [], pipelines: [] };
            } else if (vscode.workspace.isTrusted && /flowyml/.test(text)) {
                [item] = await this.analyze(doc.uri, [{ file: doc.uri.fsPath, text }]);
            }
            if (doc.version === version && !doc.isClosed) {
                this.open.set(doc.uri.fsPath, item);
                this.problems.set(
                    doc.uri,
                    item?.error
                        ? [
                              new vscode.Diagnostic(
                                  doc.lineAt(Math.min(item.line, doc.lineCount - 1)).range,
                                  item.error,
                                  vscode.DiagnosticSeverity.Error
                              ),
                          ]
                        : []
                );
                this.changed.fire();
            }
            return item;
        })().catch((e) => {
            this.log.appendLine(String(e));
            this.cache.delete(doc);
        });
        this.cache.set(doc, { version, value, trusted: vscode.workspace.isTrusted });
        return value;
    }
    forget(doc) {
        this.open.delete(doc.uri.fsPath);
        this.cache.delete(doc);
        this.problems.delete(doc.uri);
        this.changed.fire();
    }
    async getChildren(parent) {
        if (parent) {
            const row = parent.row;
            if (parent.kind !== 'file' || row.notebook) return [];
            return [
                ...row.pipelines.map((p) => ({ kind: 'pipeline', row, ...p })),
                ...row.steps.map((s) => ({ kind: 'step', row, ...s })),
            ];
        }
        if (!vscode.workspace.isTrusted)
            return [{ kind: 'notice', name: 'Trust this workspace to inspect Python pipelines.' }];
        if (!this.started) await this.scan();
        const rows = new Map([...this.disk, ...this.open]);
        const found = [...rows.values()]
            .filter((r) => r && (r.notebook || r.steps.length || r.pipelines.length))
            .sort((a, b) => a.file.localeCompare(b.file))
            .map((row) => ({ kind: 'file', row }));
        return [...(this.errors || []).map((name) => ({ kind: 'notice', name })), ...found];
    }
    getTreeItem(n) {
        if (n.kind === 'notice') {
            const item = new vscode.TreeItem(n.name);
            item.iconPath = new vscode.ThemeIcon('info');
            item.tooltip = n.name;
            return item;
        }
        const file = n.row.file,
            uri = vscode.Uri.file(file);
        const item = new vscode.TreeItem(
            n.name || path.basename(file),
            n.kind === 'file' && !n.row.notebook
                ? vscode.TreeItemCollapsibleState.Collapsed
                : vscode.TreeItemCollapsibleState.None
        );
        item.resourceUri = uri;
        item.contextValue = 'flowyml.' + n.kind;
        item.iconPath = new vscode.ThemeIcon(
            n.kind === 'file'
                ? n.row.notebook
                    ? 'notebook'
                    : 'file-code'
                : n.kind === 'pipeline'
                  ? 'type-hierarchy'
                  : 'symbol-method'
        );
        item.description = n.kind === 'file' ? vscode.workspace.asRelativePath(uri, true) : n.kind;
        item.tooltip =
            n.kind === 'step'
                ? 'Inputs: ' + (n.inputs.join(', ') || '—') + '\nOutputs: ' + (n.outputs.join(', ') || '—')
                : file;
        item.command = n.row.notebook
            ? { command: 'flowyml.openNotebook', title: 'Open Notebook', arguments: [uri] }
            : { command: 'flowyml.reveal', title: 'Go to Source', arguments: [uri, n.line || 0] };
        return item;
    }
    async lenses(doc) {
        if (doc.uri.scheme !== 'file') return [];
        const row = await this.current(doc);
        if (!row) return [];
        function lens(line, title, action, arg) {
            return new vscode.CodeLens(new vscode.Range(line, 0, line, 0), {
                title,
                command: 'flowyml.' + action,
                arguments: [arg],
            });
        }
        if (row.notebook) return [lens(0, 'Open FlowyML Notebook', 'openNotebook', doc.uri)];
        return row.pipelines.flatMap((p) => {
            const ref = { row, ...p };
            return [
                lens(p.line, 'Show DAG', 'showDag', ref),
                lens(p.line, 'Run locally', 'runPipeline', ref),
                lens(p.line, 'Debug', 'debugPipeline', ref),
            ];
        });
    }
    async target(arg) {
        if (arg?.symbol && arg.row) return arg;
        const doc = vscode.window.activeTextEditor?.document;
        const row = doc?.uri.scheme === 'file' ? await this.current(doc) : undefined;
        if (row?.pipelines.length === 1) return { row, ...row.pipelines[0] };
        if (!row?.pipelines.length && !this.started) await this.scan();
        const rows = row?.pipelines.length
            ? [row]
            : [...new Map([...this.disk, ...this.open]).values()].filter(Boolean);
        const choices = rows.flatMap((row) =>
            row.pipelines.map((p) => ({
                label: p.name,
                description: p.symbol,
                detail: vscode.workspace.asRelativePath(row.file),
                ref: { row, ...p },
            }))
        );
        if (!choices.length)
            throw new Error(
                'Open a Python file that exports a FlowyML pipeline or a zero-argument pipeline factory.'
            );
        return (
            await vscode.window.showQuickPick(choices, {
                placeHolder: 'Choose a pipeline',
                matchOnDetail: true,
            })
        )?.ref;
    }
}
module.exports = { Explorer };
