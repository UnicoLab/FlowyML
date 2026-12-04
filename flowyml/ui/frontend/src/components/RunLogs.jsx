import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Activity } from 'lucide-react';
import { fetchApi, getBaseUrl } from '../utils/api';
import { runApiPath } from '../utils/runPath';

const STREAM_IDLE_MS = 15_000;
const TAIL_TIMEOUT_MS = 30_000;
const POLL_INTERVAL_MS = 2_500;
const STREAM_RETRY_MS = 30_000;
const PAGE_SIZE = 65_536;
const PREVIEW_LENGTH = 8_192;

// Server offsets count Unicode code points. A browser counts UTF-16 code units.
function logLength(text) {
    if (!/[\uD800-\uDBFF]/.test(text)) return text.length;
    let length = 0;
    for (const _ of text) length++;
    return length;
}

function lastLines(text, limit) {
    let start = text.length;
    for (let i = 0; i < limit; i++) {
        if (start === 0) return text;
        start = text.lastIndexOf('\n', start - 1);
        if (start < 0) return text;
    }
    return text.slice(start + 1);
}

function addOutput(blocks, page, minimal) {
    const previous = page.reset ? [] : blocks;
    if (!page.logs) return previous;
    if (minimal) {
        const tail = lastLines((previous[0] || '') + page.logs, 11);
        if (tail.length <= PREVIEW_LENGTH) return [tail];
        let start = tail.length - PREVIEW_LENGTH;
        if (/[\uDC00-\uDFFF]/.test(tail[start])) start++;
        return ['…' + tail.slice(start)];
    }
    // Keep old text nodes intact when a new page arrives; coalesce small live updates.
    const last = previous[previous.length - 1];
    if (last && last.length + page.logs.length <= PAGE_SIZE) {
        return [...previous.slice(0, -1), last + page.logs];
    }
    return [...previous, page.logs];
}

export function RunLogs(props) {
    const channel = JSON.stringify([runApiPath(props.runId, props.project), props.stepName, Boolean(props.minimal)]);
    return <LogViewer key={channel} {...props} />;
}

