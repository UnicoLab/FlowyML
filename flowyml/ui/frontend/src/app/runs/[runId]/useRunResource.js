import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchApi } from '../../../utils/api';

const REFRESH_INTERVAL = 5_000;
const REQUEST_TIMEOUT = 30_000;

export async function requestRunData(path, label, controller, options = {}) {
    const { signal } = controller;
    let onAbort;
    const cancelled = new Promise((_, reject) => {
        onAbort = () => reject(signal.reason);
        signal.addEventListener('abort', onAbort, { once: true });
    });
    const deadline = setTimeout(() => controller.abort(new Error(`${label} timed out.`)), REQUEST_TIMEOUT);
    async function read() {
        const response = await fetchApi(path, { ...options, signal });
        if (!response.ok) {
            const body = await response.json().catch(() => null);
            const detail = typeof body?.detail === 'string' ? body.detail : body?.detail?.message;
            const error = new Error(`${label} failed (HTTP ${response.status}).${detail ? ' ' + detail : ''}`);
            if (response.status === 409 && Array.isArray(body?.detail?.projects)) {
                error.projects = body.detail.projects.filter(project => project === null || typeof project === 'string');
            }
            error.status = response.status;
            throw error;
        }
        return response.status === 204 || response.headers.get('Content-Length') === '0' ? null : response.json();
    }
    try {
        // Include server discovery and decoding the response body in the request deadline.
        return await Promise.race([read(), cancelled]);
    } catch (err) {
        if (signal.aborted || err.status) throw err;
        throw new Error(`${label} failed. ${err.message}`);
    } finally {
        clearTimeout(deadline);
        signal.removeEventListener('abort', onAbort);
    }
}

// Each section owns its request and timer. A final read follows a live-to-terminal transition.
export function useRunResource(path, label, poll, { field, missing } = {}) {
    const [data, setData] = useState(null);
    const [error, setError] = useState('');
    const [projectChoices, setProjectChoices] = useState([]);
    const [loading, setLoading] = useState(Boolean(path));
    const [updatedAt, setUpdatedAt] = useState(null);
    const [revision, setRevision] = useState(0);
    const previous = useRef(null);
    const refresh = useCallback(() => setRevision(value => value + 1), []);

    useEffect(() => {
        if (!path) return;
        let disposed = false;
        let request;
        let timer;
        const shouldPoll = data => typeof poll === 'function' ? !data || poll(data) : poll;
        async function read() {
            request = new AbortController();
            setLoading(true);
            let again = shouldPoll(previous.current);
            try {
                const payload = await requestRunData(path, label, request);
                if (disposed) return;
                const value = field ? payload?.[field] : payload;
                if (!value || (field && !Array.isArray(value))) throw new Error(`${label} returned invalid data.`);
                previous.current = value;
                setData(value);
                setUpdatedAt(new Date());
                setError('');
                setProjectChoices([]);
                again = shouldPoll(value);
            } catch (err) {
                if (disposed) return;
                setProjectChoices(err.projects || []);
                if (err.projects || (missing && err.status === 404)) {
                    previous.current = null;
                    setData(null);
                    setError(err.projects ? err.message : missing);
                    again = false;
                } else {
                    setError(err.message || `${label} failed.`);
                }
            } finally {
                if (!disposed) setLoading(false);
            }
            if (again) timer = setTimeout(read, REFRESH_INTERVAL);
        }
        read();
        return () => {
            disposed = true;
            clearTimeout(timer);
            request.abort();
        };
    }, [path, label, poll, field, missing, revision]);

    return { data, setData, error, projectChoices, loading, updatedAt, refresh };
}
