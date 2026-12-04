import { fetchApi } from './api';

export function scopedPath(path, project, query = {}) {
    const params = new URLSearchParams(query);
    if (project) params.set('project', project);
    const search = params.toString();
    return search ? `${path}?${search}` : path;
}

export async function fetchProjectData(url, signal) {
    const response = await fetchApi(url, { signal });
    const data = await response.json();
    if (!response.ok || data.error) {
        const message = data.error || (typeof data.detail === 'string' && data.detail);
        throw new Error(message || `Request failed (${response.status})`);
    }
    return data;
}
