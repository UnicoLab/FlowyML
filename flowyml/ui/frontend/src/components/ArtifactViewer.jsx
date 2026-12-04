import React, { useState, useEffect } from 'react';
import { fetchApi } from '../utils/api';
import { assetApiPath } from '../utils/runPath';
import { Light as SyntaxHighlighter } from 'react-syntax-highlighter';
import json from 'react-syntax-highlighter/dist/esm/languages/hljs/json';
import python from 'react-syntax-highlighter/dist/esm/languages/hljs/python';
import { docco } from 'react-syntax-highlighter/dist/esm/styles/hljs';
import {
    Image,
    FileText,
    Code,
    Table as TableIcon,
    AlertCircle,
    Download,
    TrendingUp,
    Database,
} from 'lucide-react';
import { Button } from './ui/Button';
import { TrainingHistoryChart } from './TrainingHistoryChart';
import { DatasetViewer } from './DatasetViewer';

SyntaxHighlighter.registerLanguage('json', json);
SyntaxHighlighter.registerLanguage('python', python);

export function ArtifactViewer({ artifact }) {
    if (!artifact) return null;
    if ([artifact?.type, artifact?.asset_type].some(type => type?.toLowerCase() === 'dataset')) {
        return <DatasetViewer artifact={artifact} />;
    }
    const url = artifact?.artifact_id && assetApiPath(artifact.artifact_id, artifact.project, '/content');
    return <ArtifactContent key={url} artifact={artifact} url={url} />;
}

