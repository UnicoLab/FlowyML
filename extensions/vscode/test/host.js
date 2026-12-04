'use strict';
const vscode = require('vscode');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright-core');
const path = require('node:path');
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(fn, label, timeout = 45000) {
    const end = Date.now() + timeout;
    do {
        const value = await fn();
        if (value) return value;
        await sleep(100);
    } while (Date.now() < end);
    throw new Error('Timed out waiting for ' + label);
}
const text = (c) => c.outputs.flatMap((o) => o.items.map((i) => Buffer.from(i.data).toString())).join(' ');
async function studioFrame(browser, title, kind = 'definition') {
    const overview = kind === 'run';
    return until(async () => {
        for (const page of browser.contexts()[0].pages()) {
            for (const frame of page.frames()) {
                try {
                    const heading = frame.locator(overview ? '#run-title' : '#title');
                    if (
                        (await heading.count()) &&
                        (await heading.textContent()) === title &&
                        (await frame
                            .locator(
                                overview
                                    ? '#overview:not([hidden])'
                                    : 'body[data-view="' + kind + '"] #stage .node'
                            )
                            .count())
                    )
                        return frame;
                } catch {
                    /* A VS Code webview can navigate while its contents load. */
                }
            }
        }
    }, 'rendered studio view for ' + title);
}

