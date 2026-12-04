'use strict';
const { spawnSync } = require('node:child_process');

const python = process.env.FLOWYML_TEST_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const run = spawnSync(python, ['-m', 'unittest', 'discover', '-s', 'test', '-p', 'test_*.py'], {
    stdio: 'inherit',
});
if (run.error) throw run.error;
process.exitCode = run.status ?? 1;
