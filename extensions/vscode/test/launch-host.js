'use strict';
const fs = require('node:fs');
const os = require('node:os');
const net = require('node:net');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const {
    downloadAndUnzipVSCode,
    resolveCliArgsFromVSCodeExecutablePath,
    runTests,
} = require('@vscode/test-electron');

async function availablePort() {
    const server = net.createServer();
    await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
    const { port } = server.address();
    await new Promise((resolve) => server.close(resolve));
    return port;
}

async function main() {
    const binary = process.env.VSCODE_EXECUTABLE_PATH || (await downloadAndUnzipVSCode('stable'));
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'flowyml-vscode-'));
    const workspace = path.join(root, 'Project with spaces'),
        profile = path.join(root, 'profile'),
        extensions = path.join(root, 'extensions');
    fs.mkdirSync(path.join(workspace, '.vscode'), { recursive: true });
    fs.mkdirSync(extensions);
    fs.mkdirSync(path.join(profile, 'User'), { recursive: true });
    fs.writeFileSync(
        path.join(profile, 'User', 'settings.json'),
        JSON.stringify({
            'python-envs.terminal.autoActivationType': 'off',
            'extensions.autoUpdate': false,
            'telemetry.telemetryLevel': 'off',
        })
    );
    const python = process.env.FLOWYML_TEST_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
    fs.writeFileSync(
        path.join(workspace, '.vscode', 'settings.json'),
        JSON.stringify({
            'flowyml.pythonPath': python,
            'python.defaultInterpreterPath': python,
            'workbench.startupEditor': 'none',
            'task.allowAutomaticTasks': 'off',
            'debug.toolBarLocation': 'hidden',
        })
    );
    fs.mkdirSync(path.join(workspace, 'training'));
    fs.writeFileSync(path.join(workspace, 'training', '__init__.py'), '');
    fs.writeFileSync(
        path.join(workspace, 'training', 'steps.py'),
        [
            'from flowyml import step',
            'from pathlib import Path',
            '@step(outputs=["samples"])',
            'def load():',
            '    return 40',
            '',
            '@step(inputs=["samples"], outputs=["result"])',
            'def train(samples):',
            '    result = samples + 2',
            '    Path("executed.txt").write_text(str(result))',
            '    return result',
            '',
            '@step(inputs=["samples"], outputs=["holdout"])',
            'def split_holdout(samples):',
            '    return samples // 10',
            '',
            '@step(inputs=["result", "holdout"], outputs=["score"])',
            'def evaluate(result, holdout):',
            '    return result - holdout',
            '',
            'Path("imported-entry.txt").touch()',
        ].join('\n')
    );
    fs.writeFileSync(
        path.join(workspace, 'training', 'pipeline.py'),
        [
            'from flowyml import Pipeline',
            'from .steps import load, train, split_holdout, evaluate',
            '',
            'def build():',
            '    return Pipeline.from_steps(',
            '        load,',
            '        train,',
            '        split_holdout,',
            '        evaluate,',
            '        name="Training",',
            '        enable_cache=True,',
            '        enable_checkpointing=False,',
            '    )',
            '',
        ].join('\n')
    );
    fs.writeFileSync(
        path.join(workspace, 'Trial notebook.py'),
        [
            '# /// flowyml-notebook',
            '# name: Trial',
            '# author: FlowyML',
            '# ///',
            '',
            '# %% [code] id=a "Load"',
            'count = 40',
            '',
            '# %% [code] id=b "Report"',
            'print(count + 2)',
            '',
            '# %% [markdown] id=c "Notes"',
            '# ## Notes',
            '',
            '# %% [sql] id=d "Query"',
            '# %%sql',
            '# SELECT 7 AS value',
            '',
        ].join('\n')
    );
    const [cli] = resolveCliArgsFromVSCodeExecutablePath(binary, { reuseMachineInstall: true });
    const args = ['--user-data-dir=' + profile, '--extensions-dir=' + extensions];
    const env = { ...process.env };
    delete env.VSCODE_IPC_HOOK_CLI;
    const runCli = (...flags) =>
        execFileSync(cli, [...args, ...flags], {
            env,
            stdio: 'inherit',
            shell: process.platform === 'win32',
        });
    const vsix = path.resolve(__dirname, '../dist/flowyml-studio.vsix');
    runCli('--install-extension', vsix);
    const developmentPaths = [path.join(__dirname, 'driver')];
    if (process.env.FLOWYML_TEST_DEBUG === '1') {
        const local = process.env.FLOWYML_TEST_PYTHON_EXTENSIONS;
        if (local) {
            for (const dir of fs
                .readdirSync(local)
                .filter((d) => /^ms-python\.(?:python|debugpy|vscode-python-envs)-/.test(d))) {
                developmentPaths.push(path.join(local, dir));
            }
        } else runCli('--install-extension', 'ms-python.debugpy');
    }
    const port = await availablePort();
    try {
        await runTests({
            vscodeExecutablePath: binary,
            extensionDevelopmentPath: developmentPaths,
            extensionTestsPath: path.join(__dirname, 'host.js'),
            launchArgs: [
                workspace,
                ...args,
                '--remote-debugging-address=127.0.0.1',
                '--remote-debugging-port=' + port,
            ],
            extensionTestsEnv: { FLOWYML_TEST_ROOT: workspace, FLOWYML_TEST_CDP_PORT: String(port) },
            reuseMachineInstall: true,
        });
    } finally {
        if (process.env.FLOWYML_KEEP_TEST_PROFILE) console.log('Test profile: ' + root);
        else fs.rmSync(root, { recursive: true, force: true, maxRetries: 3, retryDelay: 200 });
    }
}
main().catch((e) => {
    console.error(e);
    process.exitCode = 1;
});
