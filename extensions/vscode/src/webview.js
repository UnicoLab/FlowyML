'use strict';
const vscode = require('vscode');
const fs = require('node:fs');
const crypto = require('node:crypto');

function studioPanel(context, type, title, column, page) {
    const media = vscode.Uri.joinPath(context.extensionUri, 'media');
    const panel = vscode.window.createWebviewPanel(type, title, column, {
        enableScripts: true,
        localResourceRoots: [media],
        retainContextWhenHidden: true,
    });
    setStudioPage(context, panel, page);
    return panel;
}

function setStudioPage(context, panel, page) {
    const media = vscode.Uri.joinPath(context.extensionUri, 'media');
    const web = panel.webview;
    const asset = (name) => web.asWebviewUri(vscode.Uri.joinPath(media, name)).toString();
    const mode =
        vscode.workspace.getConfiguration('flowyml').get('graphView') === 'artifacts' ? 'artifacts' : 'steps';
    const nonce = crypto.randomBytes(18).toString('hex');
    const icons = fs.readFileSync(context.asAbsolutePath('media/icons.html'), 'utf8');
    const body = fs.readFileSync(context.asAbsolutePath('media/' + page + '.html'), 'utf8');
    // Filenames and templates are shipped with the extension. Workspace data arrives only via messages.
    web.html = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src ' +
            web.cspSource +
            (page === 'graph' ? " 'unsafe-inline'" : '') +
            "; script-src 'nonce-" +
            nonce +
            '\'">',
        '<link rel="stylesheet" href="' + asset('studio.css') + '">',
        '<link rel="stylesheet" href="' + asset(page + '.css') + '">',
        '<link rel="stylesheet" href="' +
            asset('artifactProfile.css') +
            '"></head><body data-graph-mode="' +
            mode +
            '">',
        icons,
        body,
        '<script nonce="' + nonce + '" src="' + asset('display.js') + '"></script>',
        '<script nonce="' + nonce + '" src="' + asset('artifactProfile.js') + '"></script>',
        page === 'graph'
            ? '<script nonce="' + nonce + '" src="' + asset('artifactGraph.js') + '"></script>'
            : '',
        '<script nonce="' + nonce + '" src="' + asset(page + '.js') + '"></script></body></html>',
    ].join('');
}
module.exports = { studioPanel, setStudioPage };
