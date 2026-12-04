(() => {
    'use strict';
    let lastRevision = -1;
    let fetching = false;
    let state = {};
    function dispatch(data) {
        window.dispatchEvent(new MessageEvent('message', { data }));
    }
    async function refresh() {
        if (fetching) return;
        fetching = true;
        try {
            const response = await fetch('state');
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (lastRevision !== data.revision) {
                lastRevision = data.revision;
                if (!data.graph) dispatch({ reset: true });
                dispatch(data);
            }
        } catch {
            document.getElementById('status').textContent = 'Zed disconnected';
            lastRevision = -1;
        } finally {
            fetching = false;
        }
    }
    window.acquireVsCodeApi = function acquireVsCodeApi() {
        return {
            getState: () => state,
            setState: (next) => {
                state = next;
            },
            postMessage: async (message) => {
                if (message.action === 'ready') {
                    refresh();
                    setInterval(refresh, 550);
                    return;
                }
                const result = await fetch('action', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ ...message, revision: lastRevision }),
                });
                if (result.ok) await refresh();
            },
        };
    };
})();
