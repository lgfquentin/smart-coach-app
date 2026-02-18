import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, Tooltip, CartesianGrid, Legend } from 'recharts';
import { format, isValid, parseISO } from 'date-fns';
import { useLanguage } from '../context/useLanguage';

function formatChartDate(value, pattern) {
    if (!value) {
        return '';
    }

    const parsedDate = typeof value === 'string' ? parseISO(value) : new Date(value);

    if (!isValid(parsedDate)) {
        return String(value);
    }

    return format(parsedDate, pattern);
}

export default function PMCChart({ data }) {
    const { t } = useLanguage();

    if (!data || data.length === 0) {
        return <div style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-secondary)' }}>{t('dashboard.noData', 'No data available')}</div>;
    }

    return (
        <div style={{ width: '100%', height: 400 }}>
            <ResponsiveContainer>
                <AreaChart data={data} margin={{ top: 10, right: 30, left: 0, bottom: 0 }}>
                    <defs>
                        <linearGradient id="colorCTL" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#2f9b6f" stopOpacity={0.28}/>
                            <stop offset="95%" stopColor="#2f9b6f" stopOpacity={0}/>
                        </linearGradient>
                        <linearGradient id="colorATL" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#0a84ff" stopOpacity={0.22}/>
                             <stop offset="95%" stopColor="#0a84ff" stopOpacity={0}/>
                        </linearGradient>
                    </defs>
                    
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />
                    <XAxis 
                        dataKey="date" 
                        tickFormatter={(value) => formatChartDate(value, 'dd MMM')}
                        stroke="var(--text-secondary)"
                        tick={{fill: 'var(--text-secondary)'}}
                    />
                    <YAxis stroke="var(--text-secondary)" tick={{fill: 'var(--text-secondary)'}} />
                    <Tooltip 
                        contentStyle={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
                        itemStyle={{ color: 'var(--text-primary)' }}
                        labelFormatter={(value) => formatChartDate(value, 'dd MMM yyyy')}
                    />
                    <Legend iconType="circle" iconSize={8} />
                    
                    <Area 
                        type="monotone" 
                        dataKey="ctl" 
                        name={t('dashboard.kpiCtl', 'Fitness (CTL)')}
                        stroke="#2f9b6f" 
                        fillOpacity={1} 
                        fill="url(#colorCTL)" 
                        strokeWidth={2}
                    />
                    <Area 
                        type="monotone" 
                        dataKey="atl" 
                        name={t('dashboard.kpiAtl', 'Fatigue (ATL)')}
                        stroke="#0a84ff" 
                        fillOpacity={1} 
                        fill="url(#colorATL)" 
                        strokeWidth={2}
                    />
                     <Area 
                        type="monotone" 
                        dataKey="tsb" 
                        name={t('dashboard.kpiTsb', 'Form (TSB)')}
                        stroke="#d73a49" 
                        fill="none" 
                        strokeWidth={2}
                        strokeDasharray="5 5"
                    />
                </AreaChart>
            </ResponsiveContainer>
        </div>
    );
}