function ArtifactContent({ artifact, url }) {
    const [content, setContent] = useState(null);
    const [contentType, setContentType] = useState(null);
    const [loading, setLoading] = useState(Boolean(url));
    const [error, setError] = useState(null);

    useEffect(() => {
        if (!url) return;
        const controller = new AbortController();
        let imageUrl;
        async function load() {
            setLoading(true);
            setError(null);
            try {
                let text = artifact.value;
                let mime = '';
                const ext = artifact.path?.split('.').pop().toLowerCase();
                if (artifact.path || text == null) {
                    const response = await fetchApi(url, { signal: controller.signal });
                    if (response.ok) {
                        const blob = await response.blob();
                        if (controller.signal.aborted) return;
                        mime = blob.type;
                        if (mime.startsWith('image/') || ['png', 'jpg', 'jpeg', 'svg', 'gif'].includes(ext)) {
                            imageUrl = URL.createObjectURL(blob);
                            setContent(imageUrl);
                            setContentType('image');
                            return;
                        }
                        text = await blob.text();
                    } else if (text == null) {
                        throw new Error('Artifact content is unavailable.');
                    }
                }
                if (controller.signal.aborted) return;
                if (!artifact.path || mime.includes('json') || ext === 'json') {
                    try {
                        setContent(JSON.parse(text));
                        setContentType('json');
                        return;
                    } catch { /* Show non-JSON values as text. */ }
                }
                setContent(text);
                setContentType('text');
            } catch {
                if (!controller.signal.aborted) setError('Could not load full content. Showing metadata only.');
            } finally {
                if (!controller.signal.aborted) setLoading(false);
            }
        }
        load();
        return () => {
            controller.abort();
            if (imageUrl) URL.revokeObjectURL(imageUrl);
        };
    }, [url, artifact.path, artifact.value]);

    if (loading) {
        return (
            <div className="flex flex-col items-center justify-center p-12 text-slate-400">
                <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-primary-500 mb-2"></div>
                <p className="text-sm">Loading content...</p>
            </div>
        );
    }

    if (error) {
        return (
            <div className="flex flex-col items-center justify-center p-8 text-rose-500 bg-rose-50 rounded-lg border border-rose-100">
                <AlertCircle size={24} className="mb-2" />
                <p className="text-sm font-medium">{error}</p>
            </div>
        );
    }

    // Check if artifact has training history (from Keras callback)
    const hasTrainingHistory = artifact?.training_history &&
        artifact.training_history.epochs &&
        artifact.training_history.epochs.length > 0;

    // Render training history chart for model artifacts with training data
    if (hasTrainingHistory) {
        return (
            <div className="space-y-6">
                {/* Training History Visualization */}
                <div>
                    <div className="flex items-center gap-2 mb-4 pb-3 border-b border-slate-200 dark:border-slate-700">
                        <TrendingUp className="text-primary-500" size={20} />
                        <h4 className="text-lg font-bold text-slate-900 dark:text-white">Training History</h4>
                        <span className="text-xs text-slate-500 bg-slate-100 dark:bg-slate-800 px-2 py-1 rounded-full">
                            {artifact.training_history.epochs.length} epochs
                        </span>
                    </div>
                    <TrainingHistoryChart trainingHistory={artifact.training_history} compact={false} />
                </div>

                {/* Also show JSON content if available */}
                {content && contentType === 'json' && (
                    <div className="mt-6 pt-6 border-t border-slate-200 dark:border-slate-700">
                        <h5 className="text-sm font-semibold text-slate-600 dark:text-slate-400 mb-3 flex items-center gap-2">
                            <Code size={14} />
                            Raw Metadata
                        </h5>
                        <div className="rounded-lg overflow-hidden border border-slate-200 dark:border-slate-700 shadow-sm">
                            <div className="max-h-[30vh] overflow-y-auto bg-white dark:bg-slate-900">
                                <SyntaxHighlighter
                                    language="json"
                                    style={docco}
                                    customStyle={{ margin: 0, padding: '1rem', fontSize: '0.75rem' }}
                                >
                                    {JSON.stringify(content, null, 2)}
                                </SyntaxHighlighter>
                            </div>
                        </div>
                    </div>
                )}
            </div>
        );
    }

    if (contentType === 'image') {
        return (
            <div className="flex flex-col items-center bg-slate-50 dark:bg-slate-900 p-4 rounded-lg border border-slate-200 dark:border-slate-700">
                <div className="relative rounded-lg overflow-hidden shadow-sm bg-white dark:bg-black">
                    <img src={content} alt={artifact.name} className="max-w-full max-h-[60vh] object-contain" />
                </div>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-2 flex items-center gap-1">
                    <Image size={12} />
                    Image Preview
                </p>
            </div>
        );
    }

    if (contentType === 'json') {
        return (
            <div className="rounded-lg overflow-hidden border border-slate-200 dark:border-slate-700 shadow-sm">
                <div className="bg-slate-50 dark:bg-slate-800 px-3 py-2 border-b border-slate-200 dark:border-slate-700 flex items-center gap-2">
                    <Code size={14} className="text-slate-500 dark:text-slate-400" />
                    <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">JSON Viewer</span>
                </div>
                <div className="max-h-[50vh] overflow-y-auto bg-white">
                    <SyntaxHighlighter
                        language="json"
                        style={docco}
                        customStyle={{ margin: 0, padding: '1rem', fontSize: '0.85rem' }}
                    >
                        {JSON.stringify(content, null, 2)}
                    </SyntaxHighlighter>
                </div>
            </div>
        );
    }

    // Default Text Viewer
    return (
        <div className="rounded-lg overflow-hidden border border-slate-200 dark:border-slate-700 shadow-sm">
            <div className="bg-slate-50 dark:bg-slate-800 px-3 py-2 border-b border-slate-200 dark:border-slate-700 flex items-center gap-2">
                <FileText size={14} className="text-slate-500 dark:text-slate-400" />
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Text Content</span>
            </div>
            <pre className="p-4 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 text-xs font-mono overflow-x-auto whitespace-pre-wrap max-h-[50vh] overflow-y-auto">
                {typeof content === 'string' ? content : JSON.stringify(content, null, 2)}
            </pre>
        </div>
    );
}
