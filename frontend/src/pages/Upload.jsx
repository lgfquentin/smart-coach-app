import { useState } from 'react';
import { useAuth } from '../context/useAuth';
import { useLanguage } from '../context/useLanguage';
import { UploadCloud, CheckCircle, AlertTriangle } from 'lucide-react';
import AbbreviationLegend from '../components/AbbreviationLegend';

export default function Upload() {
    const [file, setFile] = useState(null);
    const [uploading, setUploading] = useState(false);
    const [status, setStatus] = useState(null);
    const [manualDate, setManualDate] = useState(new Date().toISOString().split('T')[0]);
    const [realizedTss, setRealizedTss] = useState('');
    const [plannedTss, setPlannedTss] = useState('');
    const [manualSubmitting, setManualSubmitting] = useState(false);
    const { user } = useAuth();
    const { t } = useLanguage();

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
        
        fetch(`/activities/upload?user_id=${user.id}`, {
            method: 'POST',
            body: formData
        })
        .then(res => {
            if (!res.ok) throw new Error("Upload failed");
            return res.json();
        })
        .then(() => {
            setStatus({ type: 'success', msg: 'File uploaded successfully! Processing in background.' });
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
                const body = await res.json();
                if (!res.ok) throw new Error(body?.detail || 'Manual validation failed');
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

    return (
        <div>
            <header style={{ marginBottom: '2rem' }}>
                <h1 className="text-gradient">{t('upload.title', 'Activity Lab')}</h1>
                <p style={{ color: 'var(--text-secondary)' }}>{t('upload.subtitle', 'Upload your training files to update your stats.')}</p>
            </header>
            
             <div className="card" style={{ maxWidth: '780px', margin: '0 auto', padding: '2rem' }}>
                <div style={{ 
                    border: '2px dashed var(--border)', 
                    borderRadius: '12px', 
                    padding: '2rem',
                    marginBottom: '2rem',
                    background: 'var(--bg-secondary)',
                    textAlign: 'center'
                }}>
                    <UploadCloud size={48} color="var(--text-secondary)" style={{marginBottom: '1rem'}} />
                    <p style={{marginBottom: '1rem'}}>Select a <strong>.fit</strong> file to upload</p>
                    
                    <input 
                        type="file" 
                        accept=".fit" 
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

                <div style={{ marginTop: '1.5rem', borderTop: '1px solid var(--border)', paddingTop: '1.5rem' }}>
                    <h3 style={{ marginBottom: '0.5rem' }}>{t('upload.manualTitle', 'Manual Activity Validation')}</h3>
                    <p style={{ color: 'var(--text-secondary)', marginBottom: '1rem' }}>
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
                    <div style={{ marginTop: '1rem', padding: '1rem', borderRadius: '6px', background: status.type === 'success' ? 'rgba(35, 134, 54, 0.12)' : 'rgba(218, 54, 51, 0.1)', color: status.type === 'success' ? 'var(--success)' : 'var(--danger)' }}>
                        <div style={{display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px'}}>
                            {status.type === 'success' ? <CheckCircle size={18}/> : <AlertTriangle size={18}/>} 
                            {status.msg}
             </div>

             <AbbreviationLegend compact />
        </div>
                )}
            </div>
        </div>
    )
}