async function run() {
    const root = process.env.FLOWYML_TEST_ROOT;
    const extension = vscode.extensions.getExtension('UnicoLab.flowyml-studio');
    assert.ok(extension);
    assert.ok(extension.extensionPath.includes('extensions'), extension.extensionPath);
    await extension.activate();
    const execute = (name, ...args) => vscode.commands.executeCommand(name, ...args);
    const file = path.join(root, 'training', 'pipeline.py'),
        uri = vscode.Uri.file(file);
    await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri));
    const browser = await chromium.connectOverCDP('http://127.0.0.1:' + process.env.FLOWYML_TEST_CDP_PORT);
    const automatic = await studioFrame(browser, 'Training', 'preview');
    assert.equal(vscode.window.activeTextEditor?.document.uri.toString(), uri.toString());
    assert.equal(await automatic.locator('.node').count(), 4);
    assert.equal(await automatic.locator('.edge').count(), 4);
    assert.equal(fs.existsSync(path.join(root, 'imported-entry.txt')), false);
    if (process.env.FLOWYML_TEST_PREVIEWS) {
        await execute('workbench.action.closeSidebar');
        await execute('workbench.action.closeAuxiliaryBar');
        await automatic
            .locator('.node')
            .filter({ hasText: /^train/ })
            .click();
        await automatic.getByRole('button', { name: 'Fit graph' }).click();
        await automatic
            .page()
            .locator('.part.editor')
            .screenshot({
                scale: 'css',
                path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'automatic-preview.png'),
            });
    }
    const stepFile = vscode.Uri.file(path.join(root, 'training', 'steps.py'));
    const stepDoc = await vscode.workspace.openTextDocument(stepFile);
    const lineNumber = stepDoc
        .getText()
        .split('\n')
        .findIndex((line) => line.includes('outputs=["result"]'));
    const originalDeclaration = stepDoc.lineAt(lineNumber).text;
    async function editDeclaration(declaration) {
        const edit = new vscode.WorkspaceEdit();
        edit.replace(stepFile, stepDoc.lineAt(lineNumber).range, declaration);
        assert.ok(await vscode.workspace.applyEdit(edit));
    }
    await editDeclaration(originalDeclaration.replace('samples', 'samplse'));
    await until(
        () =>
            vscode.languages
                .getDiagnostics(stepFile)
                .some((d) => d.source === 'FlowyML graph' && d.message.includes('samplse')),
        'diagnostic on unsaved imported step'
    );
    await until(
        async () => (await automatic.locator('.edge').count()) === 3,
        'preview of the disconnected step'
    );
    await automatic.locator('#check-count').click();
    assert.match(await automatic.locator('#check-list').innerText(), /samplse.*Did you mean 'samples'/);
    await editDeclaration(originalDeclaration);
    await until(
        async () =>
            (await automatic.locator('.edge').count()) === 4 &&
            !vscode.languages.getDiagnostics(stepFile).some((d) => d.source === 'FlowyML graph'),
        'automatic connection recovery'
    );
    await stepDoc.save();
    const stepsEditor = await vscode.window.showTextDocument(stepDoc, vscode.ViewColumn.One);
    const fileGraph = await studioFrame(browser, 'steps.py', 'preview');
    const def = new vscode.Position(lineNumber + 1, 4);
    stepsEditor.selection = new vscode.Selection(def, def);
    await until(
        async () => (await fileGraph.locator('#detail h2').innerText()) === 'train',
        'cursor to select the step on the live DAG'
    );
    const plainPath = path.join(root, 'plain.py');
    fs.writeFileSync(plainPath, "title = 'flowyml'\n");
    await vscode.window.showTextDocument(
        await vscode.workspace.openTextDocument(vscode.Uri.file(plainPath)),
        vscode.ViewColumn.One
    );
    await until(
        () =>
            !vscode.window.tabGroups.all.flatMap((g) => g.tabs).some((t) => t.label.endsWith('· Live graph')),
        'plain Python to close the automatic graph'
    );
    const lightPath = path.join(root, 'auto_light.py');
    fs.writeFileSync(
        lightPath,
        [
            'from flowyml.light import Context, Pipeline, step',
            '@step',
            'def score(samples, scale): return samples * scale',
            '@step',
            'def samples(): return 5',
            'job = Pipeline("Auto scores", context=Context(scale=2))',
        ].join('\n')
    );
    const lightUri = vscode.Uri.file(lightPath);
    await vscode.window.showTextDocument(
        await vscode.workspace.openTextDocument(lightUri),
        vscode.ViewColumn.One
    );
    const discovered = await studioFrame(browser, 'Auto scores', 'preview');
    assert.equal(await discovered.locator('.edge').count(), 1);
    await discovered
        .locator('.node')
        .filter({ hasText: /^score/ })
        .click();
    const contextSection = discovered.locator('#detail section').filter({ hasText: 'Context parameters' });
    assert.equal(await contextSection.locator('code').innerText(), 'scale');
    assert.equal(await discovered.locator('#detail .trace-port').filter({ hasText: 'samples' }).count(), 1);
    assert.ok(!vscode.languages.getDiagnostics(lightUri).some((d) => d.source === 'FlowyML graph'));
    const sourceEditor = await vscode.window.showTextDocument(
        await vscode.workspace.openTextDocument(uri),
        vscode.ViewColumn.One
    );
    const scopedGraph = await studioFrame(browser, 'Training', 'preview');
    const source = sourceEditor.document;
    const end = source.lineAt(source.lineCount - 1).range.end;
    const extra = new vscode.WorkspaceEdit();
    extra.insert(uri, end, '\nshort = Pipeline.from_steps(load, name="Extract only")\n');
    assert.ok(await vscode.workspace.applyEdit(extra));
    const scopes = scopedGraph.getByRole('combobox', { name: 'Preview pipeline' });
    await scopes.waitFor();
    await scopes.selectOption({ label: 'Extract only' });
    await until(async () => (await scopedGraph.locator('.node').count()) === 1, 'preview pipeline selector');
    const cleanup = new vscode.WorkspaceEdit();
    cleanup.delete(uri, new vscode.Range(end, source.lineAt(source.lineCount - 1).range.end));
    await vscode.workspace.applyEdit(cleanup);
    await source.save();
    await until(async () => (await scopedGraph.locator('.edge').count()) === 4, 'original pipeline graph');
    const liveTabs = () =>
        vscode.window.tabGroups.all.flatMap((g) => g.tabs).filter((t) => t.label.endsWith('· Live graph'));
    assert.equal(liveTabs().length, 1);
    await vscode.window.tabGroups.close(liveTabs()[0], true);
    await editDeclaration(originalDeclaration + ' ');
    await sleep(650);
    assert.equal(liveTabs().length, 0);
    await editDeclaration(originalDeclaration);
    await stepDoc.save();
    await execute('flowyml.showLiveGraph');
    await studioFrame(browser, 'Training', 'preview');
    const settings = vscode.workspace.getConfiguration('flowyml', uri);
    await settings.update('autoShowGraph', false, vscode.ConfigurationTarget.Workspace);
    await until(
        () =>
            !vscode.window.tabGroups.all
                .flatMap((g) => g.tabs)
                .some((tab) => tab.label.endsWith('· Live graph')),
        'disabled automatic preview to close'
    );
    console.log(
        'Opening a pipeline automatically previewed its four linked steps. Unsaved imported edits raised and cleared source diagnostics without importing the workspace.'
    );
    const lenses = await until(async () => {
        const items = await execute('vscode.executeCodeLensProvider', uri, 10);
        return items?.some((i) => i.command?.command === 'flowyml.showDag') && items;
    }, 'pipeline code lenses');
    const ref = lenses.find((l) => l.command.command === 'flowyml.showDag').command.arguments[0];
    const graph = await execute('flowyml.showDag', ref);
    assert.deepEqual(
        graph.nodes.map((n) => n.name),
        ['load', 'train', 'split_holdout', 'evaluate']
    );
    assert.deepEqual(graph.nodes[1].dependencies, ['load']);
    assert.equal(path.basename(graph.nodes[1].file), 'steps.py');
    assert.equal(fs.existsSync(path.join(root, 'executed.txt')), false);
    console.log(
        'Installed extension discovered a factory and built the SDK DAG across files without running steps.'
    );
    const rendered = await studioFrame(browser, graph.name);
    const page = browser
        .contexts()[0]
        .pages()
        .find((p) => p.url().includes('workbench'));
    const originalSize = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
    await page.setViewportSize({ width: 1660, height: 850 });
    assert.equal(await rendered.locator('svg path.edge').count(), 4);
    const find = rendered.getByRole('searchbox');
    await find.fill('samples');
    assert.equal(await rendered.locator('#matches').textContent(), '1 / 3');
    await find.press('Enter');
    assert.equal(await rendered.locator('#detail h2').textContent(), 'train');
    await find.press('Shift+Enter');
    assert.equal(await rendered.locator('#detail h2').textContent(), 'load');
    await find.fill('not a step');
    assert.equal(await rendered.locator('#matches').textContent(), 'No matches');
    await find.press('Escape');
    await rendered.locator('#detail').getByRole('button', { name: 'train', exact: true }).click();
    const vertical = await rendered.locator('#stage').evaluate((n) => n.classList.contains('vertical'));
    await rendered.locator('#stage button[aria-pressed=true]').press(vertical ? 'ArrowDown' : 'ArrowRight');
    assert.equal(await rendered.locator('#detail h2').textContent(), 'evaluate');
    await rendered.locator('#detail').getByRole('button', { name: 'train', exact: true }).click();
    await rendered.getByRole('button', { name: 'Fit graph' }).click();
    assert.ok(
        await rendered
            .locator('#canvas')
            .evaluate(
                (canvas) =>
                    canvas.scrollWidth <= canvas.clientWidth + 1 &&
                    canvas.scrollHeight <= canvas.clientHeight + 1
            )
    );
    const animated = rendered.getByRole('button', { name: 'Animate connections' });
    const flow = rendered.locator('.link.related .flow-line').first();
    assert.equal(await rendered.locator('.link.incoming').count(), 1);
    assert.equal(await rendered.locator('.link.incoming .asset-label').textContent(), 'samples');
    assert.equal(await rendered.locator('.link.outgoing .asset-label').textContent(), 'result');
    assert.equal(await rendered.locator('.link.outgoing').count(), 1);
    if (await animated.isEnabled()) {
        assert.equal(await flow.evaluate((n) => getComputedStyle(n).animationName), 'trace-edge');
        await animated.click();
        assert.equal(await flow.evaluate((n) => getComputedStyle(n).display), 'none');
        await animated.click();
        assert.ok(await flow.isVisible());
    }
    const workbench = vscode.workspace.getConfiguration('workbench');
    try {
        await workbench.update('reduceMotion', 'on', vscode.ConfigurationTarget.Global);
        await until(() => animated.isDisabled(), 'reduced motion preference');
        assert.equal(await flow.evaluate((n) => getComputedStyle(n).display), 'none');
    } finally {
        await workbench.update('reduceMotion', undefined, vscode.ConfigurationTarget.Global);
    }
    for (let i = 0; i < 5; i++) await rendered.getByRole('button', { name: 'Zoom in' }).click();
    const mini = rendered.getByRole('button', { name: 'Graph minimap' });
    await mini.waitFor();
    await mini.focus();
    for (let i = 0; i < 5; i++) {
        await mini.press('ArrowLeft');
        await mini.press('ArrowUp');
    }
    assert.deepEqual(await rendered.locator('#canvas').evaluate((c) => [c.scrollLeft, c.scrollTop]), [0, 0]);
    const box = await mini.boundingBox();
    await mini.click({ position: { x: box.width * 0.8, y: box.height * 0.8 } });
    assert.ok(await rendered.locator('#canvas').evaluate((c) => c.scrollLeft > 0 || c.scrollTop > 0));
    await rendered.getByRole('button', { name: 'Fit graph' }).click();
    await mini.waitFor({ state: 'hidden' });
    await workbench.update('colorTheme', 'Default Light Modern', vscode.ConfigurationTarget.Global);
    try {
        await until(
            () => rendered.locator('body').evaluate((b) => b.classList.contains('vscode-light')),
            'light DAG'
        );
        assert.equal(await rendered.locator('button.node[aria-pressed=true]').count(), 1);
        if (process.env.FLOWYML_TEST_PREVIEWS)
            await (
                await rendered.frameElement()
            ).screenshot({ path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'light-dag.png') });
    } finally {
        await workbench.update('colorTheme', undefined, vscode.ConfigurationTarget.Global);
    }
    if (process.env.FLOWYML_TEST_PREVIEWS)
        await (
            await rendered.frameElement()
        ).screenshot({ path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'pipeline-dag.png') });
    if (process.env.FLOWYML_TEST_MOTION_FRAMES && (await animated.isEnabled())) {
        const canvas = rendered.locator('.canvas-pane');
        for (let i = 0; i < 28; i++) {
            await canvas.evaluate(
                (el, time) =>
                    el.getAnimations({ subtree: true }).forEach((a) => {
                        a.pause();
                        a.currentTime = time;
                    }),
                i * 100
            );
            await canvas.screenshot({
                path: path.join(process.env.FLOWYML_TEST_MOTION_FRAMES, String(i).padStart(3, '0') + '.png'),
            });
        }
        await canvas.evaluate((el) => el.getAnimations({ subtree: true }).forEach((a) => a.play()));
    }
    await rendered.getByRole('button', { name: 'Reset zoom' }).click();
    await rendered.getByRole('button', { name: 'Zoom in' }).click();
    assert.equal(await rendered.locator('#zoom').textContent(), '115%');
    await rendered.locator('#stage button.node').nth(1).click();
    assert.equal(await rendered.locator('#detail h2').textContent(), 'train');
    await rendered.getByRole('button', { name: 'Go to source' }).click();
    await until(
        () =>
            vscode.window.activeTextEditor?.document.uri.fsPath === graph.nodes[1].file &&
            vscode.window.activeTextEditor.selection.active.line === graph.nodes[1].line,
        'source navigation from the DAG'
    );
    console.log('The rendered DAG shows its edge, zooms and opens the step at its source line.');
    let taskResult;
    const completion = vscode.tasks.onDidEndTaskProcess((e) => {
        if (e.execution.task.definition.type === 'flowyml') taskResult = { code: e.exitCode };
    });
    try {
        await execute('flowyml.runPipeline', ref);
        await until(() => taskResult, 'local pipeline task completion', 90000);
        assert.equal(taskResult.code, 0);
    } finally {
        completion.dispose();
    }
    assert.equal(fs.readFileSync(path.join(root, 'executed.txt'), 'utf8'), '42');
    console.log('Local pipeline task executed the selected factory.');
    await execute('flowyml.runs.focus');
    const record = page
        .getByRole('treeitem')
        .filter({ hasText: 'completed' })
        .filter({ hasText: 'Training' })
        .first();
    await record.click({ timeout: 30000 });
    let overview = await studioFrame(browser, 'Training', 'run');
    assert.equal(await overview.locator('#run-status').textContent(), 'Completed');
    await overview.getByRole('tab', { name: /Artifacts/ }).click();
    assert.ok((await overview.locator('#content').innerText()).includes('result'));
    await overview.getByRole('tab', { name: /Steps/ }).click();
    await overview.locator('summary').filter({ hasText: 'train' }).click();
    const recordedId = await overview.locator('#run-id').textContent();
    await overview.getByRole('button', { name: 'Find source' }).click();
    await until(
        () =>
            vscode.window.activeTextEditor?.document.fileName.endsWith('steps.py') &&
            vscode.window.activeTextEditor.document
                .lineAt(vscode.window.activeTextEditor.selection.active.line)
                .text.includes('def train('),
        'source lookup for the recorded step'
    );
    await execute('flowyml.showRunOverview', {
        folder: vscode.workspace.workspaceFolders[0],
        run: { run_id: recordedId, pipeline_name: 'Training' },
    });
    overview = await studioFrame(browser, 'Training', 'run');
    await overview.getByRole('button', { name: 'View DAG' }).click();
    const completedGraph = await studioFrame(browser, 'Training', 'execution');
    await completedGraph
        .locator('.node')
        .filter({ hasText: /^train/ })
        .click();
    assert.equal(
        await completedGraph
            .locator('#detail .execution-state')
            .textContent()
            .then((s) => s.split(' · ')[0]),
        'Completed'
    );
    assert.match(await completedGraph.locator('.node-facts').innerText(), /Worker CPU time/);
    assert.match(await completedGraph.locator('.node-facts').innerText(), /MiB/);
    let logResult;
    const logDone = vscode.tasks.onDidEndTaskProcess((e) => {
        if (e.execution.task.definition.type === 'flowyml.logs')
            logResult = { code: e.exitCode, step: e.execution.task.definition.step };
    });
    try {
        await completedGraph.getByRole('button', { name: 'Follow step logs' }).click();
        await until(() => logResult, 'step log stream', 60000);
        assert.equal(logResult.step, 'train');
        assert.equal(logResult.code, 0);
    } finally {
        logDone.dispose();
    }
    await completedGraph.getByRole('button', { name: 'Run overview' }).click();
    overview = await studioFrame(browser, 'Training', 'run');
    await overview.getByRole('button', { name: 'Open JSON' }).click();
    const details = await until(
        () =>
            vscode.window.activeTextEditor?.document.uri.scheme === 'flowyml-run' &&
            JSON.parse(vscode.window.activeTextEditor.document.getText()),
        'original run JSON'
    );
    assert.equal((details.execution || details).pipeline_name, 'Training');
    console.log(
        'The visual overview opened from Recent Runs, showed artifacts, followed an individual step and opened its raw record.'
    );
    const fixtureStatus = (status) =>
        execFileSync(
            process.env.FLOWYML_TEST_PYTHON || (process.platform === 'win32' ? 'python' : 'python3'),
            [path.join(__dirname, 'run_fixture.py'), status],
            { cwd: root }
        );
    fixtureStatus('running');
    const entry = {
        folder: vscode.workspace.workspaceFolders[0],
        run: {
            run_id: 'forecast-dev-042',
            pipeline_name: 'Weekly demand forecast',
            project: 'forecasting',
            status: 'running',
        },
    };
    await execute('flowyml.showRunOverview', entry);
    let live = await studioFrame(browser, entry.run.pipeline_name, 'run');
    assert.equal(await live.locator('#run-status').textContent(), 'Running');
    await live.getByRole('tab', { name: /Metrics/ }).click();
    assert.ok((await live.locator('.metrics').innerText()).includes('validation_loss'));
    const metricPlot = live.getByRole('slider', { name: 'Inspect validation_loss samples' });
    await metricPlot.press('Home');
    assert.match(await metricPlot.getAttribute('aria-valuetext'), /Step 0, 0.32/);
    await metricPlot.press('End');
    assert.match(await metricPlot.getAttribute('aria-valuetext'), /Step 1, 0.155/);
    await live.getByRole('button', { name: 'View DAG' }).click();
    const runningGraph = await studioFrame(browser, entry.run.pipeline_name, 'execution');
    const forecast = runningGraph.locator('.node[aria-pressed=true]');
    assert.match(await runningGraph.locator('.node-facts').innerText(), /321.5 MiB/);
    assert.match(await runningGraph.locator('.node-facts').innerText(), /2Gi/);
    assert.match(await forecast.innerText(), /train_forecast\s+Running/);
    assert.equal(await runningGraph.locator('.wires g.link').count(), 3);
    assert.equal(await runningGraph.locator('.link.incoming[data-route="active"]').count(), 1);
    assert.equal(
        await runningGraph.locator('.link.outgoing[data-route="inactive"] .flow-line').isVisible(),
        false
    );
    fixtureStatus('failed');
    await until(
        async () => (await forecast.getAttribute('data-state')) === 'bad',
        'the selected running step to turn red on failure',
        30000
    );
    assert.match(await forecast.innerText(), /train_forecast\s+Failed/);
    assert.match(await runningGraph.locator('.execution-error').innerText(), /14 rows/);
    if (process.env.FLOWYML_TEST_PREVIEWS) {
        await execute('workbench.action.closePanel');
        await execute('workbench.action.closeSidebar');
        await execute('workbench.action.maximizeEditorHideSidebar');
        await runningGraph.getByRole('button', { name: 'Fit graph' }).click();
        await runningGraph
            .locator('body')
            .screenshot({ path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'execution-dag.png') });
    }
    await runningGraph.getByRole('button', { name: 'Run overview' }).click();
    live = await studioFrame(browser, entry.run.pipeline_name, 'run');
    assert.equal(await live.locator('#run-status').textContent(), 'Failed');
    assert.equal(await live.locator('[aria-selected=true]').getAttribute('id'), 'tab-metrics');
    await live.getByRole('tab', { name: /Metrics/ }).press('ArrowLeft');
    assert.ok(await live.locator('.step[open] .failure').isVisible());
    assert.match(await live.locator('.failure').textContent(), /14 rows/);
    await live.getByRole('button', { name: 'Failed only' }).click();
    assert.equal(await live.locator('details.step').count(), 1);
    await live.getByRole('button', { name: 'Failed only' }).click();
    assert.equal(await live.locator('details.step').count(), 4);
    if (process.env.FLOWYML_TEST_PREVIEWS) {
        await execute('workbench.action.closePanel');
        await execute('workbench.action.closeSidebar');
        await execute('workbench.action.maximizeEditorHideSidebar');
        await until(
            () => live.locator('body').evaluate((body) => body.clientWidth > 680),
            'expanded run overview'
        );
        await live
            .locator('.run-page')
            .screenshot({ path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'run-overview.png') });
    }
    await page.setViewportSize({ width: 770, height: 700 });
    assert.ok(await live.locator('body').evaluate((body) => body.scrollWidth <= body.clientWidth + 1));
    const theme = vscode.workspace.getConfiguration('workbench');
    try {
        await theme.update('colorTheme', 'Default Light Modern', vscode.ConfigurationTarget.Global);
        await until(
            () => live.locator('body').evaluate((b) => b.classList.contains('vscode-light')),
            'light appearance'
        );
        assert.ok(await live.locator('.failure').isVisible());
        await theme.update('colorTheme', 'Default High Contrast', vscode.ConfigurationTarget.Global);
        await until(
            () => live.locator('body').evaluate((b) => b.classList.contains('vscode-high-contrast')),
            'high-contrast overview'
        );
        assert.ok(await live.getByRole('button', { name: 'Open JSON' }).isVisible());
    } finally {
        await theme.update('colorTheme', undefined, vscode.ConfigurationTarget.Global);
        await page.setViewportSize(originalSize);
    }
    console.log(
        'A running record refreshed to failed, preserved the active tab and exposed the failing step at narrow width and in high contrast.'
    );
    await live.getByRole('button', { name: 'View DAG' }).click();
    const datasetGraph = await studioFrame(browser, entry.run.pipeline_name, 'execution');
    await datasetGraph.getByRole('button', { name: 'Trace input features' }).click();
    assert.match(await datasetGraph.locator('#detail .dataset-profile table').innerText(), /18.5/);
    const profile = datasetGraph.locator('#detail .dataset-profile');
    await profile.getByRole('button', { name: 'Sort columns by Mean' }).click();
    assert.equal(await profile.locator('tbody tr:first-child .column-name').innerText(), 'units');
    await profile.getByRole('button', { name: 'Sort columns by Mean' }).click();
    assert.equal(await profile.locator('tbody tr:first-child .column-name').innerText(), 'price');
    await profile.getByRole('searchbox').fill('units');
    assert.equal(await profile.locator('tbody tr').count(), 1);
    await profile.getByRole('button', { name: 'Inspect column units' }).click();
    assert.ok(await profile.getByRole('img', { name: 'units ranges from 0 to 78' }).isVisible());
    assert.match(await datasetGraph.locator('#detail').innerText(), /build_features/);
    await datasetGraph.getByRole('button', { name: 'Open in run overview' }).click();
    live = await studioFrame(browser, entry.run.pipeline_name, 'run');
    await live.locator('.dataset-profile table').waitFor();
    assert.match(await live.locator('.dataset-profile table').innerText(), /18.5/);
    assert.match(await live.locator('.artifact-facts').innerText(), /6248/);
    await execute('flowyml.showRunOverview', {
        folder: entry.folder,
        run: { run_id: 'forecast-baseline-019', pipeline_name: 'Forecast baseline', project: 'forecasting' },
    });
    const baseline = await studioFrame(browser, 'Forecast baseline', 'run');
    await baseline.getByRole('button', { name: 'View DAG' }).click();
    const modelGraph = await studioFrame(browser, 'Forecast baseline', 'execution');
    await modelGraph.getByRole('button', { name: 'Trace output trained_model' }).click();
    assert.equal(
        await modelGraph.getByRole('button', { name: 'Artifact graph' }).getAttribute('aria-pressed'),
        'true'
    );
    assert.equal(await modelGraph.locator('#detail .curve .series').count(), 2);
    const loss = modelGraph.getByRole('slider', { name: 'Inspect loss samples', exact: true });
    await loss.press('Home');
    assert.equal(await loss.getAttribute('aria-valuetext'), 'Epoch 1, 0.94');
    await loss.press('ArrowRight');
    assert.equal(await loss.getAttribute('aria-valuetext'), 'Epoch 2, 0.64');
    await loss.press('Escape');
    assert.equal(await loss.getAttribute('aria-valuetext'), 'Epoch 6, 0.22');
    const plotBounds = await loss.boundingBox();
    await loss.click({ position: { x: 1, y: plotBounds.height / 2 } });
    assert.equal(await loss.getAttribute('aria-valuetext'), 'Epoch 1, 0.94');
    await modelGraph.getByRole('button', { name: 'Return loss to latest sample' }).click();
    assert.equal(await loss.getAttribute('aria-valuetext'), 'Epoch 6, 0.22');
    assert.match(await modelGraph.locator('#detail .artifact-facts').innerText(), /Sequential/);
    await modelGraph.getByRole('button', { name: 'Fit artifact path' }).click();
    await modelGraph.getByRole('button', { name: 'Open in run overview' }).click();
    const modelView = await studioFrame(browser, 'Forecast baseline', 'run');
    await modelView.locator('.curve').first().waitFor();
    assert.equal(await modelView.locator('.curve .series').count(), 2);
    assert.match(await modelView.locator('.artifact-facts').innerText(), /Sequential/);
    assert.match(await modelView.locator('.curves').innerText(), /val_loss/);
    if (process.env.FLOWYML_TEST_PREVIEWS)
        await modelView.locator('.run-page').screenshot({
            path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'model-inspector.png'),
            scale: 'css',
        });
    console.log(
        'Named graph connections opened the producer’s model training curves or dataset column profile. Step telemetry displayed sampled RAM separately from requested memory.'
    );
    if (process.env.FLOWYML_TEST_DEBUG === '1') {
        assert.ok(
            vscode.extensions.getExtension('ms-python.debugpy'),
            'The debugger must be available in the isolated test profile'
        );
        const bp = new vscode.SourceBreakpoint(
            new vscode.Location(
                vscode.Uri.file(path.join(root, 'training', 'steps.py')),
                new vscode.Position(9, 0)
            )
        );
        vscode.debug.addBreakpoints([bp]);
        let stopped = false,
            ended = false,
            debugValue;
        const listener = vscode.debug.onDidTerminateDebugSession((s) => {
            if (s.name === 'FlowyML · Training') ended = true;
        });
        const tracker = vscode.debug.registerDebugAdapterTrackerFactory('debugpy', {
            createDebugAdapterTracker: (session) => ({
                async onDidSendMessage(m) {
                    if (m.type === 'event' && m.event === 'stopped') {
                        const threadId = m.body.threadId;
                        const { stackFrames } = await session.customRequest('stackTrace', { threadId });
                        debugValue = (
                            await session.customRequest('evaluate', {
                                expression: 'result',
                                frameId: stackFrames[0].id,
                            })
                        ).result;
                        stopped = true;
                        await session.customRequest('continue', { threadId });
                    }
                },
            }),
        });
        try {
            assert.equal(await execute('flowyml.debugPipeline', ref), true);
            await until(
                () => stopped && ended,
                'a breakpoint inside the step and debugger completion',
                90000
            );
            assert.equal(debugValue, '42');
        } finally {
            listener.dispose();
            tracker.dispose();
            vscode.debug.removeBreakpoints([bp]);
        }
        console.log('Python Debugger stopped inside the step, evaluated result=42 and continued.');
    }
    await settings.update('autoShowGraph', true, vscode.ConfigurationTarget.Workspace);
    const notebookUri = vscode.Uri.file(path.join(root, 'Trial notebook.py'));
    await execute('flowyml.openNotebook', notebookUri);
    const editor = await until(
        () =>
            vscode.window.activeNotebookEditor?.notebook.uri.toString() === notebookUri.toString() &&
            vscode.window.activeNotebookEditor,
        'native notebook'
    );
    const doc = editor.notebook;
    await studioFrame(browser, 'Trial notebook.py', 'preview');
    assert.equal(vscode.window.activeNotebookEditor?.notebook.uri.toString(), notebookUri.toString());
    assert.equal(doc.notebookType, 'flowyml.notebook');
    assert.equal(doc.cellAt(2).kind, vscode.NotebookCellKind.Markup);
    await execute('notebook.selectKernel', { id: 'flowyml.kernel', extension: 'UnicoLab.flowyml-studio' });
    await execute('notebook.execute');
    await until(() => text(doc.cellAt(1)).includes('42'), 'real notebook kernel output');
    await until(
        () => doc.cellAt(3).executionSummary?.success && text(doc.cellAt(3)).includes('7'),
        'real SQL cell result'
    );
    const edit = new vscode.WorkspaceEdit(),
        cell = doc.cellAt(0);
    edit.replace(cell.document.uri, cell.document.lineAt(0).range, 'count = 50');
    assert.ok(await vscode.workspace.applyEdit(edit));
    await execute('flowyml.runReactive', cell);
    await until(() => text(doc.cellAt(1)).includes('52'), 'reactive downstream execution');
    const cellGraph = await execute('flowyml.showNotebookDag', doc);
    assert.deepEqual(cellGraph.nodes.find((n) => n.label === 'Report').dependencies, ['0']);
    const notebookView = await studioFrame(browser, cellGraph.name, 'preview');
    await notebookView.locator('#stage button.node').filter({ hasText: 'Report' }).click();
    assert.equal(await notebookView.locator('#detail h2').textContent(), 'Report');
    await notebookView.getByRole('button', { name: 'Open cell' }).click();
    try {
        await until(
            () =>
                vscode.window.activeNotebookEditor?.notebook.uri.toString() === doc.uri.toString() &&
                vscode.window.activeNotebookEditor.selection.start === 1,
            'source navigation from the notebook DAG',
            12000
        );
    } catch (error) {
        throw new Error(
            error.message +
                ' Visible notebooks: ' +
                JSON.stringify(
                    vscode.window.visibleNotebookEditors.map((e) => [
                        e.notebook.uri.path,
                        e.viewColumn,
                        e.selection.start,
                        e === vscode.window.activeNotebookEditor,
                    ])
                )
        );
    }
    assert.ok(await doc.save());
    const saved = fs.readFileSync(notebookUri.fsPath, 'utf8');
    assert.ok(
        saved.includes('count = 50') && saved.includes('id=b "Report"') && saved.includes('# author: FlowyML')
    );
    assert.equal(saved.includes('52'), false);
    console.log(
        'Native notebook ran, recomputed a dependent cell, visualized the unsaved graph and saved the original Python format.'
    );
    const snippetPath = path.join(root, 'snippet_demo.py');
    fs.writeFileSync(snippetPath, '');
    const snippetDoc = await vscode.workspace.openTextDocument(vscode.Uri.file(snippetPath));
    await vscode.window.showTextDocument(snippetDoc, vscode.ViewColumn.One);
    await execute('editor.action.insertSnippet', { langId: 'python', name: 'FlowyML connected pipeline' });
    await until(
        () => snippetDoc.getText().includes('def summarize(samples):'),
        'the packaged pipeline snippet'
    );
    await execute('leaveSnippet');
    const templateView = await studioFrame(browser, 'Example', 'preview');
    assert.equal(await templateView.locator('.edge').count(), 1);
    await snippetDoc.save();
    execFileSync(process.env.FLOWYML_TEST_PYTHON || 'python3', ['-m', 'py_compile', snippetPath]);
    console.log(
        'VS Code inserted the shipped pipeline snippet and the automatic preview connected its two steps.'
    );

    const lightFile = path.join(root, 'light_training.py');
    fs.copyFileSync(path.resolve(__dirname, '../../../examples/light_training.py'), lightFile);
    const lightDoc = await vscode.workspace.openTextDocument(vscode.Uri.file(lightFile));
    await vscode.window.showTextDocument(lightDoc, vscode.ViewColumn.One);
    const lightPreview = await studioFrame(browser, 'delivery-time-baseline', 'preview');
    assert.equal(await lightPreview.locator('.node').count(), 3);
    assert.deepEqual((await lightPreview.locator('.link title').allTextContents()).sort(), [
        'data/training',
        'data/validation',
        'models/mean',
    ]);
    assert.ok(!vscode.languages.getDiagnostics(lightDoc.uri).some((d) => d.source === 'FlowyML graph'));
    await lightPreview.getByRole('button', { name: 'Artifact graph' }).click();
    assert.equal(await lightPreview.locator('.node[data-role="artifact"]').count(), 4);
    assert.ok((await lightPreview.locator('.link[data-detour=true]').count()) > 0);
    await lightPreview.locator('.node[data-kind="model"]').click();
    assert.match(await lightPreview.locator('#detail').innerText(), /Predict the average delivery time/);
    assert.match(await lightPreview.locator('#detail .artifact-type').innerText(), /float/);
    assert.equal(await lightPreview.locator('.link.related').count(), 2);
    if (process.env.FLOWYML_TEST_PREVIEWS) {
        await execute('workbench.action.closePanel');
        await execute('workbench.action.closeSidebar');
        await page.setViewportSize({ width: 1850, height: 830 });
        await lightPreview.getByRole('button', { name: 'Fit graph' }).click();
        await lightPreview.locator('body').screenshot({
            path: path.join(process.env.FLOWYML_TEST_PREVIEWS, 'artifact-lineage.png'),
            scale: 'css',
        });
    }
    await lightPreview.getByRole('button', { name: 'Fit artifact path' }).click();
    await lightPreview.getByRole('button', { name: 'Step graph' }).click();
    assert.equal(await lightPreview.locator('.node').count(), 3);
    console.log(
        'Artifact routing, declared contracts, inline model training curves, dataset columns and navigation passed in VS Code.'
    );
}
module.exports = { run };
