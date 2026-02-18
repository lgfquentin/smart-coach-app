import { useEffect, useMemo, useState } from 'react';
import { useAuth } from '../context/useAuth';
import { useLanguage } from '../context/useLanguage';
import PMCChart from '../components/PMCChart';
import { Activity, Gauge, HeartPulse, Sparkles } from 'lucide-react';
import AbbreviationLegend from '../components/AbbreviationLegend';

export default function Dashboard() {
    const [history, setHistory] = useState([]);
    const [loading, setLoading] = useState(true);
    const { user } = useAuth();
    const { t } = useLanguage();

    useEffect(() => {
        if (!user?.id) return;

        fetch(`/users/${user.id}/history`)
            .then(res => res.json())
            .then(data => {
                setHistory(data);
                setLoading(false);
            })
            .catch(err => {
                console.error("Failed to fetch history:", err);
                setLoading(false);
            });
    }, [user?.id]);

    const latest = history.length > 0 ? history[history.length - 1] : null;

    const summary = useMemo(() => {
        if (!history.length) {
            return {
                ctl: '-',
                atl: '-',
                tsb: '-',
                weeklyLoad: '-',
                readinessHint: t('dashboard.noData', 'No data available')
            };
        }

        const recent = history.slice(-7);
        const weeklyLoad = Math.round(
            recent.reduce((acc, day) => acc + Number(day.load_total || 0), 0)
        );
        const tsb = Number(latest?.tsb || 0);

        let readinessHint = t('dashboard.balanced', 'Balanced load profile');
        if (tsb <= -20) readinessHint = t('dashboard.fatigue', 'High fatigue, protect recovery');
        else if (tsb >= 10) readinessHint = t('dashboard.freshness', 'Fresh profile, quality day possible');

        return {
            ctl: Math.round(Number(latest?.ctl || 0)),
            atl: Math.round(Number(latest?.atl || 0)),
            tsb: Math.round(tsb),
            weeklyLoad,
            readinessHint
        };
    }, [history, latest, t]);

    return (
        <div>
            <header className="dashboard-header">
                <div>
                    <h1 className="text-gradient">{t('dashboard.title', 'Dashboard')}</h1>
                    <p style={{ color: 'var(--text-secondary)' }}>{t('dashboard.subtitle', 'Welcome back')}, {user?.name || 'Athlete'}.</p>
                </div>
                <div className="dashboard-pill">
                    <Sparkles size={15} />
                    <span>{summary.readinessHint}</span>
                </div>
            </header>

            <section className="dashboard-kpis">
                <div className="metric-tile">
                    <span className="metric-label"><Gauge size={14} /> {t('dashboard.kpiCtl', 'Fitness (CTL)')}</span>
                    <strong>{summary.ctl}</strong>
                </div>

                <div className="metric-tile">
                    <span className="metric-label"><HeartPulse size={14} /> {t('dashboard.kpiAtl', 'Fatigue (ATL)')}</span>
                    <strong>{summary.atl}</strong>
                </div>

                <div className="metric-tile">
                    <span className="metric-label"><Activity size={14} /> {t('dashboard.kpiTsb', 'Form (TSB)')}</span>
                    <strong>{summary.tsb}</strong>
                </div>

                <div className="metric-tile">
                    <span className="metric-label">7-day load</span>
                    <strong>{summary.weeklyLoad}</strong>
                    <span className="metric-meta">TSS total</span>
                </div>
            </section>

            <div className="card" style={{ marginTop: '1rem' }}>
                <div className="dashboard-chart-head">
                    <h3>{t('dashboard.chartTitle', 'Performance Management Chart')}</h3>
                    <span className="dashboard-subtle">{history.length || 0} {t('dashboard.days', 'days')}</span>
                </div>

                {loading ? (
                    <p style={{ color: 'var(--text-secondary)' }}>{t('dashboard.loading', 'Loading data...')}</p>
                ) : (
                    <PMCChart data={history} />
                )}
            </div>

            <AbbreviationLegend compact />
        </div>
    )
}
