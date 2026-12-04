import React, { lazy, Suspense, useEffect, useState } from 'react';
import { fetchApi } from '../../utils/api';
import { comparisonPath, runKey } from '../../utils/runPath';
import { useSearchParams, useNavigate } from 'react-router-dom';
import { PlayCircle, RefreshCw, GitCompare, CheckSquare, X } from 'lucide-react';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { needsRunRefresh } from '../../utils/runStatus';
import { useProject } from '../../contexts/ProjectContext';
import { NavigationTree } from '../../components/NavigationTree';

const RunDetailsPanel = lazy(() => import('../../components/RunDetailsPanel').then(module => ({ default: module.RunDetailsPanel })));

export function Runs() {
    const [searchParams, setSearchParams] = useSearchParams();
    const { selectedProject, selectProject } = useProject();
    const linkedProject = searchParams.get('project');
    const pipelineFilter = searchParams.get('pipeline');
    const project = linkedProject || selectedProject;
    const unassigned = !project && searchParams.get('unassigned') === 'true';
    useEffect(() => {
        if (!linkedProject) return;
        selectProject(linkedProject);
        const params = new URLSearchParams(searchParams);
        params.delete('project');
        setSearchParams(params, { replace: true });
    }, [linkedProject, searchParams, selectProject, setSearchParams]);
    return <RunsExplorer key={JSON.stringify([project, pipelineFilter, unassigned])}
        project={project} pipelineFilter={pipelineFilter} unassigned={unassigned} />;
}

