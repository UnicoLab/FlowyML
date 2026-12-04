'use strict';
const vscode = require('vscode');
const { studioPanel, setStudioPage } = require('./webview');
const { describeRun, activeStatus } = require('./runModel');

function registerRunOverview(ctx, command, choose, readRecord, changed) {
    const open = new Map();
    command('showRunOverview', async (node) => {
        const selection = await choose(node);
        if (!selection) return;
        const { folder, run } = selection,
            project = run.project || '';
        const key = JSON.stringify([folder.uri.toString(), project, run.run_id]);
        const existing = open.get(key);
        if (existing) {
            existing.panel.reveal(existing.panel.viewColumn);
            existing.showOverview();
            return existing.refresh();
        }
        const title = run.pipeline_name || run.run_id;
        const panel = studioPanel(ctx, 'flowyml.overview', title + ' · Run', vscode.ViewColumn.Active, 'run');
        let timer,
            child,
            disposed = false,
            ready = false,
            model,
            previousStatus = run.status;
        let visible = panel.visible,
            page = 'run';
        let requestedArtifact;
        let message = { title, loading: true };
        function deliver() {
            if (!ready || disposed) return;
            if (page === 'graph') {
                if (model?.dag) panel.webview.postMessage({ graph: model.dag });
                if (message.error) panel.webview.postMessage({ error: message.error });
            } else {
                const { dag, ...overview } = model || {};
                panel.webview.postMessage({
                    ...message,
                    run: model && { ...overview, hasDag: !!dag },
                    artifact: requestedArtifact,
                });
                requestedArtifact = undefined;
            }
        }
        function show(next) {
            if (next === page) return;
            ready = false;
            page = next;
            panel.title = title + (page === 'graph' ? ' · Run DAG' : ' · Run');
            setStudioPage(ctx, panel, page);
        }
        function publish(data) {
            message = data;
            if (page === 'graph' && !model?.dag) show('run');
            deliver();
        }
        async function refresh(background = false) {
            clearTimeout(timer);
            child?.abort();
            const request = (child = new AbortController());
            if (!background) publish({ title, loading: true });
            try {
                const record = await readRecord(folder, project, run.run_id, request.signal, true);
                if (request.signal.aborted) return;
                const next = describeRun(record, run);
                const modified = !model || JSON.stringify(next) !== JSON.stringify(model);
                model = next;
                if (previousStatus !== model.status) {
                    previousStatus = model.status;
                    changed.fire();
                }
                if (modified || !background || message.error || message.loading)
                    publish({ watching: activeStatus(model.status) });
            } catch (e) {
                if (!request.signal.aborted) publish({ title, error: e.message });
            } finally {
                if (
                    !request.signal.aborted &&
                    !disposed &&
                    panel.visible &&
                    activeStatus(model?.status || run.status)
                )
                    timer = setTimeout(() => refresh(true), 6000);
            }
        }
        open.set(key, { panel, refresh, showOverview: () => show('run') });
        panel.onDidDispose(() => {
            disposed = true;
            clearTimeout(timer);
            child?.abort();
            open.delete(key);
        });
        panel.onDidChangeViewState(() => {
            if (visible === panel.visible) return;
            visible = panel.visible;
            if (!panel.visible) {
                clearTimeout(timer);
                child?.abort();
            } else if (!model || activeStatus(model.status)) refresh(true);
        });
        panel.webview.onDidReceiveMessage(async (m) => {
            if (m?.action === 'ready' && m.page === page) {
                ready = true;
                deliver();
            }
            if (m?.action === 'dag' && model?.dag) show('graph');
            if (m?.action === 'overview') show('run');
            if (m?.action === 'artifact' && model?.artifacts.some((a) => a.key === m.key)) {
                requestedArtifact = m.key;
                show('run');
            }
            if (m?.action === 'refresh') await refresh();
            if (m?.action === 'json') await vscode.commands.executeCommand('flowyml.inspectRun', selection);
            if (
                m?.action === 'logs' &&
                !model?.auditOnly &&
                (m.step === undefined || model?.steps.some((s) => s.name === m.step))
            )
                await vscode.commands.executeCommand('flowyml.followRunLogs', selection, m.step);
            if (m?.action === 'source' && model?.steps.some((s) => s.name === m.step))
                await vscode.commands.executeCommand('flowyml.revealRecordedStep', folder.uri, m.step);
            if (m?.action === 'copy') {
                await vscode.env.clipboard.writeText(run.run_id);
                panel.webview.postMessage({ copied: true });
            }
        });
        return refresh();
    });
    ctx.subscriptions.push({
        dispose() {
            for (const { panel } of open.values()) panel.dispose();
        },
    });
}
module.exports = { registerRunOverview };