function LogViewer({ runId, project, stepName, isRunning, maxHeight = 'max-h-96', minimal = false }) {
    const [blocks, setBlocks] = useState([]);
    const [following, setFollowing] = useState(true);
    const [status, setStatus] = useState('connecting');
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const position = useRef({ offset: 0, cursor: '' });
    const viewport = useRef(null);
    const followEnd = useRef(true);

    useLayoutEffect(() => {
        if (viewport.current && followEnd.current) viewport.current.scrollTop = viewport.current.scrollHeight;
    }, [blocks]);

    useEffect(() => {
        let disposed = false;
        let stream;
        let request;
        let idleTimer;
        let pollTimer;
        let retryStreamAt = 0;
        setStatus('connecting');

        function query() {
            const { offset, cursor } = position.current;
            const params = new URLSearchParams({ offset: String(offset), page_size: String(PAGE_SIZE) });
            if (cursor) params.set('cursor', cursor);
            if (stepName) params.set('step', stepName);
            return params;
        }

        function accept(page) {
            if (typeof page.logs !== 'string' || !Number.isSafeInteger(page.offset) || page.offset < 0 || typeof page.cursor !== 'string') {
                throw new Error('Unable to decode the log update.');
            }
            const { offset, cursor } = position.current;
            const repeated = page.offset === offset && page.cursor === cursor;
            // An unavailable provider may only have an empty snapshot. Retry from
            // the last verified cursor so the reader keeps their recorded output.
            const keepPrevious = page.error && page.reset && !page.logs && offset > 0;
            if (!repeated && !keepPrevious) {
                if (page.offset !== (page.reset ? 0 : offset) + logLength(page.logs)
                    || (!page.reset && cursor && page.offset === offset && page.cursor !== cursor)) {
                    throw new Error('Log updates arrived out of order.');
                }
                position.current = { offset: page.offset, cursor: page.cursor };
            }
            if (!keepPrevious && !repeated && (page.reset || page.logs)) {
                setBlocks(previous => addOutput(previous, page, minimal));
            }
            setError(page.error || '');
            const finished = !page.has_more && (page.finished || (page.error && page.retryable === false));
            const catchingUp = Boolean(page.has_more);
            setStatus(finished ? (page.error ? 'unavailable' : 'finished') : catchingUp ? 'catching-up' : 'live');
            const advanced = !keepPrevious && !repeated;
            return { finished, advanced, replayed: !advanced && (Boolean(page.logs) || catchingUp) };
        }

        function closeStream() {
            clearTimeout(idleTimer);
            if (!stream) return;
            stream.onmessage = null;
            stream.onerror = null;
            stream.close();
            stream = null;
        }

        function switchToPolling() {
            closeStream();
            retryStreamAt = Date.now() + STREAM_RETRY_MS;
            setStatus('reconnecting');
            poll();
        }

        async function poll() {
            const current = new AbortController();
            request = current;
            const deadline = setTimeout(() => current.abort(), TAIL_TIMEOUT_MS);
            let delay = POLL_INTERVAL_MS;
            try {
                const res = await fetchApi(runApiPath(runId, project, '/logs/tail', query()), { signal: current.signal });
                if (!res.ok) throw new Error(`Unable to read logs (HTTP ${res.status}).`);
                const page = await res.json();
                if (disposed) return;
                const { finished, advanced } = accept(page);
                if (finished) return;
                if (page.has_more && advanced) delay = 0;
            } catch (err) {
                if (disposed) return;
                setError(current.signal.aborted ? 'The log request timed out.' : err.message);
                setStatus('reconnecting');
            } finally {
                clearTimeout(deadline);
                request = null;
            }
            pollTimer = setTimeout(() => delay > 0 && Date.now() >= retryStreamAt ? connect() : poll(), delay);
        }

        async function connect() {
            try {
                const base = await getBaseUrl();
                if (disposed) return;
                const source = new EventSource(base + runApiPath(runId, project, '/logs/stream', query()), { withCredentials: true });
                stream = source;
                // The server sends a page even when no lines were written. A buffering
                // proxy can leave the connection open without delivering those pages.
                const watch = () => {
                    clearTimeout(idleTimer);
                    idleTimer = setTimeout(switchToPolling, STREAM_IDLE_MS);
                };
                watch();
                source.onmessage = event => {
                    if (stream !== source) return;
                    try {
                        const { finished, replayed } = accept(JSON.parse(event.data));
                        if (finished) closeStream();
                        else if (!replayed) watch();
                    } catch {
                        switchToPolling();
                    }
                };
                source.onerror = () => { if (stream === source) switchToPolling(); };
            } catch {
                if (!disposed) switchToPolling();
            }
        }

        connect();
        return () => {
            disposed = true;
            clearTimeout(pollTimer);
            closeStream();
            request?.abort();
        };
    }, [runId, project, stepName, minimal, attempt]);

    function jumpToEnd() {
        if (viewport.current) viewport.current.scrollTop = viewport.current.scrollHeight;
        followEnd.current = true;
        setFollowing(true);
    }

    return (
        <div className="bg-slate-900 rounded-lg p-4 font-mono text-sm">
            <div ref={viewport} role="region" aria-label={stepName ? `${stepName} log output` : 'Job log output'}
                tabIndex={blocks.length ? 0 : undefined} className={`overflow-auto ${maxHeight}`}
                onScroll={event => {
                    const panel = event.currentTarget;
                    followEnd.current = panel.scrollHeight - panel.clientHeight - panel.scrollTop < 32;
                    setFollowing(followEnd.current);
                }}>
                {blocks.length > 0 && (
                    <pre className="text-green-400 whitespace-pre-wrap break-words">{minimal
                        ? lastLines(blocks[0].trimEnd(), 10)
                        : blocks.map((block, index) => <span key={index}>{block}</span>)}</pre>
                )}
            </div>
            {!minimal && !following && blocks.length > 0 && (
                <button type="button" className="mt-2 text-sm text-sky-300 underline" onClick={jumpToEnd}>Jump to latest</button>
            )}
            {error && (
                <div role="status" className="text-amber-400">
                    <span>{error}</span>
                    {status === 'live' && <span className="ml-2">Retrying automatically…</span>}
                </div>
            )}
            {status === 'unavailable' && (
                <button type="button" onClick={() => setAttempt(value => value + 1)}
                    className="mt-2 text-sm text-sky-300 underline">Retry logs</button>
            )}
            {status === 'catching-up' ? (
                <div role="status" className="text-slate-400">Loading log history…</div>
            ) : status === 'reconnecting' ? (
                <div role="status" className="text-amber-400">Reconnecting…</div>
            ) : blocks.length === 0 && !error ? (
                <div className="text-slate-400">{status === 'finished' ? 'No output recorded.' : 'Waiting for output…'}</div>
            ) : !minimal && status === 'live' && !error ? (
                <div className="mt-2 text-amber-400 flex items-center gap-2">
                    <Activity size={14} /> {isRunning ? 'Live' : 'Following logs…'}
                </div>
            ) : null}
        </div>
    );
}
