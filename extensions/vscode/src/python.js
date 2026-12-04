'use strict';
const vscode = require('vscode');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

function trusted() {
    if (!vscode.workspace.isTrusted) throw new Error('Trust this workspace to use its Python environment.');
}

async function interpreter(uri) {
    trusted();
    const folder =
        vscode.workspace.getWorkspaceFolder(uri) ||
        (uri.scheme === 'untitled' ? vscode.workspace.workspaceFolders?.[0] : undefined);
    const resource = uri.scheme === 'untitled' && folder ? folder.uri : uri;
    const setting = vscode.workspace.getConfiguration('flowyml', resource).get('pythonPath', '').trim();
    if (setting)
        return setting.replaceAll('${workspaceFolder}', folder?.uri.fsPath || path.dirname(uri.fsPath));
    const python = vscode.extensions.getExtension('ms-python.python');
    if (python) {
        try {
            const api = (await python.activate()).environments;
            const active = api.getActiveEnvironmentPath(resource);
            const executable = (await api.resolveEnvironment(active))?.executable?.uri?.fsPath;
            if (executable) return executable;
        } catch {
            /* Continue with workspace and system interpreters. */
        }
    }
    const root = folder?.uri.fsPath || path.dirname(uri.fsPath);
    const local = path.join(
        root,
        '.venv',
        ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python'])
    );
    return fs.existsSync(local) ? local : process.platform === 'win32' ? 'python' : 'python3';
}

function environment() {
    return { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUNBUFFERED: '1' };
}

function collect(executable, args, { cwd, input = '', signal, log }) {
    return new Promise((resolve, reject) => {
        const child = spawn(executable, args, { cwd, env: environment(), signal, windowsHide: true });
        const chunks = [];
        let size = 0,
            errors = '';
        child.stdout.on('data', (chunk) => {
            size += chunk.length;
            if (size > 32 * 1024 * 1024) {
                child.kill();
                return;
            }
            chunks.push(chunk);
        });
        child.stderr.setEncoding('utf8').on('data', (s) => {
            errors = (errors + s).slice(-6000);
            log?.append(s);
        });
        child.on('error', reject);
        child.stdin.on('error', () => {});
        child.on('close', (code) => {
            if (size > 32 * 1024 * 1024)
                return reject(new Error('The result exceeds 32 MB. Open a smaller workspace folder.'));
            if (code !== 0)
                return reject(
                    new Error(errors.trim().split('\n').at(-1) || 'Python exited with code ' + code)
                );
            try {
                resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
            } catch (e) {
                reject(new Error('Python returned an unreadable result: ' + e.message));
            }
        });
        child.stdin.end(input);
    });
}
module.exports = { trusted, interpreter, environment, collect };
