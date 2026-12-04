import { useState, useEffect } from 'react';

const CONFIG_TIMEOUT_MS = 5_000;
let configCache = null;
let configRequest;

async function loadConfig() {
  const controller = new AbortController();
  const deadline = setTimeout(() => {
    controller.abort(new DOMException('Dashboard configuration request timed out.', 'TimeoutError'));
  }, CONFIG_TIMEOUT_MS);
  try {
    const response = await fetch('/api/config', { signal: controller.signal, cache: 'no-store' });
    if (!response.ok) throw new Error(`Dashboard configuration request failed (HTTP ${response.status}).`);
    const config = await response.json();
    if (config?.execution_mode !== 'local' && config?.execution_mode !== 'remote') {
      throw new Error('Dashboard configuration is missing a valid execution mode.');
    }
    if (config.execution_mode === 'remote') {
      const configured = config.remote_server_url ?? '';
      if (configured === '') return { ...config, remote_server_url: '' };
      const base = typeof configured === 'string' ? configured.trim() : '';
      if (!/^(?:https?:\/\/|\/)[^?#]*$/i.test(base)) throw new Error('Dashboard configuration has an invalid remote server URL.');
      const target = new URL(base, window.location.origin);
      if (!['http:', 'https:'].includes(target.protocol)) {
        throw new Error('Dashboard configuration has an invalid remote server URL.');
      }
      return { ...config, remote_server_url: base };
    }
    return config;
  } finally {
    clearTimeout(deadline);
  }
}

async function discoverConfig() {
  try {
    return await loadConfig();
  } catch {
    // Retry only discovery. The caller's API operation is dispatched once its route is known.
    await new Promise(resolve => setTimeout(resolve, 500));
    return loadConfig();
  }
}

export const getConfig = async signal => {
  if (signal?.aborted) throw signal.reason;
  if (configCache) return configCache;
  if (!configRequest) {
    configRequest = discoverConfig()
      .then(config => { configCache = config; return config; })
      .finally(() => { configRequest = null; });
  }
  if (!signal) return configRequest;
  // A cancelled page can leave immediately while other consumers share discovery.
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(signal.reason);
    signal.addEventListener('abort', onAbort, { once: true });
    configRequest.then(resolve, reject).finally(() => signal.removeEventListener('abort', onAbort));
  });
};

export const getBaseUrl = async signal => {
  const config = await getConfig(signal);
  if (config.execution_mode === 'remote') {
    return config.remote_server_url.replace(/\/+$/, '');
  }
  return '';
};

/**
 * Build an absolute WebSocket URL for an API path.
 *
 * Mirrors getBaseUrl(): in remote-execution mode the API lives on a different
 * origin than the page, and hardcoding window.location.host connected the
 * socket to the wrong server (which then fell back to polling).
 *
 * @param {string} endpoint - Path beginning with `/ws/`.
 * @returns {Promise<string>} Absolute ws:// or wss:// URL.
 */
export const getWebSocketUrl = async (endpoint) => {
    const path = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
    const baseUrl = await getBaseUrl();

    if (baseUrl) {
        // Reuse the configured API origin, swapping http(s) for ws(s).
        const url = new URL(path, baseUrl);
        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
        return url.toString();
    }

    const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${wsProtocol}//${window.location.host}${path}`;
};

export const fetchApi = async (endpoint, options = {}) => {
  const baseUrl = await getBaseUrl(options.signal);
  if (options.signal?.aborted) throw options.signal.reason;
  // Ensure endpoint starts with /
  const path = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
  const url = `${baseUrl}${path}`;

  return fetch(url, { credentials: 'include', ...options });
};

/**
 * Fetch an API endpoint and return its parsed JSON body, throwing on failure.
 *
 * `fetchApi` returns the raw Response, and most call sites went straight to
 * `.json()` without checking `.ok`. An error body then parsed cleanly, the
 * expected field came back `undefined`, and the page rendered its empty state -
 * so a failing backend was indistinguishable from an account with no data.
 *
 * @param {string} endpoint - API path.
 * @param {RequestInit} [options] - Passed through to fetch.
 * @returns {Promise<any>} Parsed response body.
 * @throws {ApiError} When the response status is not ok.
 */
export const fetchJson = async (endpoint, options = {}) => {
    const response = await fetchApi(endpoint, options);

    if (!response.ok) {
        let detail = `Request failed with status ${response.status}`;
        try {
            const body = await response.json();
            // FastAPI uses `detail`; the app-wide handler uses `message`.
            detail = body?.detail || body?.message || detail;
            if (typeof detail !== 'string') detail = JSON.stringify(detail);
        } catch {
            // Non-JSON body: keep the status-based message.
        }
        throw new ApiError(detail, response.status);
    }

    // 204 and other empty bodies must not blow up the caller.
    if (response.status === 204) return null;

    return response.json();
};

/** Error carrying the HTTP status alongside the server's message. */
export class ApiError extends Error {
    constructor(message, status) {
        super(message);
        this.name = 'ApiError';
        this.status = status;
    }
}

export const useConfig = () => {
  const [config, setConfig] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function read() {
      try {
        const cfg = await getConfig(controller.signal);
        if (!controller.signal.aborted) {
          setConfig(cfg);
          setLoading(false);
        }
      } catch {
        if (!controller.signal.aborted) {
          setLoading(false);
          timer = setTimeout(read, CONFIG_TIMEOUT_MS);
        }
      }
    }
    read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, []);

  return { config, loading };
};
