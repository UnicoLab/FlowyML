'use strict';
const vscode = require('vscode');
const { collect, interpreter } = require('./python');
const { registerRunOverview } = require('./runOverview');

const cli = ['-c', 'from flowyml.cli import cli\ncli(prog_name="flowyml")'];
const icons = {
    running: 'sync~spin',
    completed: 'pass',
    succeeded: 'pass',
    failed: 'error',
    cancelled: 'circle-slash',
    canceled: 'circle-slash',
};

function registerRuns(ctx, log, command) {
    const changed = new vscode.EventEmitter();
    async function recent(folder) {
        const python = await interpreter(folder.uri);
        const rows = await collect(python, [...cli, 'runs', 'list', '--format', 'json', '--limit', '30'], {
            cwd: folder.uri.fsPath,
            log,
        });
        return rows.map((run) => ({ folder, run }));
    }
    const provider = {
        onDidChangeTreeData: changed.event,
        async getChildren(parent) {
            if (parent?.run || parent?.message) return [];
            const folders = vscode.workspace.workspaceFolders || [];
            if (!vscode.workspace.isTrusted)
                return [{ message: 'Trust this workspace to inspect recorded runs.' }];
            if (!parent && folders.length > 1) return folders.map((folder) => ({ folder }));
            const folder = parent?.folder || folders[0];
            if (!folder) return [];
            try {
                return await recent(folder);
            } catch (e) {
                log.appendLine(folder.name + ': ' + e.message);
                return [
                    { message: 'Could not read runs. Check the selected FlowyML SDK.', detail: e.message },
                ];
            }
        },
        getTreeItem(n) {
            if (n.message) {
                const item = new vscode.TreeItem(n.message);
                item.tooltip = n.detail || n.message;
                item.iconPath = new vscode.ThemeIcon('info');
                return item;
            }
            if (!n.run) return new vscode.TreeItem(n.folder.name, vscode.TreeItemCollapsibleState.Expanded);
            const { run } = n;
            const item = new vscode.TreeItem(run.pipeline_name || run.run_id);
            item.id = JSON.stringify([n.folder.uri.toString(), run.project, run.run_id]);
            const start = new Date(run.start_time);
            const when =
                run.start_time && Number.isFinite(start.getTime())
                    ? start.toLocaleString(undefined, {
                          month: 'short',
                          day: 'numeric',
                          hour: '2-digit',
                          minute: '2-digit',
                      })
                    : undefined;
            item.description = [run.status, run.stack_name, when].filter(Boolean).join(' · ');
            item.tooltip = [run.run_id, run.project, run.start_time].filter(Boolean).join('\n');
            item.iconPath = new vscode.ThemeIcon(icons[run.status] || 'history');
            item.contextValue = 'flowyml.run';
            item.command = { command: 'flowyml.showRunOverview', title: 'Show Run Overview', arguments: [n] };
            return item;
        },
    };
    async function choose(n) {
        if (n?.run && n.folder) return n;
        const folders = vscode.workspace.workspaceFolders || [];
        if (!folders.length) throw new Error('Open the workspace that contains your FlowyML run history.');
        const folder = folders.length === 1 ? folders[0] : await vscode.window.showWorkspaceFolderPick();
        if (!folder) return;
        const rows = await recent(folder);
        if (!rows.length) {
            vscode.window.showInformationMessage('No recorded FlowyML runs in this workspace.');
            return;
        }
        const choices = rows.map((row) => ({
            label: row.run.pipeline_name || row.run.run_id,
            description: [row.run.status, row.run.project, row.run.stack_name].filter(Boolean).join(' · '),
            detail: row.run.run_id,
            row,
        }));
        return (
            await vscode.window.showQuickPick(choices, {
                placeHolder: 'Choose a recorded run',
                matchOnDetail: true,
                matchOnDescription: true,
            })
        )?.row;
    }
    const legacyInterpreters = new Set();
    async function readRecord(folder, project, id, signal, compact = false) {
        const owner = vscode.workspace.workspaceFolders?.find(
            (f) => f.uri.toString() === folder.uri.toString()
        );
        if (!owner) throw new Error('Open the workspace that owns this run.');
        const python = await interpreter(owner.uri);
        const args = ['--format', 'json', '--project', project, '--', id];
        const read = (flags) =>
            collect(python, [...cli, 'runs', 'inspect', ...flags, ...args], {
                cwd: owner.uri.fsPath,
                log,
                signal,
            });
        if (compact && !legacyInterpreters.has(python)) {
            try {
                return await read(['--compact']);
            } catch (e) {
                if (!/No such option: --compact/i.test(e.message)) throw e;
                legacyInterpreters.add(python);
            }
        }
        return read([]);
    }
    registerRunOverview(ctx, command, choose, readRecord, changed);
    command('refreshRuns', () => changed.fire());
    const documents = new vscode.EventEmitter();
    ctx.subscriptions.push(
        documents,
        vscode.workspace.registerTextDocumentContentProvider('flowyml-run', {
            onDidChange: documents.event,
            async provideTextDocumentContent(uri, token) {
                const [root, project, id] = JSON.parse(uri.query);
                const folder = vscode.workspace.workspaceFolders?.find((f) => f.uri.toString() === root);
                if (!folder) throw new Error('Open the workspace that owns this run.');
                const abort = new AbortController();
                const cancellation = token.onCancellationRequested(() => abort.abort());
                try {
                    const record = await readRecord(folder, project, id, abort.signal);
                    return JSON.stringify(record, null, 2);
                } finally {
                    cancellation.dispose();
                }
            },
        })
    );
    command('inspectRun', async (node) => {
        const selected = await choose(node);
        if (!selected) return;
        const { folder, run } = selected;
        const uri = vscode.Uri.from({
            scheme: 'flowyml-run',
            path: '/' + run.run_id + '.json',
            query: JSON.stringify([folder.uri.toString(), run.project || '', run.run_id]),
        });
        documents.fire(uri);
        await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri), { preview: true });
    });
    command('followRunLogs', async (node, step) => {
        const selected = await choose(node);
        if (!selected) return;
        const { folder, run } = selected,
            python = await interpreter(folder.uri);
        const args = [...cli, 'logs', '--follow', '--project', run.project || ''];
        if (typeof step === 'string' && step) args.push('--step', step);
        args.push('--', run.run_id);
        const task = new vscode.Task(
            { type: 'flowyml.logs', runId: run.run_id, project: run.project || '', step: step || '' },
            folder,
            'Logs · ' + (step ? step + ' · ' : '') + run.run_id,
            'FlowyML',
            new vscode.ProcessExecution(python, args, { cwd: folder.uri.fsPath }),
            []
        );
        task.presentationOptions = {
            reveal: vscode.TaskRevealKind.Always,
            panel: vscode.TaskPanelKind.Dedicated,
        };
        return vscode.tasks.executeTask(task);
    });
    ctx.subscriptions.push(
        changed,
        vscode.window.createTreeView('flowyml.runs', { treeDataProvider: provider }),
        vscode.workspace.onDidChangeWorkspaceFolders(() => changed.fire()),
        vscode.workspace.onDidGrantWorkspaceTrust(() => changed.fire()),
        vscode.workspace.onDidChangeConfiguration((e) => {
            if (e.affectsConfiguration('flowyml.pythonPath')) changed.fire();
        }),
        vscode.tasks.onDidEndTaskProcess((e) => {
            if (e.execution.task.definition.type === 'flowyml') changed.fire();
        }),
        vscode.debug.onDidTerminateDebugSession((session) => {
            if (session.name.startsWith('FlowyML · ')) changed.fire();
        })
    );
}
module.exports = { registerRuns };
