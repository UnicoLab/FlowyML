import React, { useState, useEffect, useRef } from 'react';
import { fetchApi } from '../utils/api';
import {
    PlayCircle,
    Calendar,
    Clock,
    CheckCircle,
    XCircle,
    Activity,
    ArrowRight,
    Box,
    FileText,
    Layers,
    X,
    Terminal,
    Cpu
} from 'lucide-react';
import { Card } from './ui/Card';
import { Badge } from './ui/Badge';
import { Button } from './ui/Button';
import { formatDate } from '../utils/date';
import { Link } from 'react-router-dom';
import { runApiPath, runPath } from '../utils/runPath';
import { motion } from 'framer-motion';
import { StatusBadge } from './ui/ExecutionStatus';
import { PipelineGraph } from './PipelineGraph';
import { ProjectSelector } from './ProjectSelector';
import { RunLogs } from './RunLogs';
import { needsRunRefresh, stepStatus } from '../utils/runStatus';

export function RunDetailsPanel({ run, onClose, onProjectUpdate }) {
    const [localDetails, setLocalDetails] = useState(null);
    const [artifacts, setArtifacts] = useState(null);
    const [error, setError] = useState('');
    const [activeTab, setActiveTab] = useState('overview');
    const [logSelection, setLogSelection] = useState(null);
    const projectMutation = useRef(null);
    useEffect(() => () => {
        projectMutation.current?.abort();
        projectMutation.current = null;
    }, []);
    const [currentProject, setCurrentProject] = useState(run?.project);

    useEffect(() => { setCurrentProject(run?.project); }, [run?.project]);

    useEffect(() => {
        if (!run) return;
        const controller = new AbortController();
        const fetchSection = async () => {
            try {
                setError('');
                if (activeTab === 'artifacts') {
                    const res = await fetchApi(runApiPath(run.run_id, run.project, '/artifacts'), { signal: controller.signal });
                    if (!res.ok) throw new Error('Unable to load run artifacts.');
                    const data = await res.json();
                    if (!controller.signal.aborted) setArtifacts(data.artifacts || []);
                } else if (activeTab === 'steps' && !run.is_remote && needsRunRefresh(run)) {
                    // Local step heartbeats are injected by the run detail endpoint.
                    const res = await fetchApi(runApiPath(run.run_id, run.project), { signal: controller.signal });
                    if (!res.ok) throw new Error('Unable to refresh step heartbeats.');
                    const data = await res.json();
                    if (!controller.signal.aborted) setLocalDetails({ run, data });
                }
            } catch (err) {
                if (!controller.signal.aborted) setError(err.message);
            }
        };
        fetchSection();
        return () => controller.abort();
    }, [run, activeTab]);

    const handleProjectUpdate = async (newProject) => {
        if (projectMutation.current) return;
        const controller = new AbortController();
        projectMutation.current = controller;
        try {
            const res = await fetchApi(runApiPath(run.run_id, run.project, '/project'), {
                method: 'PUT', signal: controller.signal,
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({ project_name: newProject })
            });
            if (!res.ok) {
                const { detail } = await res.json();
                throw new Error((typeof detail === 'string' ? detail : detail?.message) || 'Unable to update project.');
            }
            if (controller.signal.aborted) return;
            setCurrentProject(newProject);
            onProjectUpdate?.(run, newProject);
        } catch (error) {
            if (!controller.signal.aborted) setError(error.message);
        } finally {
            if (projectMutation.current === controller) projectMutation.current = null;
        }
    };

    if (!run) return null;

    const runData = localDetails?.run === run ? localDetails.data : run;
    const steps = Object.keys(runData.steps || {});
    const hasJobLog = Boolean(runData.remote_job_id);
    const selectedLog = steps.includes(logSelection) || (hasJobLog && logSelection === '') ? logSelection : steps[0] || '';


    return (
        <div className="h-full flex flex-col bg-white dark:bg-slate-900">
            {/* Header */}
            <div className="p-6 border-b border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-800/50">
                <div className="flex items-start justify-between mb-4">
                    <div className="flex items-center gap-4">
                        <div className="p-3 bg-blue-100 dark:bg-blue-900/30 rounded-xl text-blue-600 dark:text-blue-400">
                            <PlayCircle size={24} />
                        </div>
                        <div>
                            <div className="flex items-center gap-2">
                                <h2 className="text-2xl font-bold text-slate-900 dark:text-white">
                                    {runData.name || `Run ${runData.run_id?.slice(0, 8)}`}
                                </h2>
                                <StatusBadge status={runData.status} />
                            </div>
                            <div className="flex items-center gap-2 mt-1 text-sm text-slate-500">
                                <span className="font-mono text-xs bg-slate-100 dark:bg-slate-800 px-1.5 py-0.5 rounded">
                                    {runData.run_id}
                                </span>
                                <span>•</span>
                                <ProjectSelector
                                    currentProject={currentProject}
                                    onUpdate={handleProjectUpdate}
                                />
                                {runData.pipeline_name && (
                                    <>
                                        <span>•</span>
                                        <span className="flex items-center gap-1">
                                            <Layers size={12} />
                                            {runData.pipeline_name}
                                        </span>
                                    </>
                                )}
                            </div>
                        </div>
                    </div>
                    <div className="flex items-center gap-2">
                        <Link to={runPath(runData.run_id, run.project)}>
                            <Button variant="outline" size="sm">
                                Full View <ArrowRight size={16} className="ml-1" />
                            </Button>
                        </Link>
                        <Button variant="ghost" size="sm" onClick={onClose}>
                            <X size={20} className="text-slate-400" />
                        </Button>
                    </div>
                </div>

                {/* Stats Grid */}
                <div className="grid grid-cols-3 gap-4">
                    <StatCard
                        label="Duration"
                        value={typeof runData.duration === 'number' ? `${runData.duration.toFixed(2)}s` : '-'}
                        icon={Clock}
                        color="blue"
                    />
                    <StatCard
                        label="Started"
                        value={formatDate(runData.start_time, 'MMM d, HH:mm')}
                        icon={Calendar}
                        color="purple"
                    />
                    <StatCard
                        label="Steps"
                        value={runData.steps ? Object.keys(runData.steps).length : 0}
                        icon={Activity}
                        color="emerald"
                    />
                </div>
            </div>

            {/* Content */}
            <div className="flex-1 overflow-hidden flex flex-col">
                {/* Tabs */}
                <div className="flex items-center gap-1 p-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900">
                    <TabButton
                        active={activeTab === 'overview'}
                        onClick={() => setActiveTab('overview')}
                        icon={Activity}
                        label="Overview"
                    />
                    <TabButton
                        active={activeTab === 'steps'}
                        onClick={() => setActiveTab('steps')}
                        icon={Layers}
                        label="Steps"
                    />
                    <TabButton
                        active={activeTab === 'logs'}
                        onClick={() => setActiveTab('logs')}
                        icon={Terminal}
                        label="Logs"
                    />
                    <TabButton
                        active={activeTab === 'artifacts'}
                        onClick={() => setActiveTab('artifacts')}
                        icon={Box}
                        label="Artifacts"
                    />
                </div>

                <div className="flex-1 overflow-y-auto bg-slate-50 dark:bg-slate-900/50 p-4">
                    {error && <p role="status" className="mb-3 text-sm text-amber-700 dark:text-amber-400">{error}</p>}
                    {activeTab === 'logs' && (
                        <div className="space-y-3">
                            {(hasJobLog || steps.length > 0) ? (
                                <>
                                    <select aria-label="Log source" value={selectedLog}
                                        onChange={event => setLogSelection(event.target.value)}
                                        className="max-w-full rounded-lg border border-slate-200 bg-white p-2 text-sm dark:border-slate-700 dark:bg-slate-800">
                                        {hasJobLog && <option value="">Job log</option>}
                                        {steps.map(name => <option key={name} value={name}>{name}</option>)}
                                    </select>
                                    <RunLogs key={selectedLog} runId={run.run_id} project={run.project} stepName={selectedLog || undefined}
                                        isRunning={needsRunRefresh(run)} />
                                </>
                            ) : <p className="text-sm text-slate-500">Waiting for the first step.</p>}
                        </div>
                    )}
                            {activeTab === 'overview' && (
                                <div className="space-y-4">
                                    {/* DAG Visualization Preview */}
                                    <div className="rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden h-[400px] flex flex-col bg-white dark:bg-slate-800">
                                        <div className="p-3 border-b border-slate-100 dark:border-slate-700 bg-slate-50/50 dark:bg-slate-800/50 flex justify-between items-center shrink-0">
                                            <h3 className="text-sm font-semibold text-slate-700 dark:text-slate-300">Pipeline Graph</h3>
                                        </div>
                                        <div className="flex-1 min-h-0 bg-slate-50/50 dark:bg-slate-900/50">
                                            {runData.dag ? (
                                                <PipelineGraph
                                                    dag={runData.dag}
                                                    steps={runData.steps}
                                                />
                                            ) : (
                                                <div className="h-full flex items-center justify-center text-slate-400 text-sm">
                                                    No graph data available
                                                </div>
                                            )}
                                        </div>
                                    </div>

                                    {/* Error Display if Failed */}
                                    {runData.status === 'failed' && runData.error && (
                                        <div className="bg-rose-50 dark:bg-rose-900/20 border border-rose-200 dark:border-rose-800 rounded-xl p-4">
                                            <h3 className="text-rose-700 dark:text-rose-400 font-semibold flex items-center gap-2 mb-2">
                                                <XCircle size={18} />
                                                Execution Failed
                                            </h3>
                                            <pre className="text-xs font-mono text-rose-600 dark:text-rose-300 whitespace-pre-wrap overflow-x-auto">
                                                {runData.error}
                                            </pre>
                                        </div>
                                    )}
                                </div>
                            )}

                            {activeTab === 'steps' && (
                                <div className="space-y-3">
                                    {runData.steps && Object.entries(runData.steps).map(([stepId, step]) => (
                                        <div key={stepId} className="bg-white dark:bg-slate-800 p-3 rounded-xl border border-slate-200 dark:border-slate-700">
                                            <div className="flex items-center justify-between mb-2">
                                                <div className="flex items-center gap-2">
                                                    <StatusBadge status={stepStatus(step)} />
                                                    {step.status_scope === 'job' && <span className="text-xs text-slate-500">Job status</span>}
                                                    <span className="font-medium text-slate-900 dark:text-white">{stepId}</span>
                                                </div>
                                                <span className="text-xs text-slate-500 font-mono">
                                                    {typeof step.duration === 'number' ? `${step.duration.toFixed(2)}s` : '-'}
                                                </span>
                                            </div>
                                            {
                                                step.source_file && (
                                                    <div className="flex justify-end mb-2">
                                                        <a
                                                            href={`vscode://file/${step.source_file}:${step.source_line || 1}`}
                                                            className="text-xs flex items-center gap-1 text-slate-500 hover:text-blue-600 transition-colors"
                                                            title="Open in VS Code"
                                                        >
                                                            <Terminal size={12} />
                                                            <span className="font-mono">{step.source_file.split('/').pop()}:{step.source_line}</span>
                                                        </a>
                                                    </div>
                                                )
                                            }
                                            {
                                                step.metrics && (
                                                    <div className="flex gap-4 mb-2 justify-end text-xs text-slate-500 font-mono">
                                                        <div className="flex items-center gap-1.5" title="CPU Usage">
                                                            <Cpu size={12} className="text-slate-400" />
                                                            <span>{step.metrics.cpu_percent?.toFixed(1) || 0}%</span>
                                                        </div>
                                                        <div className="flex items-center gap-1.5" title="Memory Usage">
                                                            <Activity size={12} className="text-slate-400" />
                                                            <span>{step.metrics.memory_mb?.toFixed(0) || 0} MB</span>
                                                        </div>
                                                    </div>
                                                )
                                            }
                                            {
                                                step.error && (
                                                    <div className="text-xs text-rose-600 bg-rose-50 dark:bg-rose-900/20 p-2 rounded mt-2 font-mono">
                                                        {step.error}
                                                    </div>
                                                )
                                            }
                                        </div>
                                    ))}
                                    {(!runData.steps || Object.keys(runData.steps).length === 0) && (
                                        <div className="text-center py-8 text-slate-500">No steps recorded</div>
                                    )}
                                </div>
                            )}

                            {activeTab === 'artifacts' && (
                                <div className="space-y-3">
                                    {artifacts === null ? (
                                        <p role="status" className="text-sm text-slate-500">{error ? '' : 'Loading artifacts…'}</p>
                                    ) : artifacts.length > 0 ? (
                                        artifacts.map(art => (
                                            <div
                                                key={art.artifact_id}
                                                className="flex items-center gap-3 p-3 bg-white dark:bg-slate-800 rounded-lg border border-slate-200 dark:border-slate-700 hover:border-primary-300 dark:hover:border-primary-700 transition-colors"
                                            >
                                                <div className="p-2 bg-slate-50 dark:bg-slate-700 rounded-md text-slate-500 dark:text-slate-400">
                                                    <FileText size={18} />
                                                </div>
                                                <div className="min-w-0 flex-1">
                                                    <p className="text-sm font-semibold text-slate-900 dark:text-white truncate">
                                                        {art.name}
                                                    </p>
                                                    <p className="text-xs text-slate-500 truncate">{art.type}</p>
                                                </div>
                                                <Link to={runPath(run.run_id, run.project)}>
                                                    <Button variant="ghost" size="sm">
                                                        <ArrowRight size={14} />
                                                    </Button>
                                                </Link>
                                            </div>
                                        ))
                                    ) : (
                                        <div className="text-center py-8 text-slate-500">
                                            No artifacts found for this run.
                                        </div>
                                    )}
                                </div>
                            )}
                </div>
            </div>
        </div >
    );
}

