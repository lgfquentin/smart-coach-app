import { useMemo, useState } from 'react';
import { useAuth } from '../context/useAuth';
import Calendar from 'react-calendar';
import {
    Play,
    X,
    Trash2,
    HeartPulse,
    SlidersHorizontal,
    AlertTriangle,
    ShieldCheck,
    BadgeInfo,
    ActivitySquare
} from 'lucide-react';
import { format } from 'date-fns';
import { useLanguage } from '../context/useLanguage';
import AbbreviationLegend from '../components/AbbreviationLegend';
import '../Calendar.css';

const EVENT_TYPES = {
    MATCH: { label: 'Football Match', tss: 150, color: '#ff4d4d' },
    TRAINING: { label: 'Football Training', tss: 70, color: '#4dff88' }
};

const SPORT_OPTIONS = [
    { value: 'running', label: 'Running' },
    { value: 'cycling', label: 'Cycling' },
    { value: 'football', label: 'Football' }
];

const SAFETY_PROFILES = {
    conservative: {
        label: 'Conservative',
        maxHighIntensityDays: 1,
        minRestDays: 2,
        allowCrossTrainingRecovery: true,
        rules: [
            '1 high-intensity day max per week',
            '2 rest/recovery days minimum',
            'Cross-training recovery allowed'
        ]
    },
    balanced: {
        label: 'Balanced',
        maxHighIntensityDays: 2,
        minRestDays: 1,
        allowCrossTrainingRecovery: false,
        rules: [
            '2 high-intensity days max per week',
            '1 rest/recovery day minimum',
            'Cross-training disabled by default'
        ]
    },
    performance: {
        label: 'Performance',
        maxHighIntensityDays: 3,
        minRestDays: 1,
        allowCrossTrainingRecovery: false,
        rules: [
            '3 high-intensity days max per week',
            '1 rest/recovery day minimum',
            'Higher risk tolerance profile'
        ]
    },
    custom: {
        label: 'Custom',
        maxHighIntensityDays: 2,
        minRestDays: 1,
        allowCrossTrainingRecovery: false,
        rules: ['Custom values from manual settings']
    }
};

const REASON_CODE_LABELS = {
    kill_switch_readiness_red: 'Hard override: full rest forced by sustained low readiness',
    kill_switch_soft_guard: 'Soft override: intensity downgraded for safety',
    kill_switch_readiness_orange: 'Soft override: orange readiness downgrade',
    readiness_quality_low_no_hard_override: 'Hard override blocked because readiness data quality is low',
    readiness_cooldown_active: 'Hard override blocked due to 48h cooldown',
    red_hysteresis_pending: 'Red state pending: hysteresis not yet satisfied',
    hard_override_blocked: 'Hard override blocked by fail-safe',
    readiness_low_quality: 'Readiness reliability is low',
    cross_training_recovery_exception: 'Cross-training recovery exception applied',
    fixed_event: 'Fixed event kept as user constraint',
    low_calibration_confidence: 'Calibration confidence low: conservative planner mode',
    conservative_mode: 'Conservative calibration mode active',
    factor_clipped_to_bounds: 'Mechanical factor clipped to safe bounds',
    insufficient_samples: 'Insufficient athlete samples for calibration',
    high_intensity: 'High-intensity day',
    very_high_load: 'Very high daily load',
    low_tsb: 'Low predicted form (TSB)',
    critical_tsb: 'Critical predicted form (TSB)',
    back_to_back_intensity: 'Back-to-back intensity detected',
    hrv_suppressed: 'HRV below baseline',
    sleep_debt: 'Sleep below baseline',
    high_fatigue: 'Subjective fatigue elevated',
    pain_alert: 'Pain signal elevated',
    mechanical_stress_elevated: 'Mechanical stress elevated vs metabolic load'
};

const QUALITY_THRESHOLD = 0.55;

function parseSeries(textValue) {
    if (!textValue || !textValue.trim()) return undefined;
    const values = textValue
        .split(',')
        .map((value) => Number(value.trim()))
        .filter((value) => Number.isFinite(value));
    return values.length > 0 ? values : undefined;
}

