import React, { useEffect, useState } from 'react';
import { useSearchParams, Link } from 'react-router-dom';
import { fetchProjectData, scopedPath } from '../../../utils/projectData';
import { ArrowLeft, FlaskConical, Calendar, CheckCircle, XCircle, AlertTriangle, Activity, Clock, Layout } from 'lucide-react';
import { Card } from '../../../components/ui/Card';
import { Badge } from '../../../components/ui/Badge';
import { Button } from '../../../components/ui/Button';
import { formatDate } from '../../../utils/date';

export function ExperimentComparisonPage() {
    const [searchParams] = useSearchParams();
    const [experiments, setExperiments] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);

    const query = searchParams.toString();
    useEffect(() => {
        const params = new URLSearchParams(query);
        const ids = params.has('id') ? params.getAll('id') : (params.get('ids') || '').split(',').filter(Boolean);
        if (ids.length < 2) {
            setError('Please select at least two experiments to compare.');
            setLoading(false);
            return;
        }
        const controller = new AbortController();
        setError(null);
        setLoading(true);
        Promise.all(ids.map(async id => {
            const url = scopedPath(`/api/experiments/${encodeURIComponent(id)}`, params.get('project'));
            const experiment = await fetchProjectData(url, controller.signal);
            const runs = experiment.runs || [];
            const success = runs.filter(r => r.status === 'completed').length;
            const durations = runs.map(r => r.duration).filter(Number.isFinite);
            return {
                ...experiment,
                stats: {
                    total: runs.length, success, failed: runs.filter(r => r.status === 'failed').length,
                    avgDuration: durations.length ? durations.reduce((sum, d) => sum + d, 0) / durations.length : 0,
                    successRate: runs.length ? success * 100 / runs.length : 0
                }
            };
        })).then(data => { if (!controller.signal.aborted) setExperiments(data); })
            .catch(err => { if (!controller.signal.aborted) setError(err.message); })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [query]);

    if (loading) {
        return (
            <div className="flex flex-col items-center justify-center h-screen bg-slate-50 dark:bg-slate-900">
                <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary-600 mb-4"></div>
                <p className="text-slate-500">Loading experiments...</p>
            </div>
        );
    }

    if (error) {
        return (
            <div className="flex flex-col items-center justify-center h-screen bg-slate-50 dark:bg-slate-900">
                <div className="bg-red-50 p-6 rounded-xl border border-red-100 max-w-md text-center">
                    <AlertTriangle className="mx-auto text-red-500 mb-2" size={32} />
                    <h2 className="text-xl font-bold text-slate-800 mb-2">Error</h2>
                    <p className="text-slate-600 mb-4">{error}</p>
                    <Link to="/experiments">
                        <Button>Back to Experiments</Button>
                    </Link>
                </div>
            </div>
        );
    }

    const highestSuccessRate = Math.max(...experiments.map(e => e.stats.successRate));
    const lowestAvgDuration = Math.min(...experiments.map(e => e.stats.avgDuration).filter(d => d > 0));

    return (
        <div className="min-h-screen bg-slate-50 dark:bg-slate-900 overflow-y-auto">
            {/* Header */}
            <div className="bg-white dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 sticky top-0 z-10 w-full overflow-x-auto">
                <div className="w-full min-w-max px-6 py-4">
                    <div className="flex items-center gap-4 mb-4">
                        <Link to="/experiments" className="p-2 hover:bg-slate-100 dark:hover:bg-slate-700 rounded-full transition-colors">
                            <ArrowLeft size={20} className="text-slate-500" />
                        </Link>
                        <h1 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
                            Experiment Comparison
                            <Badge variant="secondary" className="ml-2">({experiments.length} selected)</Badge>
                        </h1>
                    </div>

                    <div className="grid gap-4" style={{ gridTemplateColumns: `repeat(${experiments.length}, minmax(300px, 1fr))` }}>
                        {experiments.map(exp => (
                            <div key={exp.experiment_id} className="flex items-center gap-3 p-3 rounded-lg bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-700">
                                <div className="p-2 bg-purple-100 dark:bg-purple-900/30 rounded-lg text-purple-600">
                                    <FlaskConical size={20} />
                                </div>
                                <div className="min-w-0">
                                    <h3 className="font-bold text-slate-900 dark:text-white truncate" title={exp.name}>{exp.name}</h3>
                                    <p className="text-xs text-slate-500">{formatDate(exp.created_at || Date.now(), 'MMM d, yyyy')}</p>
                                </div>
                            </div>
                        ))}
                    </div>
                </div>
            </div>

            <div className="w-full overflow-x-auto">
                <div className="min-w-max px-6 py-8 space-y-8">
                    {/* Overview Comparison */}
                    <section>
                        <h2 className="text-lg font-bold text-slate-900 dark:text-white mb-4 flex items-center gap-2">
                            <Layout size={18} /> Overview
                        </h2>
                        <Card className="overflow-hidden">
                            <table className="w-full text-sm text-left">
                                <thead className="bg-slate-50 dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 text-xs uppercase text-slate-500 font-medium">
                                    <tr>
                                        <th className="px-6 py-3 w-48 sticky left-0 bg-slate-50 dark:bg-slate-800 z-10 border-r border-slate-200 dark:border-slate-700">Attribute</th>
                                        {experiments.map((exp, i) => (
                                            <th key={exp.experiment_id} className={`px-6 py-3 min-w-[300px] ${i < experiments.length - 1 ? 'border-r border-slate-200 dark:border-slate-700' : ''}`}>
                                                {exp.name}
                                            </th>
                                        ))}
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-slate-100 dark:divide-slate-700">
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Description</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 text-slate-600 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''}`}>
                                                {exp.description || '-'}
                                            </td>
                                        ))}
                                    </tr>
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Project</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 text-slate-600 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''}`}>
                                                {exp.project || '-'}
                                            </td>
                                        ))}
                                    </tr>
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Pipeline Base</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 text-slate-600 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''}`}>
                                                {exp.pipeline_name || '-'}
                                                {exp.pipeline_version && <Badge variant="outline" className="ml-2">v{exp.pipeline_version}</Badge>}
                                            </td>
                                        ))}
                                    </tr>
                                </tbody>
                            </table>
                        </Card>
                    </section>

                    {/* Stats Comparison */}
                    <section>
                        <h2 className="text-lg font-bold text-slate-900 dark:text-white mb-4 flex items-center gap-2">
                            <Activity size={18} /> Performance Stats
                        </h2>
                        <Card className="overflow-hidden">
                            <table className="w-full text-sm text-left">
                                <thead className="bg-slate-50 dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 text-xs uppercase text-slate-500 font-medium">
                                    <tr>
                                        <th className="px-6 py-3 w-48 sticky left-0 bg-slate-50 dark:bg-slate-800 z-10 border-r border-slate-200 dark:border-slate-700">Metric</th>
                                        {experiments.map((exp, i) => (
                                            <th key={exp.experiment_id} className={`px-6 py-3 min-w-[300px] ${i < experiments.length - 1 ? 'border-r border-slate-200 dark:border-slate-700' : ''}`}>
                                                {exp.name}
                                            </th>
                                        ))}
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-slate-100 dark:divide-slate-700">
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Success Rate</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''} ${exp.stats.successRate === highestSuccessRate && exp.stats.successRate > 0 ? 'text-emerald-600 font-bold' : 'text-slate-600'}`}>
                                                {exp.stats.successRate.toFixed(1)}%
                                                {exp.stats.successRate === highestSuccessRate && exp.stats.successRate > 0 && experiments.length > 1 &&
                                                    <span className="ml-2 text-xs bg-emerald-100 dark:bg-emerald-900/30 text-emerald-600 px-1.5 py-0.5 rounded-full">Best</span>
                                                }
                                            </td>
                                        ))}
                                    </tr>
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Avg Duration</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''} ${exp.stats.avgDuration === lowestAvgDuration && exp.stats.avgDuration > 0 ? 'text-emerald-600 font-bold' : 'text-slate-600'}`}>
                                                {exp.stats.avgDuration.toFixed(1)}s
                                                {exp.stats.avgDuration === lowestAvgDuration && exp.stats.avgDuration > 0 && experiments.length > 1 &&
                                                    <span className="ml-2 text-xs bg-emerald-100 dark:bg-emerald-900/30 text-emerald-600 px-1.5 py-0.5 rounded-full">Fastest</span>
                                                }
                                            </td>
                                        ))}
                                    </tr>
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Total Runs</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 text-slate-600 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''}`}>
                                                {exp.stats.total}
                                            </td>
                                        ))}
                                    </tr>
                                    <tr className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                                        <td className="px-6 py-3 font-medium text-slate-700 dark:text-slate-300 sticky left-0 bg-white dark:bg-slate-900 border-r border-slate-100 dark:border-slate-700">Failures</td>
                                        {experiments.map((exp, i) => (
                                            <td key={exp.experiment_id} className={`px-6 py-3 ${i < experiments.length - 1 ? 'border-r border-slate-100 dark:border-slate-700' : ''} ${exp.stats.failed > 0 ? 'text-rose-600' : 'text-emerald-600'}`}>
                                                {exp.stats.failed}
                                            </td>
                                        ))}
                                    </tr>
                                </tbody>
                            </table>
                        </Card>
                    </section>
                </div>
            </div>
        </div>
    );
}
