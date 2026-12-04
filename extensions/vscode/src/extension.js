'use strict';
const vscode = require('vscode');
const { Explorer } = require('./explorer');
const { registerGraph, reveal } = require('./graph');
const { registerLiveGraph } = require('./liveGraph');
const { registerNotebook } = require('./notebook');
const { hasNotebookFormat } = require('./format');
const { trusted } = require('./python');
const { registerRuns } = require('./runs');

function activate(ctx) {
    const log = vscode.window.createOutputChannel('FlowyML');
    const explorer = new Explorer(ctx, log);
    const command = (name, fn) =>
        ctx.subscriptions.push(
            vscode.commands.registerCommand('flowyml.' + name, async (...args) => {
                try {
                    return await fn(...args);
                } catch (e) {
                    log.appendLine(e.stack || String(e));
                    vscode.window.showErrorMessage('FlowyML: ' + e.message, 'Show Output').then((chosen) => {
                        if (chosen) log.show();
                    });
                }
            })
        );
    const tree = vscode.window.createTreeView('flowyml.explorer', {
        treeDataProvider: explorer,
        showCollapseAll: true,
    });
    const selector = { language: 'python', scheme: 'file' };
    const watcher = vscode.workspace.createFileSystemWatcher('**/*.py');
    const rescan = () => {
        if (explorer.started) explorer.schedule();
    };
    const active = (editor) =>
        vscode.commands.executeCommand(
            'setContext',
            'flowyml.activeNotebookSource',
            !!editor &&
                editor.document.languageId === 'python' &&
                hasNotebookFormat(editor.document.getText())
        );
    active(vscode.window.activeTextEditor);
    command('reveal', reveal);
    command('revealRecordedStep', async (folderUri, name) => {
        const source = await explorer.findStep(folderUri, name);
        if (source) await reveal(source.uri, source.line);
    });
    command('refresh', () => {
        trusted();
        return explorer.scan();
    });
    registerNotebook(ctx, log, command);
    registerGraph(ctx, explorer, log, command);
    registerLiveGraph(ctx, explorer, log, command);
    registerRuns(ctx, log, command);
    ctx.subscriptions.push(
        log,
        tree,
        watcher,
        watcher.onDidCreate(rescan),
        watcher.onDidDelete(rescan),
        watcher.onDidChange(rescan),
        vscode.workspace.onDidChangeWorkspaceFolders(rescan),
        vscode.workspace.onDidGrantWorkspaceTrust(() => explorer.schedule()),
        vscode.workspace.onDidChangeConfiguration((e) => {
            if (e.affectsConfiguration('flowyml.pythonPath')) {
                explorer.cache = new WeakMap();
                rescan();
            }
        }),
        vscode.window.onDidChangeActiveTextEditor(active),
        vscode.workspace.onDidCloseTextDocument((d) => {
            if (d.uri.scheme === 'file') explorer.forget(d);
        }),
        vscode.workspace.onDidChangeTextDocument((e) => {
            if (e.document === vscode.window.activeTextEditor?.document)
                active(vscode.window.activeTextEditor);
        }),
        vscode.languages.registerCodeLensProvider(selector, {
            provideCodeLenses: (doc) => explorer.lenses(doc),
        })
    );
}
module.exports = { activate };
