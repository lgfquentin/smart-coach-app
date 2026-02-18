import { BookOpenText } from 'lucide-react';
import { useLanguage } from '../context/useLanguage';

const KEY_ORDER = ['CTL', 'ATL', 'TSB', 'TSS', 'HRV', 'sRPE', 'FTP', 'PMA', 'RSA', 'Z1', 'Z2', 'JMinus1', 'JPlus1'];

export default function AbbreviationLegend({ compact = false }) {
  const { t } = useLanguage();

  return (
    <div className="card" style={{ marginTop: compact ? '0.75rem' : '1rem' }}>
      <h3 className="section-title"><BookOpenText size={18} /> {t('abbreviations.title', 'Abbreviation Legend')}</h3>
      <div className="abbr-grid" style={{ marginTop: '0.75rem' }}>
        {KEY_ORDER.map((key) => (
          <div key={key} className="abbr-item">
            <strong>{key}</strong>
            <span>{t(`abbreviations.${key}`, key)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
