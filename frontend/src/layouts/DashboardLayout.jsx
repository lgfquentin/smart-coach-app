import { Link, useLocation } from 'react-router-dom';
import { LayoutDashboard, Calendar, UploadCloud, Activity, LogOut } from 'lucide-react';
import { useAuth } from '../context/useAuth';
import { useLanguage } from '../context/useLanguage';

export default function DashboardLayout({ children }) {
  const location = useLocation();
  const { user, logout } = useAuth();
  const { language, setLanguage, t } = useLanguage();
  
  const navItems = [
    { path: '/', label: t('nav.overview', 'Overview'), icon: LayoutDashboard },
    { path: '/planning', label: t('nav.planning', 'Smart Planning'), icon: Calendar },
    { path: '/upload', label: t('nav.upload', 'Activity Lab'), icon: UploadCloud },
  ];

  return (
    <div className="layout">
      <aside className="sidebar">
        <div style={{ marginBottom: '2rem', display: 'flex', alignItems: 'center', gap: '10px' }}>
          <Activity color="var(--accent-primary)" size={28} />
          <h2 className="text-gradient" style={{ margin: 0 }}>SmartCoach</h2>
        </div>
        
        <nav>
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = location.pathname === item.path;
            return (
              <Link 
                key={item.path} 
                to={item.path} 
                className={`sidebar-link ${isActive ? 'active' : ''}`}
              >
                <Icon size={20} />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="lang-switch-wrap">
          <span className="lang-switch-label">{t('nav.language', 'Language')}</span>
          <div className="lang-switch">
            <button
              type="button"
              className={`lang-btn ${language === 'en' ? 'active' : ''}`}
              onClick={() => setLanguage('en')}
            >
              EN
            </button>
            <button
              type="button"
              className={`lang-btn ${language === 'fr' ? 'active' : ''}`}
              onClick={() => setLanguage('fr')}
            >
              FR
            </button>
          </div>
        </div>

        {/* User section at bottom of sidebar */}
        <div style={{ marginTop: 'auto', paddingTop: '2rem', borderTop: '1px solid var(--border)' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <span style={{ color: 'var(--text-secondary)', fontSize: '0.85rem' }}>
              {user?.name || 'Athlete'}
            </span>
            <button
              onClick={logout}
              style={{
                background: 'none',
                border: 'none',
                color: 'var(--text-secondary)',
                cursor: 'pointer',
                padding: '4px',
                display: 'flex',
                alignItems: 'center',
              }}
              title={t('nav.logout', 'Logout')}
            >
              <LogOut size={16} />
            </button>
          </div>
        </div>
      </aside>
      
      <main className="main-content">
        {children}
      </main>
    </div>
  );
}