function parseIntegerSeries(textValue) {
    if (!textValue || !textValue.trim()) return undefined;
    const values = textValue
        .split(',')
        .map((value) => Number(value.trim()))
        .filter((value) => Number.isInteger(value));
    return values.length > 0 ? values : undefined;
}

function readableReasonCode(code) {
    return REASON_CODE_LABELS[code] || code.replaceAll('_', ' ');
}

function describeOverride(flags = []) {
    if (flags.includes('kill_switch_readiness_red')) {
        return {
            type: 'hard',
            label: 'Hard override',
            message: 'Session forced to full rest because sustained red readiness was considered reliable.'
        };
    }
    if (flags.includes('kill_switch_soft_guard') || flags.includes('kill_switch_readiness_orange')) {
        return {
            type: 'soft',
            label: 'Soft override',
            message: 'Session intensity reduced instead of cancelled to keep adaptation while reducing risk.'
        };
    }
    return null;
}

function getRiskColor(riskScore = 0) {
    if (riskScore >= 70) return 'var(--danger)';
    if (riskScore >= 45) return 'var(--warning)';
    return 'var(--success)';
}

function qualityLabel(score = 0) {
    if (score < QUALITY_THRESHOLD) return 'Low';
    if (score < 0.75) return 'Medium';
    return 'High';
}