function StatCard({ label, value, icon: Icon, color }) {
    const colorClasses = {
        blue: 'text-blue-600 bg-blue-50 dark:bg-blue-900/20',
        emerald: 'text-emerald-600 bg-emerald-50 dark:bg-emerald-900/20',
        purple: 'text-purple-600 bg-purple-50 dark:bg-purple-900/20',
        rose: 'text-rose-600 bg-rose-50 dark:bg-rose-900/20',
    };

    return (
        <div className="bg-white dark:bg-slate-800 p-3 rounded-xl border border-slate-200 dark:border-slate-700">
            <div className="flex items-center gap-2 mb-1">
                <div className={`p-1 rounded-lg ${colorClasses[color]}`}>
                    <Icon size={14} />
                </div>
                <span className="text-xs text-slate-500 font-medium">{label}</span>
            </div>
            <div className="text-sm font-bold text-slate-900 dark:text-white pl-1 truncate" title={value}>
                {value}
            </div>
        </div>
    );
}

function TabButton({ active, onClick, icon: Icon, label }) {
    return (
        <button
            onClick={onClick}
            className={`
                flex items-center gap-2 px-3 py-2 rounded-lg text-sm font-medium transition-all
                ${active
                    ? 'bg-slate-100 dark:bg-slate-800 text-slate-900 dark:text-white'
                    : 'text-slate-500 hover:bg-slate-50 dark:hover:bg-slate-800/50 hover:text-slate-700 dark:hover:text-slate-300'
                }
            `}
        >
            <Icon size={16} />
            {label}
        </button>
    );
}
