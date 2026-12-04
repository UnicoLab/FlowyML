// A missing project requests a legacy, unqualified lookup. An empty value selects
// a run or artifact explicitly recorded without a project.
export function withProject(path, project, query = {}) {
    const params = new URLSearchParams(query);
    if (project !== undefined) params.set('project', project ?? '');
    const search = params.toString();
    return search ? `${path}?${search}` : path;
}

export function runPath(runId, project) {
    return withProject(`/runs/${encodeURIComponent(runId)}`, project);
}

export function runApiPath(runId, project, section = '', query = {}) {
    return withProject(`/api/runs/${encodeURIComponent(runId)}${section}`, project, query);
}

export function assetApiPath(artifactId, project, section) {
    return withProject(`/api/assets/${encodeURIComponent(artifactId)}${section}`, project);
}

export function producerProject(asset) {
    return asset.run_project !== undefined ? asset.run_project : asset.project;
}

export function runKey({ run_id, project }) {
    return JSON.stringify([run_id, project ?? null]);
}

export function comparisonPath(runs) {
    const params = new URLSearchParams();
    for (const run of runs) {
        params.append('run', run.run_id);
        if (run.project !== undefined) params.append('project', run.project ?? '');
    }
    return `/compare?${params}`;
}

export function comparedRuns(params) {
    const runs = [];
    for (const [key, value] of params) {
        if (key === 'run' && value) runs.push({ run_id: value });
        if (key === 'project' && runs.length) runs[runs.length - 1].project = value || null;
    }
    if (runs.length) return runs;
    const ids = params.get('runs')?.split(',') ?? [params.get('run1'), params.get('run2')];
    return ids.filter(Boolean).map(run_id => ({ run_id }));
}
