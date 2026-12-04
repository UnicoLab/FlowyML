import { useEffect, useState } from 'react';
import { useAIAssistant } from '../../contexts/AIAssistantContext';

export function DeferredAssistantPanel() {
    const { isOpen, setIsOpen } = useAIAssistant();
    const [Panel, setPanel] = useState(null);
    const [failed, setFailed] = useState(false);

    useEffect(() => {
        if (!isOpen || Panel) return;
        let current = true;
        setFailed(false);
        import('./AIAssistantPanel').then(
            module => { if (current) setPanel(() => module.AIAssistantPanel); },
            () => { if (current) setFailed(true); },
        );
        return () => { current = false; };
    }, [isOpen, Panel]);

    // Keep the panel mounted after first use to retain its draft and close animation.
    if (Panel) return <Panel />;
    if (!isOpen) return null;
    return (
        <div className="fixed bottom-6 right-6 z-40 rounded-lg bg-slate-900 px-4 py-3 text-sm text-white shadow-xl">
            <span role="status">{failed ? 'Unable to load the assistant.' : 'Loading assistant…'}</span>
            <button type="button" className="ml-3 underline" onClick={() => setIsOpen(false)}>Close</button>
        </div>
    );
}
