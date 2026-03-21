import { useEffect, useState } from 'react';
import { useAuth } from '../context/useAuth';
import { useLanguage } from '../context/useLanguage';
import { UploadCloud, CheckCircle, AlertTriangle } from 'lucide-react';
import AbbreviationLegend from '../components/AbbreviationLegend';

export default function Upload() {
    const [file, setFile] = useState(null);
    const [uploading, setUploading] = useState(false);
    const [status, setStatus] = useState(null);
    const [stravaPotential, setStravaPotential] = useState(null);
    const [stravaPotentialLoading, setStravaPotentialLoading] = useState(false);
    const [stravaPotentialError, setStravaPotentialError] = useState('');
    const [manualDate, setManualDate] = useState(new Date().toISOString().split('T')[0]);
    const [realizedTss, setRealizedTss] = useState('');
    const [plannedTss, setPlannedTss] = useState('');
    const [manualSubmitting, setManualSubmitting] = useState(false);
    const { user } = useAuth();
    const { t } = useLanguage();

    const parseResponseBody = async (res) => {
        const contentType = res.headers.get('content-type') || '';
        if (contentType.includes('application/json')) {
            return res.json();
        }
        const text = await res.text();
        return { detail: text || 'Request failed' };
    };

    const extractErrorMessage = (body, fallbackMessage) => {
        const detail = body?.detail;
        if (typeof detail === 'string' && detail.trim()) {
            return detail;
        }
        if (detail && typeof detail === 'object') {
            const message = typeof detail.message === 'string' ? detail.message : fallbackMessage;
            const requestId = detail.request_id ? ` (request_id: ${detail.request_id})` : '';
            const firstSample = Array.isArray(detail.error_samples) && detail.error_samples.length > 0
                ? detail.error_samples[0]
                : null;
            const sampleText = firstSample?.detail ? ` First error: ${firstSample.detail}.` : '';
            return `${message}${requestId}.${sampleText}`;
        }
        return fallbackMessage;
    };

    const handleFileChange = (e) => {
        if (e.target.files) {
            setFile(e.target.files[0]);
            setStatus(null);
        }
    };

    const handleUpload = () => {
        if (!file || !user?.id) return;
        
        setUploading(true);
        const formData = new FormData();
        formData.append('file', file);
        const isZip = file.name.toLowerCase().endsWith('.zip');
        const endpoint = isZip
            ? `/activities/upload-zip?user_id=${user.id}`
            : `/activities/upload?user_id=${user.id}`;
        
        fetch(endpoint, {
            method: 'POST',
            body: formData
        })
        .then(async (res) => {
            const body = await parseResponseBody(res).catch(() => ({}));
            if (!res.ok) throw new Error(extractErrorMessage(body, "Upload failed"));
            return body;
        })
        .then((body) => {
            setStatus({ type: 'success', msg: body?.message || 'File uploaded successfully! Processing in background.' });
            setFile(null);
        })
        .catch(() => {
            setStatus({ type: 'error', msg: 'Upload failed. Please try again.' });
        })
        .finally(() => setUploading(false));
    };

    const handleManualValidation = () => {
        if (!user?.id || realizedTss === '') return;
        setManualSubmitting(true);
        setStatus(null);

        fetch('/activities/validate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                user_id: user.id,
                activity_date: manualDate,
                realized_session_tss: Number(realizedTss),
                planned_session_tss: plannedTss === '' ? 0 : Number(plannedTss)
            })
        })
            .then(async (res) => {
                const body = await parseResponseBody(res).catch(() => ({}));
                if (!res.ok) throw new Error(extractErrorMessage(body, 'Manual validation failed'));
                return body;
            })
            .then((body) => {
                setStatus({
                    type: 'success',
                    msg: body.replanned
                        ? `Manual activity validated. Replan triggered (${body.trigger_winner}).`
                        : 'Manual activity validated. No replan required.'
                });
            })
            .catch((err) => {
                setStatus({ type: 'error', msg: err.message || 'Manual validation failed.' });
            })
            .finally(() => setManualSubmitting(false));
    };

    const loadStravaPotential = () => {
        if (!user?.id) {
            return;
        }

        setStravaPotentialLoading(true);
        setStravaPotentialError('');

        fetch('/activities/strava/potential-fit-count', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                user_id: user.id,
                access_token: user.strava_access_token || undefined,
                days: 14,
            })
        })
            .then(async (res) => {
                const body = await parseResponseBody(res).catch(() => ({}));
                if (!res.ok) throw new Error(extractErrorMessage(body, 'Failed to estimate Strava import potential'));
                return body;
            })
            .then((body) => {
                setStravaPotential(body);
            })
            .catch((err) => {
                setStravaPotentialError(err.message || t('upload.stravaPotentialError', 'Failed to estimate Strava FIT availability.'));
            })
            .finally(() => setStravaPotentialLoading(false));
    };

    useEffect(() => {
        loadStravaPotential();
    }, [user?.id]);

    return (
        <div>
            <header className="page-header">
                <h1 className="text-gradient">{t('upload.title', 'Activity Lab')}</h1>
                <p className="page-subtitle">{t('upload.subtitle', 'Upload your training files to update your stats.')}</p>
            </header>
            
             <div className="card upload-shell">
                <div className="upload-dropzone">
                    <UploadCloud size={48} color="var(--text-secondary)" style={{marginBottom: '1rem'}} />
                    <p style={{marginBottom: '1rem'}}>Select a <strong>.fit</strong> or <strong>.zip</strong> file to upload</p>
                    
                    <input 
                        type="file" 
                        accept=".fit,.zip" 
                        onChange={handleFileChange} 
                        style={{display: 'none'}} 
                        id="file-input"
                    />
                    <label htmlFor="file-input" className="btn btn-primary">
                        {t('upload.browse', 'Browse Files')}
                    </label>
                    
                    {file && <div style={{marginTop: '1rem', color: 'var(--text-primary)'}}>Selected: {file.name}</div>}
                </div>
                
                {file && (
                    <button className="btn btn-primary" onClick={handleUpload} disabled={uploading} style={{width: '100%'}}>
                        {uploading ? t('upload.uploading', 'Uploading...') : t('upload.confirm', 'Confirm Upload')}
                    </button>
                )}

                <div style={{ marginTop: '0.9rem', border: '1px solid var(--border)', borderRadius: '10px', padding: '0.9rem' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
                        <strong>{t('upload.stravaPotentialTitle', 'Strava FIT availability (last 14 days)')}</strong>
                        <button className="btn btn-secondary" type="button" onClick={loadStravaPotential} disabled={stravaPotentialLoading}>
                            {stravaPotentialLoading ? t('upload.loading', 'Loading...') : t('upload.refreshEstimate', 'Refresh estimate')}
                        </button>
                    </div>
                    {stravaPotential && (
                        <p className="page-subtitle" style={{ marginTop: '0.5rem' }}>
                            {t('upload.stravaPotentialSummary', 'Could import FIT')}: {stravaPotential.could_import_fit ?? 0} / {stravaPotential.scanned ?? 0}.
                        </p>
                    )}
                    {stravaPotentialError && (
                        <p style={{ marginTop: '0.5rem', color: 'var(--danger)' }}>{stravaPotentialError}</p>
                    )}
                    <button className="btn btn-primary" disabled style={{ width: '100%', marginTop: '0.8rem', opacity: 0.65 }}>
                        {t('upload.stravaSyncDisabled', 'Auto Strava FIT sync temporarily disabled')}
                    </button>
                </div>

                <div style={{ marginTop: '1.5rem', borderTop: '1px solid var(--border)', paddingTop: '1.5rem' }}>
                    <h3 style={{ marginBottom: '0.5rem' }}>{t('upload.manualTitle', 'Manual Activity Validation')}</h3>
                    <p className="page-subtitle" style={{ marginBottom: '1rem' }}>
                        {t('upload.manualSubtitle', 'Use this when you cannot upload a FIT file. The same post-activity replan flow will run.')}
                    </p>

                    <div style={{ display: 'grid', gap: '0.75rem', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))' }}>
                        <input className="plan-input" type="date" value={manualDate} onChange={(e) => setManualDate(e.target.value)} />
                        <input className="plan-input" type="number" placeholder={t('upload.realized', 'Realized TSS')} value={realizedTss} onChange={(e) => setRealizedTss(e.target.value)} />
                        <input className="plan-input" type="number" placeholder={t('upload.planned', 'Planned TSS (optional)')} value={plannedTss} onChange={(e) => setPlannedTss(e.target.value)} />
                    </div>

                    <button
                        className="btn btn-primary"
                        style={{ width: '100%', marginTop: '0.9rem' }}
                        disabled={manualSubmitting || realizedTss === ''}
                        onClick={handleManualValidation}
                    >
                        {manualSubmitting ? t('upload.validating', 'Validating...') : t('upload.validate', 'Validate Activity')}
                    </button>
                </div>
                
                {status && (
                    <div style={{ marginTop: '1rem', padding: '1rem', borderRadius: '10px', border: '1px solid var(--border)', background: status.type === 'success' ? 'rgba(16, 124, 88, 0.12)' : 'rgba(181, 55, 70, 0.12)', color: status.type === 'success' ? 'var(--success)' : 'var(--danger)' }}>
                        <div style={{display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px'}}>
                            {status.type === 'success' ? <CheckCircle size={18}/> : <AlertTriangle size={18}/>} 
                            {status.msg}
                        </div>
                    </div>
                )}

                <AbbreviationLegend compact />
            </div>
        </div>
    )
}
