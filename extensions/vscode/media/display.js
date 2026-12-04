'use strict';

function statusLabel(status) {
    return (status.charAt(0).toUpperCase() + status.slice(1)).replaceAll('_', ' ');
}
function statusGroup(status) {
    return ['completed', 'succeeded', 'success', 'passed'].includes(status)
        ? 'good'
        : ['failed', 'error', 'aborted', 'timed_out'].includes(status)
          ? 'bad'
          : ['running', 'in_progress', 'starting', 'finalizing'].includes(status)
            ? 'live'
            : status === 'cached'
              ? 'cached'
              : '';
}
function duration(n) {
    if (n === null || n === undefined) return '—';
    if (n === 0) return '0 s';
    if (n < 1) return n < 0.001 ? '<1 ms' : Math.round(n * 1000) + ' ms';
    if (n < 60) return Number(n.toFixed(2)) + ' s';
    const seconds = Math.floor(n);
    return (
        (seconds >= 3600 ? Math.floor(seconds / 3600) + ' h ' : '') +
        Math.floor((seconds % 3600) / 60) +
        ' m ' +
        (seconds % 60) +
        ' s'
    );
}
