import { useEffect, useMemo, useState } from 'react';
import { format, isValid, parseISO } from 'date-fns';
import {
  ResponsiveContainer,
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  Legend,
  BarChart,
  Bar,
} from 'recharts';
import { Activity, Bike, Gauge, Mountain, Route, Timer, TrendingUp } from 'lucide-react';
import { useAuth } from '../context/useAuth';
import { useLanguage } from '../context/useLanguage';

function toDate(value) {
  if (!value) return null;
  const parsed = typeof value === 'string' ? parseISO(value) : new Date(value);
  return isValid(parsed) ? parsed : null;
}

function formatDate(value, pattern = 'dd MMM') {
  const dt = toDate(value);
  if (!dt) return String(value || '');
  return format(dt, pattern);
}

function formatDuration(totalSec) {
  const sec = Math.max(0, Math.round(Number(totalSec || 0)));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
  return `${m}m ${String(s).padStart(2, '0')}s`;
}

function formatPace(minPerKm) {
  const value = Number(minPerKm || 0);
  if (!Number.isFinite(value) || value <= 0) return '-';
  const totalSec = Math.round(value * 60);
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, '0')} /km`;
}

function estimateVmaFrom5k(threeOrFiveKTimeSec) {
  const sec = Number(threeOrFiveKTimeSec || 0);
  if (!Number.isFinite(sec) || sec <= 0) return null;
  const speedKmh = (5000 / sec) * 3.6;
  return Number((speedKmh / 0.88).toFixed(2));
}

export default function RunningStats() {
  const { user } = useAuth();
  const { t } = useLanguage();
  const [sportTab, setSportTab] = useState('running');
  const [runningStats, setRunningStats] = useState(null);
  const [cyclingStats, setCyclingStats] = useState(null);
  const [runningError, setRunningError] = useState('');
  const [cyclingError, setCyclingError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!user?.id) return;

    Promise.allSettled([
      fetch(`/users/${user.id}/running-stats?window_days=84&weekly_weeks=12`).then(async (res) => {
        if (!res.ok) {
          const body = await res.text();
          throw new Error(body || 'Failed to load running stats');
        }
        return res.json();
      }),
      fetch(`/users/${user.id}/cycling-stats?window_days=84`).then(async (res) => {
        if (res.status === 404) return null;
        if (!res.ok) {
          const body = await res.text();
          throw new Error(body || 'Failed to load cycling stats');
        }
        return res.json();
      }),
    ])
      .then(([runningResult, cyclingResult]) => {
        if (runningResult.status === 'fulfilled') {
          setRunningStats(runningResult.value || null);
        } else {
          setRunningError(runningResult.reason?.message || 'Failed to load running stats');
        }

        if (cyclingResult.status === 'fulfilled') {
          setCyclingStats(cyclingResult.value || null);
        } else {
          setCyclingError(cyclingResult.reason?.message || 'Failed to load cycling stats');
        }
      })
      .finally(() => {
        setLoading(false);
      });
  }, [user?.id]);

  const runningOverview = runningStats?.overview || {};
  const cyclingOverview = cyclingStats?.overview || {};

  const runningRecordsSeries = useMemo(() => {
    const bestEfforts = runningStats?.best_efforts || {};
    const labels = [
      { key: '5k', label: '5K' },
      { key: '10k', label: '10K' },
      { key: 'half_marathon', label: 'HM' },
    ];

    return labels
      .map(({ key, label }) => {
        const effort = bestEfforts[key];
        const sec = Number(effort?.equivalent_time_sec || 0);
        if (!sec) return null;
        return {
          label,
          recordSec: Math.round(sec),
          vma: estimateVmaFrom5k(key === '5k' ? sec : sec * (5000 / (key === '10k' ? 10000 : 21097.5))),
          sourceDate: effort?.source_date || null,
        };
      })
      .filter(Boolean);
  }, [runningStats]);

  const runningVmaTimeline = useMemo(() => {
    const timeline = runningStats?.vma_timeline;
    if (Array.isArray(timeline) && timeline.length) {
      return timeline.map((point) => ({
        date: point.date,
        vma: Number(point.vma || 0),
      }));
    }

    const fiveK = runningStats?.best_efforts?.['5k'];
    if (!fiveK?.source_date || !fiveK?.equivalent_time_sec) return [];

    const vma = estimateVmaFrom5k(fiveK.equivalent_time_sec);
    if (!vma) return [];
    return [{ date: fiveK.source_date, vma }];
  }, [runningStats]);

  const cyclingWkgSeries = useMemo(() => {
    const timeline = cyclingStats?.wkg_timeline;
    if (!Array.isArray(timeline)) return [];
    return timeline.map((point) => ({
      date: point.date,
      wkg: Number(point.wkg || 0),
    }));
  }, [cyclingStats]);

  return (
    <div>
      <header className="dashboard-header page-header">
        <div>
          <h1 className="text-gradient">{t('sportStats.title', 'Sport Stats')}</h1>
          <p className="page-subtitle">{t('sportStats.subtitle', 'Running and cycling views with sport-specific indicators.')}</p>
        </div>
        <div className="sport-switch" role="tablist" aria-label="Sport selector">
          <button
            className={`sport-switch-btn ${sportTab === 'running' ? 'active' : ''}`}
            onClick={() => setSportTab('running')}
            role="tab"
            aria-selected={sportTab === 'running'}
          >
            <Route size={14} /> {t('sportStats.running', 'Running')}
          </button>
          <button
            className={`sport-switch-btn ${sportTab === 'cycling' ? 'active' : ''}`}
            onClick={() => setSportTab('cycling')}
            role="tab"
            aria-selected={sportTab === 'cycling'}
          >
            <Bike size={14} /> {t('sportStats.cycling', 'Cycling')}
          </button>
        </div>
      </header>

      {sportTab === 'running' ? (
        <>
          <section className="running-stats-grid">
            <article className="metric-tile">
              <span className="metric-label"><Activity size={14} /> {t('sportStats.sessions', 'Sessions')}</span>
              <strong>{runningOverview.sessions ?? '-'}</strong>
              <span className="metric-meta">{t('sportStats.window84', '84 days')}</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Route size={14} /> {t('sportStats.distance', 'Distance')}</span>
              <strong>{runningOverview.total_distance_km ?? '-'}</strong>
              <span className="metric-meta">km</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Timer size={14} /> {t('sportStats.pace', 'Avg pace')}</span>
              <strong>{formatPace(runningOverview.avg_pace_min_per_km)}</strong>
              <span className="metric-meta">{t('sportStats.window84', '84 days')}</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Gauge size={14} /> VMA</span>
              <strong>{runningVmaTimeline.at(-1)?.vma ? `${runningVmaTimeline.at(-1).vma} km/h` : '-'}</strong>
              <span className="metric-meta">{t('sportStats.estimate', 'estimated')}</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Mountain size={14} /> {t('sportStats.longestRun', 'Longest run')}</span>
              <strong>{runningOverview.longest_run_km ?? '-'}</strong>
              <span className="metric-meta">km</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><TrendingUp size={14} /> {t('sportStats.time', 'Time')}</span>
              <strong>{formatDuration(runningOverview.total_time_sec)}</strong>
              <span className="metric-meta">{t('sportStats.window84', '84 days')}</span>
            </article>
          </section>

          <section className="running-chart-grid">
            <div className="card">
              <div className="dashboard-chart-head">
                <h3>{t('sportStats.recordsCurve', 'Running record curve')}</h3>
                <span className="dashboard-subtle">5K / 10K / HM</span>
              </div>
              {loading ? (
                <p className="dashboard-subtle">{t('dashboard.loading', 'Loading data...')}</p>
              ) : runningRecordsSeries.length ? (
                <div className="running-chart-wrap compact">
                  <ResponsiveContainer>
                    <BarChart data={runningRecordsSeries} margin={{ top: 8, right: 8, left: 0, bottom: 4 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                      <XAxis dataKey="label" stroke="var(--text-secondary)" tick={{ fill: 'var(--text-secondary)' }} />
                      <YAxis stroke="var(--text-secondary)" tick={{ fill: 'var(--text-secondary)' }} />
                      <Tooltip
                        contentStyle={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
                        formatter={(value) => [formatDuration(value), t('sportStats.recordTime', 'Record time')]}
                        labelFormatter={(label, payload) => {
                          const sourceDate = payload?.[0]?.payload?.sourceDate;
                          return sourceDate ? `${label} (${formatDate(sourceDate, 'dd MMM yyyy')})` : label;
                        }}
                      />
                      <Bar dataKey="recordSec" name={t('sportStats.recordTime', 'Record time')} radius={[8, 8, 0, 0]} fill="#0e7c66" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              ) : (
                <p className="dashboard-subtle">{t('sportStats.noRunningRecords', 'No running record data available yet.')}</p>
              )}
            </div>

            <div className="card">
              <div className="dashboard-chart-head">
                <h3>{t('sportStats.vmaCurve', 'VMA curve')}</h3>
              </div>
              {loading ? (
                <p className="dashboard-subtle">{t('dashboard.loading', 'Loading data...')}</p>
              ) : runningVmaTimeline.length ? (
                <div className="running-chart-wrap compact">
                  <ResponsiveContainer>
                    <LineChart data={runningVmaTimeline} margin={{ top: 8, right: 8, left: 0, bottom: 4 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                      <XAxis dataKey="date" tickFormatter={(v) => formatDate(v)} stroke="var(--text-secondary)" tick={{ fill: 'var(--text-secondary)' }} />
                      <YAxis stroke="var(--text-secondary)" tick={{ fill: 'var(--text-secondary)' }} domain={['auto', 'auto']} />
                      <Tooltip
                        contentStyle={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
                        labelFormatter={(v) => formatDate(v, 'dd MMM yyyy')}
                        formatter={(value) => [`${value} km/h`, 'VMA']}
                      />
                      <Legend iconType="circle" iconSize={8} />
                      <Line type="monotone" dataKey="vma" name="VMA" stroke="#b98a2f" strokeWidth={2} dot={{ r: 3 }} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              ) : (
                <p className="dashboard-subtle">{t('sportStats.noVmaData', 'No VMA timeline yet. It will appear when progression data is available.')}</p>
              )}
            </div>
          </section>

          {runningError ? <p style={{ marginTop: '0.75rem', color: 'var(--danger)' }}>{runningError}</p> : null}
        </>
      ) : (
        <>
          <section className="running-stats-grid" style={{ marginBottom: '1rem' }}>
            <article className="metric-tile">
              <span className="metric-label"><Activity size={14} /> {t('sportStats.sessions', 'Sessions')}</span>
              <strong>{cyclingOverview.sessions ?? '-'}</strong>
              <span className="metric-meta">{t('sportStats.window84', '84 days')}</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Route size={14} /> {t('sportStats.distance', 'Distance')}</span>
              <strong>{cyclingOverview.total_distance_km ?? '-'}</strong>
              <span className="metric-meta">km</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Mountain size={14} /> {t('sportStats.elevationGain', 'Elevation gain')}</span>
              <strong>{cyclingOverview.total_elevation_gain_m ?? '-'}</strong>
              <span className="metric-meta">m+</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><TrendingUp size={14} /> {t('sportStats.time', 'Time')}</span>
              <strong>{formatDuration(cyclingOverview.total_time_sec)}</strong>
              <span className="metric-meta">{t('sportStats.window84', '84 days')}</span>
            </article>
            <article className="metric-tile">
              <span className="metric-label"><Bike size={14} /> {t('sportStats.longestRide', 'Longest ride')}</span>
              <strong>{cyclingOverview.longest_ride_km ?? '-'}</strong>
              <span className="metric-meta">km</span>
            </article>
          </section>

          <section className="running-chart-grid" style={{ gridTemplateColumns: '1fr' }}>
            <div className="card">
              <div className="dashboard-chart-head">
                <h3>{t('sportStats.wkgCurve', 'W/kg curve')}</h3>
              </div>
              {loading ? (
                <p className="dashboard-subtle">{t('dashboard.loading', 'Loading data...')}</p>
              ) : cyclingWkgSeries.length ? (
                <div className="running-chart-wrap">
                  <ResponsiveContainer>
                    <LineChart data={cyclingWkgSeries} margin={{ top: 8, right: 8, left: 0, bottom: 4 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                      <XAxis dataKey="date" tickFormatter={(v) => formatDate(v)} stroke="var(--text-secondary)" tick={{ fill: 'var(--text-secondary)' }} />
                      <YAxis stroke="var(--text-secondary)" tick={{ fill: 'var(--text-secondary)' }} domain={['auto', 'auto']} />
                      <Tooltip
                        contentStyle={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
                        labelFormatter={(v) => formatDate(v, 'dd MMM yyyy')}
                        formatter={(value) => [`${value} W/kg`, 'W/kg']}
                      />
                      <Legend iconType="circle" iconSize={8} />
                      <Line type="monotone" dataKey="wkg" name="W/kg" stroke="#0a84ff" strokeWidth={2} dot={{ r: 3 }} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              ) : (
                <p className="dashboard-subtle">{t('sportStats.noCyclingData', 'Cycling W/kg data is not available yet. Add /users/{id}/cycling-stats to unlock this view.')}</p>
              )}
            </div>
          </section>
          {cyclingError ? <p style={{ marginTop: '0.75rem', color: 'var(--danger)' }}>{cyclingError}</p> : null}
        </>
      )}
    </div>
  );
}