function RunsExplorer({ project, pipelineFilter, unassigned }) {
    const [runs, setRuns] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [refresh, setRefresh] = useState(0);
    const [selectedId, setSelectedId] = useState(null);
    const [selectionMode, setSelectionMode] = useState('single');
    const [selectedRunIds, setSelectedRunIds] = useState([]);
    const selectedRun = runs.find(run => runKey(run) === selectedId);
    const navigate = useNavigate();

    useEffect(() => {
        const controller = new AbortController();
        let timer;
        const params = new URLSearchParams({ limit: '100' });
        if (project) params.set('project', project);
        if (unassigned) params.set('unassigned', 'true');
        if (pipelineFilter) params.set('pipeline_name', pipelineFilter);
        setLoading(true);
        const loadRuns = async () => {
            try {
                const res = await fetchApi(`/api/runs/?${params}`, { signal: controller.signal });
                if (!res.ok) throw new Error('Unable to refresh runs.');
                const data = await res.json();
                if (controller.signal.aborted) return;
                if (data.error) throw new Error(data.error);
                const updated = data.runs || [];
                setRuns(updated);
                const keys = new Set(updated.map(runKey));
                setSelectedRunIds(previous => previous.filter(key => keys.has(key)));
                setError('');
                timer = setTimeout(loadRuns, updated.some(needsRunRefresh) ? 5000 : 30000);
            } catch (err) {
                if (controller.signal.aborted) return;
                setError(err.message);
                timer = setTimeout(loadRuns, 5000);
            } finally {
                if (!controller.signal.aborted) setLoading(false);
            }
        };
        loadRuns();
        return () => { controller.abort(); clearTimeout(timer); };
    }, [project, pipelineFilter, unassigned, refresh]);

    const handleRunSelect = (run) => {
        if (selectionMode === 'single') {
            setSelectedId(runKey(run));
        }
    };

    const toggleSelectionMode = () => {
        if (selectionMode === 'single') {
            setSelectionMode('multi');
            setSelectedRunIds([]);
        } else {
            setSelectionMode('single');
            setSelectedRunIds([]);
        }
    };

    const handleMultiSelect = (runId, checked) => {
        if (checked) {
            setSelectedRunIds(prev => [...prev, runId]);
        } else {
            setSelectedRunIds(prev => prev.filter(id => id !== runId));
        }
    };

    const handleCompare = () => {
        if (selectedRunIds.length >= 2) {
            const selectedRuns = selectedRunIds.map(key => runs.find(run => runKey(run) === key)).filter(Boolean);
            if (selectedRuns.length >= 2) navigate(comparisonPath(selectedRuns));
        }
    };

    return (
        <div className="h-screen flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-900">
            {/* Header */}
            <div className="bg-white dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 px-6 py-4 shrink-0">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 max-w-[1800px] mx-auto">
                    <div>
                        <h1 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
                            <PlayCircle className="text-blue-500" />
                            Pipeline Runs
                        </h1>
                        <p className="text-sm text-slate-600 dark:text-slate-400">
                            Monitor and track all your pipeline executions
                        </p>
                    </div>
                    <div className="flex items-center gap-3">
                        {error && <span role="status" className="text-sm text-amber-700">{error}</span>}
                        {selectionMode === 'multi' ? (
                            <>
                                <span className="text-sm text-slate-500 mr-2">
                                    {selectedRunIds.length} selected
                                </span>
                                <Button
                                    size="sm"
                                    variant="primary"
                                    disabled={selectedRunIds.length < 2}
                                    onClick={handleCompare}
                                >
                                    <GitCompare size={16} className="mr-2" />
                                    Compare
                                </Button>
                                <Button variant="ghost" size="sm" onClick={toggleSelectionMode}>
                                    <X size={16} className="mr-2" />
                                    Cancel
                                </Button>
                            </>
                        ) : (
                            <Button variant="outline" size="sm" onClick={toggleSelectionMode}>
                                <CheckSquare size={16} className="mr-2" />
                                Select to Compare
                            </Button>
                        )}

                        <Button variant="outline" size="sm" onClick={() => setRefresh(n => n + 1)} disabled={loading}>
                            <RefreshCw size={16} className={`mr-2 ${loading ? 'animate-spin' : ''}`} />
                            Refresh
                        </Button>
                    </div>
                </div>
            </div>

            {/* Main Content */}
            <div className="flex-1 overflow-hidden">
                <div className="h-full max-w-[1800px] mx-auto px-6 py-6">
                    <div className="h-full flex flex-col md:flex-row gap-4 md:gap-6">
                        {/* Left Sidebar - Navigation */}
                        <div className="w-full md:w-[320px] shrink-0 flex flex-col bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden shadow-sm h-[280px] md:h-auto">
                            <div className="p-3 border-b border-slate-200 dark:border-slate-700 bg-slate-50/50 dark:bg-slate-800/50 flex justify-between items-center">
                                <h3 className="text-xs font-semibold text-slate-500 uppercase tracking-wider">Explorer</h3>
                                {pipelineFilter && (
                                    <Badge variant="secondary" className="text-[10px]">
                                        Filtered: {pipelineFilter}
                                    </Badge>
                                )}
                            </div>
                            <div className="flex-1 min-h-0">
                                <NavigationTree
                                    mode="runs"
                                    projectId={project}
                                    items={runs}
                                    loading={loading && !runs.length}
                                    onSelect={handleRunSelect}
                                    selectedId={selectedId}
                                    selectionMode={selectionMode}
                                    selectedIds={selectedRunIds}
                                    onMultiSelect={handleMultiSelect}
                                />
                            </div>
                        </div>

                        {/* Right Content - Details Panel or Empty State */}
                        <div className="flex-1 min-w-0 bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden shadow-sm">
                            {selectedRun ? (
                                <Suspense fallback={<p role="status" className="p-6 text-sm text-slate-500">Loading run details…</p>}>
                                    <RunDetailsPanel run={selectedRun} key={selectedId} onClose={() => setSelectedId(null)}
                                        onProjectUpdate={(run, newProject) => {
                                            setSelectedId(!project || project === newProject ? runKey({ ...run, project: newProject }) : null);
                                            setRefresh(value => value + 1);
                                        }} />
                                </Suspense>
                            ) : (
                                <div className="h-full flex flex-col items-center justify-center text-center p-8 bg-slate-50/50 dark:bg-slate-900/50">
                                    <div className="w-20 h-20 bg-gradient-to-br from-blue-100 to-blue-200 dark:from-blue-900/30 dark:to-blue-800/30 rounded-full flex items-center justify-center mb-6">
                                        <PlayCircle size={40} className="text-blue-500" />
                                    </div>
                                    <h2 className="text-2xl font-bold text-slate-900 dark:text-white mb-2">
                                        Select a Run
                                    </h2>
                                    <p className="text-slate-500 max-w-md mb-6">
                                        Choose a run from the sidebar to view execution details, logs, and artifacts.
                                    </p>
                                    <div className="bg-slate-900 dark:bg-slate-950 rounded-lg p-4 max-w-md mx-auto text-left shadow-lg">
                                        <p className="text-xs text-slate-400 mb-2">Run a pipeline from the CLI:</p>
                                        <pre className="text-sm font-mono text-slate-300 overflow-x-auto">
                                            <code>{`flowyml run my_pipeline`}</code>
                                        </pre>
                                    </div>
                                </div>
                            )}
                        </div>
                    </div>
                </div>
            </div>
        </div>
    );
}
