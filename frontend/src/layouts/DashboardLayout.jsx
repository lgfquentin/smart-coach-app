import { Link, useLocation } from 'react-router-dom';
import { LayoutDashboard, Calendar, UploadCloud, Activity, LogOut, BarChart3 } from 'lucide-react';
import { useAuth } from '../context/useAuth';
import { useLanguage } from '../context/useLanguage';

export default function DashboardLayout({ children }) {
  const location = useLocation();
  const { user, logout } = useAuth();
  const { language, setLanguage, t } = useLanguage();
  
  const navItems = [
    { path: '/', label: t('nav.overview', 'Overview'), icon: LayoutDashboard },
    { path: '/running-stats', label: t('nav.sportStats', 'Sport Stats'), icon: BarChart3 },
    { path: '/planning', label: t('nav.planning', 'Smart Planning'), icon: Calendar },
    { path: '/upload', label: t('nav.upload', 'Activity Lab'), icon: UploadCloud },
  ];

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand-block">
          <Activity color="var(--accent-primary)" size={24} />
          <div>
            <h2 className="text-gradient" style={{ margin: 0 }}>SmartCoach</h2>
            <p className="brand-subtitle">Adaptive coaching engine</p>
          </div>
        </div>

        <nav className="sidebar-nav">
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = location.pathname === item.path;
            return (
              <Link 
                key={item.path} 
                to={item.path} 
                className={`sidebar-link ${isActive ? 'active' : ''}`}
              >
                <Icon size={18} />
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

        <div className="sidebar-footer">
          <div className="sidebar-user-row">
            <span className="sidebar-user-name">
              {user?.name || 'Athlete'}
            </span>
            <button
              onClick={logout}
              className="icon-button"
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