export default function Planning() {
    const defaultProfile = SAFETY_PROFILES.balanced;

    const [plan, setPlan] = useState(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');

    const [date, setDate] = useState(new Date());
    const [fixedEvents, setFixedEvents] = useState([]);
    const [showModal, setShowModal] = useState(false);
    const [selectedDate, setSelectedDate] = useState(null);

    const [safetyProfile, setSafetyProfile] = useState('balanced');
    const [focusSport, setFocusSport] = useState('running');
    const [athleteTimezone, setAthleteTimezone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/Paris');
    const [kneeCannotRun, setKneeCannotRun] = useState(false);
    const [allowRecoveryCrossTraining, setAllowRecoveryCrossTraining] = useState(defaultProfile.allowCrossTrainingRecovery);
    const [maxHighIntensityDays, setMaxHighIntensityDays] = useState(defaultProfile.maxHighIntensityDays);
    const [minRestDays, setMinRestDays] = useState(defaultProfile.minRestDays);

    const [hrvRmssd, setHrvRmssd] = useState('');
    const [sleepHours, setSleepHours] = useState('');
    const [srpeFatigue, setSrpeFatigue] = useState('');
    const [painScore, setPainScore] = useState('');
    const [recentNegativeCounts, setRecentNegativeCounts] = useState('');
    const [hoursSinceLastHardOverride, setHoursSinceLastHardOverride] = useState('');

    const [hrvHistory, setHrvHistory] = useState('');
    const [sleepHistory, setSleepHistory] = useState('');
    const [srpeHistory, setSrpeHistory] = useState('');
    const [painHistory, setPainHistory] = useState('');
    const [showAdvancedReadiness, setShowAdvancedReadiness] = useState(false);

    const { user } = useAuth();
    const { t } = useLanguage();

    const readinessContext = useMemo(() => {
        const current = {
            hrv_rmssd: hrvRmssd === '' ? undefined : Number(hrvRmssd),
            sleep_hours: sleepHours === '' ? undefined : Number(sleepHours),
            srpe_fatigue: srpeFatigue === '' ? undefined : Number(srpeFatigue),
            pain_score: painScore === '' ? undefined : Number(painScore),
            recent_negative_counts: parseIntegerSeries(recentNegativeCounts),
            hours_since_last_hard_override: hoursSinceLastHardOverride === '' ? undefined : Number(hoursSinceLastHardOverride),
            hrv_history: parseSeries(hrvHistory),
            sleep_history: parseSeries(sleepHistory),
            srpe_history: parseSeries(srpeHistory),
            pain_history: parseSeries(painHistory)
        };

        const hasCurrent = [
            current.hrv_rmssd,
            current.sleep_hours,
            current.srpe_fatigue,
            current.pain_score
        ].some((value) => Number.isFinite(value));
        const hasHistory = [
            current.hrv_history,
            current.sleep_history,
            current.srpe_history,
            current.pain_history
        ].some((value) => Array.isArray(value) && value.length > 0);

        const hasRuleState = Array.isArray(current.recent_negative_counts)
            || Number.isFinite(current.hours_since_last_hard_override);

        return hasCurrent || hasHistory || hasRuleState ? current : undefined;
    }, [
        hrvRmssd,
        sleepHours,
        srpeFatigue,
        painScore,
        recentNegativeCounts,
        hoursSinceLastHardOverride,
        hrvHistory,
        sleepHistory,
        srpeHistory,
        painHistory
    ]);

    const planStartTimestamp = (() => {
        if (!plan?.plan_start) return null;
        const d = new Date(plan.plan_start);
        d.setHours(0, 0, 0, 0);
        return d.getTime();
    })();

    const effectiveRules = plan?.planning_rules || {
        focus_sport: focusSport,
        allow_cross_training_recovery: allowRecoveryCrossTraining,
        max_high_intensity_days: Number(maxHighIntensityDays),
        min_rest_days: Number(minRestDays),
        safety_profile: safetyProfile
    };

    const displayedProfile = effectiveRules.safety_profile || safetyProfile;
    const profileConfig = SAFETY_PROFILES[displayedProfile] || SAFETY_PROFILES.custom;

    const readinessQualityIsLow = plan?.readiness?.data_quality_score != null
        ? plan.readiness.data_quality_score < QUALITY_THRESHOLD
        : false;
    const calibrationConfidenceIsLow = plan?.mechanical_calibration?.confidence != null
        ? plan.mechanical_calibration.confidence < QUALITY_THRESHOLD
        : false;

    const activeRulesByProfile = [
        `Focus sport: ${effectiveRules.focus_sport || 'running'}`,
        `Max high intensity: ${effectiveRules.max_high_intensity_days ?? 2} day(s)/week`,
        `Min rest days: ${effectiveRules.min_rest_days ?? 1} day(s)/week`,
        effectiveRules.allow_cross_training_recovery
            ? 'Cross-training recovery: enabled'
            : 'Cross-training recovery: disabled'
    ];

    const topWarnings = [];
    if (readinessQualityIsLow) {
        topWarnings.push('Readiness signal reliability is low. Planner blocks hard overrides and applies soft guards only.');
    }
    if (plan?.readiness?.cooldown_active) {
        topWarnings.push('48h cooldown is active after a hard override. New hard override is temporarily blocked.');
    }
    if (calibrationConfidenceIsLow || plan?.mechanical_calibration?.conservative_mode) {
        topWarnings.push('Mechanical calibration confidence is low. Conservative constraints are currently active.');
    }

    if (plan?.lock_state?.is_locked) {
        topWarnings.push(`Replanning is currently locked until ${plan.lock_state.lock_until || 'later'}.`);
    }

    const applySafetyProfile = (profileKey) => {
        const profile = SAFETY_PROFILES[profileKey];
        if (!profile) return;
        setSafetyProfile(profileKey);
        setAllowRecoveryCrossTraining(profile.allowCrossTrainingRecovery);
        setMaxHighIntensityDays(profile.maxHighIntensityDays);
        setMinRestDays(profile.minRestDays);
    };

    const markCustomProfile = () => {
        if (safetyProfile !== 'custom') {
            setSafetyProfile('custom');
        }
    };

    const handleGenerate = () => {
        if (!user?.id) return;

        setLoading(true);
        setError('');

        const apiEvents = fixedEvents.map((ev) => ({
            date: ev.date,
            type: ev.type === 'MATCH' ? 'match' : 'training',
            estimated_tss: EVENT_TYPES[ev.type].tss
        }));

        fetch('/planning/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                user_id: user.id,
                target_date: new Date().toISOString().split('T')[0],
                target_tss: 500,
                fixed_events: apiEvents,
                focus_sport: focusSport,
                athlete_timezone: athleteTimezone,
                safety_profile: safetyProfile,
                allow_cross_training_recovery: allowRecoveryCrossTraining,
                max_high_intensity_days: Number(maxHighIntensityDays),
                min_rest_days: Number(minRestDays),
                knee_pain_score: painScore === '' ? undefined : Number(painScore),
                knee_cannot_run: kneeCannotRun,
                readiness_context: readinessContext
            })
        })
            .then(async (res) => {
                const body = await res.json();
                if (!res.ok) {
                    throw new Error(body?.detail || 'Planning request failed.');
                }
                return body;
            })
            .then((data) => {
                setLoading(false);
                setPlan(data);
            })
            .catch((err) => {
                console.error(err);
                setError(err.message || 'Planning failed. Please try again.');
                setLoading(false);
            });
    };

    const onDateClick = (value) => {
        const dateStr = format(value, 'yyyy-MM-dd');
        setSelectedDate(dateStr);
        setShowModal(true);
    };

    const addEvent = (type) => {
        const filtered = fixedEvents.filter((ev) => ev.date !== selectedDate);
        setFixedEvents([...filtered, { date: selectedDate, type }]);
        setShowModal(false);
    };

    const removeEvent = () => {
        setFixedEvents(fixedEvents.filter((ev) => ev.date !== selectedDate));
        setShowModal(false);
    };

    const tileContent = ({ date: tileDate, view }) => {
        if (view !== 'month') return null;
        const dateStr = format(tileDate, 'yyyy-MM-dd');

        const fixed = fixedEvents.find((ev) => ev.date === dateStr);

        let aiItem = null;
        if (plan?.schedule?.length) {
            const currentDate = new Date(tileDate);
            currentDate.setHours(0, 0, 0, 0);
            const fallbackStart = new Date();
            fallbackStart.setHours(0, 0, 0, 0);
            const startTs = planStartTimestamp ?? fallbackStart.getTime();
            const dayDiff = Math.floor((currentDate.getTime() - startTs) / (1000 * 60 * 60 * 24));
            if (dayDiff >= 0 && dayDiff < plan.schedule.length) {
                aiItem = plan.schedule[dayDiff];
            }
        }

        const riskColor = aiItem ? getRiskColor(aiItem.risk_score) : null;

        return (
            <div style={{ width: '100%', height: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
                {fixed && (
                    <div
                        style={{
                            backgroundColor: EVENT_TYPES[fixed.type].color,
                            width: '8px',
                            height: '8px',
                            borderRadius: '50%',
                            marginBottom: '2px'
                        }}
                        title={EVENT_TYPES[fixed.type].label}
                    />
                )}

                {aiItem && (
                    <div className="api-event">
                        {Math.round(aiItem.day_load_tss)} TSS
                        <br />
                        {aiItem.workout.substring(0, 10)}...
                        {riskColor && (
                            <div style={{ marginTop: 2, color: riskColor }}>
                                Risk {Math.round(aiItem.risk_score || 0)}
                            </div>
                        )}
                    </div>
                )}
            </div>
        );
    };

    const schedule = plan?.schedule || [];

    const applyReadinessPreset = (preset) => {
        if (preset === 'fresh') {
            setHrvRmssd('58');
            setSleepHours('8.0');
            setSrpeFatigue('3');
            setPainScore('1');
            setRecentNegativeCounts('0,0');
            setHoursSinceLastHardOverride('96');
            return;
        }
        if (preset === 'normal') {
            setHrvRmssd('50');
            setSleepHours('7.0');
            setSrpeFatigue('5');
            setPainScore('2');
            setRecentNegativeCounts('1,0');
            setHoursSinceLastHardOverride('72');
            return;
        }
        if (preset === 'fatigued') {
            setHrvRmssd('34');
            setSleepHours('5.5');
            setSrpeFatigue('8');
            setPainScore('6');
            setRecentNegativeCounts('2,3');
            setHoursSinceLastHardOverride('24');
        }
    };

    return (
        <div>
            <header className="planning-header">
                <div>
                    <h1 className="text-gradient">{t('planning.title', 'Training Planner')}</h1>
                    <p style={{ color: 'var(--text-secondary)' }}>{t('planning.subtitle', 'Clear rules, one-click generation, and explainable daily decisions.')}</p>
                </div>
                <button className="btn btn-primary planning-generate-btn" onClick={handleGenerate} disabled={loading}>
                    <Play size={18} style={{ marginRight: 8 }} />
                    {loading ? t('planning.generating', 'Generating...') : t('planning.generate', 'Generate Plan')}
                </button>
            </header>

            {plan && (
                <div className="card" style={{ marginBottom: '1rem' }}>
                    <h3 className="section-title"><ShieldCheck size={18} /> {t('planning.decisionSummary', 'Decision Summary')}</h3>
                    <div className="metrics-grid" style={{ marginTop: '0.75rem' }}>
                        <div className="metric-tile">
                            <span className="metric-label">{t('planning.triggerWinner', 'Winner trigger')}</span>
                            <strong>{plan.trigger_winner || 'none'}</strong>
                            <span className="metric-meta">{plan.trigger_reason || 'No trigger reason available'}</span>
                        </div>
                        <div className="metric-tile">
                            <span className="metric-label">{t('planning.cooldown', 'Cooldown')}</span>
                            <strong>{plan.cooldown_state?.replans_24h ?? 0} replans / 24h</strong>
                            <span className="metric-meta">Bypass count: {plan.cooldown_state?.bypass_count_24h ?? 0}</span>
                        </div>
                        <div className="metric-tile">
                            <span className="metric-label">{t('planning.lockState', 'Lock state')}</span>
                            <strong>{plan.lock_state?.is_locked ? t('planning.locked', 'Locked') : t('planning.open', 'Open')}</strong>
                            <span className="metric-meta">Until: {plan.lock_state?.lock_until || t('planning.noLock', 'No lock')}</span>
                        </div>
                    </div>
                </div>
            )}

            {error && (
                <div className="warning-banner" style={{ marginBottom: '1rem' }}>
                    <AlertTriangle size={16} />
                    <span>{error}</span>
                </div>
            )}

            {topWarnings.length > 0 && (
                <div className="warning-stack" style={{ marginBottom: '1rem' }}>
                    {topWarnings.map((warning, idx) => (
                        <div key={`warning-${idx}`} className="warning-banner">
                            <AlertTriangle size={16} />
                            <span>{warning}</span>
                        </div>
                    ))}
                </div>
            )}

            <details className="card compact-section" open>
                <summary className="section-summary">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                        <SlidersHorizontal size={18} /> {t('planning.settings', 'Product Settings')}
                    </span>
                    <span className="section-hint">Safety profile + active rules</span>
                </summary>
                <div className="section-content">
                    <div className="compact-grid">
                        <label className="field-block">
                            <span className="field-label">Safety profile</span>
                            <select value={safetyProfile} onChange={(e) => applySafetyProfile(e.target.value)} className="plan-input">
                                {Object.entries(SAFETY_PROFILES).map(([key, profile]) => (
                                    <option key={key} value={key}>{profile.label}</option>
                                ))}
                            </select>
                        </label>

                        <label className="field-block">
                            <span className="field-label">Focus sport</span>
                            <select
                                value={focusSport}
                                onChange={(e) => {
                                    setFocusSport(e.target.value);
                                    markCustomProfile();
                                }}
                                className="plan-input"
                            >
                                {SPORT_OPTIONS.map((option) => (
                                    <option key={option.value} value={option.value}>{option.label}</option>
                                ))}
                            </select>
                        </label>

                        <label className="field-block">
                            <span className="field-label">Athlete timezone</span>
                            <input
                                className="plan-input"
                                value={athleteTimezone}
                                onChange={(e) => setAthleteTimezone(e.target.value)}
                                placeholder="Europe/Paris"
                            />
                        </label>

                        <label className="field-block">
                            <span className="field-label">Max high-intensity days (7d)</span>
                            <input
                                className="plan-input"
                                type="number"
                                min={0}
                                max={7}
                                value={maxHighIntensityDays}
                                onChange={(e) => {
                                    setMaxHighIntensityDays(e.target.value);
                                    markCustomProfile();
                                }}
                            />
                        </label>

                        <label className="field-block">
                            <span className="field-label">Min rest days (7d)</span>
                            <input
                                className="plan-input"
                                type="number"
                                min={0}
                                max={7}
                                value={minRestDays}
                                onChange={(e) => {
                                    setMinRestDays(e.target.value);
                                    markCustomProfile();
                                }}
                            />
                        </label>
                    </div>

                    <label className="checkbox-inline" style={{ marginTop: '0.75rem' }}>
                        <input
                            type="checkbox"
                            checked={allowRecoveryCrossTraining}
                            onChange={(e) => {
                                setAllowRecoveryCrossTraining(e.target.checked);
                                markCustomProfile();
                            }}
                        />
                        <span>Allow cross-training recovery exception</span>
                    </label>

                    <label className="checkbox-inline" style={{ marginTop: '0.5rem' }}>
                        <input
                            type="checkbox"
                            checked={kneeCannotRun}
                            onChange={(e) => setKneeCannotRun(e.target.checked)}
                        />
                        <span>Knee flag: cannot run today (force bike conversion)</span>
                    </label>

                    <div className="rule-panel">
                        <div className="rule-panel-title">
                            <ShieldCheck size={16} />
                            <span>Active Rules ({profileConfig.label})</span>
                        </div>

                        <div className="rule-chip-list">
                            {activeRulesByProfile.map((rule) => (
                                <span key={rule} className="rule-chip">{rule}</span>
                            ))}
                        </div>

                        <div className="rule-chip-list" style={{ marginTop: 6 }}>
                            {profileConfig.rules.map((rule) => (
                                <span key={`profile-rule-${rule}`} className="rule-chip subtle">{rule}</span>
                            ))}
                        </div>
                    </div>
                </div>
            </details>

            <details className="card compact-section" style={{ marginTop: '1rem' }}>
                <summary className="section-summary">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                        <HeartPulse size={18} /> {t('planning.readiness', 'Readiness Context')}
                    </span>
                    <span className="section-hint">Signals + reliability controls</span>
                </summary>

                <div className="section-content">
                    <p style={{ color: 'var(--text-secondary)', marginBottom: '0.8rem', fontSize: '0.9rem' }}>
                        Use presets for quick checks. Add history to improve confidence and make overrides more reliable.
                    </p>

                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: '1rem' }}>
                        <button type="button" className="btn preset-btn" onClick={() => applyReadinessPreset('fresh')}>Preset: Fresh</button>
                        <button type="button" className="btn preset-btn" onClick={() => applyReadinessPreset('normal')}>Preset: Normal</button>
                        <button type="button" className="btn preset-btn" onClick={() => applyReadinessPreset('fatigued')}>Preset: Fatigued</button>
                    </div>

                    <div className="compact-grid">
                        <input className="plan-input" type="number" placeholder="HRV RMSSD (today)" value={hrvRmssd} onChange={(e) => setHrvRmssd(e.target.value)} />
                        <input className="plan-input" type="number" placeholder="Sleep hours (today)" value={sleepHours} onChange={(e) => setSleepHours(e.target.value)} />
                        <input className="plan-input" type="number" placeholder="sRPE fatigue 1-10" value={srpeFatigue} onChange={(e) => setSrpeFatigue(e.target.value)} />
                        <input className="plan-input" type="number" placeholder="Pain score 1-10" value={painScore} onChange={(e) => setPainScore(e.target.value)} />
                        <input className="plan-input" placeholder="Recent negative counts (e.g. 1,2)" value={recentNegativeCounts} onChange={(e) => setRecentNegativeCounts(e.target.value)} />
                        <input className="plan-input" type="number" placeholder="Hours since last hard override" value={hoursSinceLastHardOverride} onChange={(e) => setHoursSinceLastHardOverride(e.target.value)} />
                    </div>

                    <button
                        type="button"
                        className="toggle-link"
                        style={{ marginTop: '0.75rem' }}
                        onClick={() => setShowAdvancedReadiness((prev) => !prev)}
                    >
                        {showAdvancedReadiness ? 'Hide advanced baseline inputs' : 'Show advanced baseline inputs'}
                    </button>

                    {showAdvancedReadiness && (
                        <div className="compact-grid" style={{ marginTop: '0.75rem' }}>
                            <input className="plan-input" placeholder="HRV history (e.g. 52,50,48...)" value={hrvHistory} onChange={(e) => setHrvHistory(e.target.value)} />
                            <input className="plan-input" placeholder="Sleep history (e.g. 7.2,7.0...)" value={sleepHistory} onChange={(e) => setSleepHistory(e.target.value)} />
                            <input className="plan-input" placeholder="sRPE history (e.g. 4,5,4...)" value={srpeHistory} onChange={(e) => setSrpeHistory(e.target.value)} />
                            <input className="plan-input" placeholder="Pain history (e.g. 2,2,3...)" value={painHistory} onChange={(e) => setPainHistory(e.target.value)} />
                        </div>
                    )}
                </div>
            </details>

            {(plan?.readiness || plan?.mechanical_calibration) && (
                <div className="card transparency-card" style={{ marginTop: '1rem' }}>
                    <h3 className="section-title"><BadgeInfo size={18} /> Reliability & Why</h3>

                    <div className="metrics-grid">
                        {plan?.readiness && (
                            <>
                                <div className="metric-tile">
                                    <span className="metric-label">Readiness score</span>
                                    <strong>{plan.readiness.score}</strong>
                                    <span className="metric-meta">Level: {plan.readiness.level}</span>
                                </div>

                                <div className="metric-tile">
                                    <span className="metric-label">Readiness data quality</span>
                                    <strong>{Math.round((plan.readiness.data_quality_score || 0) * 100)}%</strong>
                                    <span className="metric-meta">Reliability: {qualityLabel(plan.readiness.data_quality_score || 0)}</span>
                                </div>

                                <div className="metric-tile">
                                    <span className="metric-label">Negative signals</span>
                                    <strong>{plan.readiness.negative_signals_count}/4</strong>
                                    <span className="metric-meta">Hysteresis streak: {plan.readiness.hysteresis_streak_days} day(s)</span>
                                </div>
                            </>
                        )}

                        {plan?.mechanical_calibration && (
                            <>
                                <div className="metric-tile">
                                    <span className="metric-label">Calibration confidence</span>
                                    <strong>{Math.round((plan.mechanical_calibration.confidence || 0) * 100)}%</strong>
                                    <span className="metric-meta">Mode: {plan.mechanical_calibration.conservative_mode ? 'Conservative' : 'Calibrated'}</span>
                                </div>

                                <div className="metric-tile">
                                    <span className="metric-label">Mechanical factor</span>
                                    <strong>{plan.mechanical_calibration.factor}</strong>
                                    <span className="metric-meta">Bounds: {plan.mechanical_calibration.bounds?.join(' - ')}</span>
                                </div>
                            </>
                        )}
                    </div>

                    {plan?.readiness?.signal_quality && (
                        <div className="rule-chip-list" style={{ marginTop: 10 }}>
                            {Object.entries(plan.readiness.signal_quality).map(([signal, score]) => (
                                <span key={`signal-quality-${signal}`} className={`rule-chip ${score < QUALITY_THRESHOLD ? 'warning' : 'subtle'}`}>
                                    {signal}: {Math.round(score * 100)}%
                                </span>
                            ))}
                        </div>
                    )}
                </div>
            )}

            {plan?.readiness?.flags?.length > 0 && (
                <div className="card" style={{ marginTop: '1rem' }}>
                    <h3 className="section-title"><ActivitySquare size={18} /> Active Reason Codes</h3>
                    <div className="reason-list">
                        {plan.readiness.flags.map((flag) => (
                            <div key={`readiness-flag-${flag}`} className="reason-item">
                                <span>{readableReasonCode(flag)}</span>
                                <code>{flag}</code>
                            </div>
                        ))}
                    </div>
                </div>
            )}

            <div className="card" style={{ display: 'flex', justifyContent: 'center', marginTop: '1rem' }}>
                <Calendar
                    onChange={setDate}
                    value={date}
                    onClickDay={onDateClick}
                    tileContent={tileContent}
                />
            </div>

            {schedule.length > 0 && (
                <div className="card" style={{ marginTop: '1.5rem' }}>
                    <h3 style={{ marginBottom: '1rem' }}>{t('planning.details', 'Plan Details & Overrides')}</h3>
                    <div style={{ display: 'grid', gap: '0.75rem' }}>
                        {schedule.map((item) => {
                            const override = describeOverride(item.safety_flags || []);
                            const riskColor = getRiskColor(item.risk_score);

                            return (
                                <details
                                    key={`${item.day_index}-${item.date}`}
                                    className="schedule-item"
                                    defaultOpen={item.day_index === 0 && Boolean(override)}
                                >
                                    <summary className="schedule-summary">
                                        <div className="summary-main">
                                            <strong>Day {item.day_index + 1} - {item.workout}</strong>
                                            <span className="summary-meta">{Math.round(item.day_load_tss)} TSS • {item.prescribed_sport}</span>
                                        </div>

                                        <div className="summary-side">
                                            <span style={{ color: riskColor, fontWeight: 700 }}>Risk {Math.round(item.risk_score || 0)}</span>
                                            {override && <span className={`override-pill ${override.type}`}>{override.label}</span>}
                                        </div>
                                    </summary>

                                    <div className="schedule-body">
                                        <div className="meta-row">
                                            <span>Metabolic {Math.round(item.metabolic_load || 0)}</span>
                                            <span>Mechanical {Math.round(item.mechanical_load || 0)}</span>
                                            <span>Calibration {Math.round((item.calibration_confidence || 0) * 100)}%</span>
                                        </div>

                                        <div className="why-text">{item.why}</div>

                                        {override && (
                                            <div className="override-box">
                                                <strong>{override.label}:</strong> {override.message}
                                            </div>
                                        )}

                                        {item.safety_flags?.length > 0 && (
                                            <div className="reason-list compact" style={{ marginTop: 8 }}>
                                                {item.safety_flags.map((flag) => (
                                                    <div key={`${item.day_index}-${flag}`} className="reason-item compact">
                                                        <span>{readableReasonCode(flag)}</span>
                                                        <code>{flag}</code>
                                                    </div>
                                                ))}
                                            </div>
                                        )}
                                    </div>
                                </details>
                            );
                        })}
                    </div>
                </div>
            )}

            <AbbreviationLegend compact />

            {showModal && (
                <div
                    style={{
                        position: 'fixed',
                        top: 0,
                        left: 0,
                        right: 0,
                        bottom: 0,
                        backgroundColor: 'rgba(0,0,0,0.7)',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        zIndex: 1000
                    }}
                >
                    <div className="card" style={{ width: '400px', padding: '2rem', position: 'relative' }}>
                        <button
                            onClick={() => setShowModal(false)}
                            style={{
                                position: 'absolute',
                                top: '1rem',
                                right: '1rem',
                                background: 'none',
                                border: 'none',
                                color: 'var(--text-secondary)',
                                cursor: 'pointer'
                            }}
                        >
                            <X size={20} />
                        </button>

                        <h3>Edit Schedule for {selectedDate}</h3>
                        <p style={{ color: 'var(--text-secondary)', marginBottom: '1.5rem' }}>Add a fixed constraint for this day.</p>

                        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
                            <button className="btn" style={{ backgroundColor: '#1a1f36', border: '1px solid #ff4d4d', color: '#ff4d4d' }} onClick={() => addEvent('MATCH')}>
                                Football Match (~150 TSS)
                            </button>
                            <button className="btn" style={{ backgroundColor: '#1a1f36', border: '1px solid #4dff88', color: '#4dff88' }} onClick={() => addEvent('TRAINING')}>
                                Football Training (~70 TSS)
                            </button>

                            {fixedEvents.find((ev) => ev.date === selectedDate) && (
                                <button className="btn" style={{ marginTop: '1rem', backgroundColor: '#331111', color: '#ff4d4d' }} onClick={removeEvent}>
                                    <Trash2 size={16} style={{ marginRight: 8 }} /> Remove Event
                                </button>
                            )}
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}
