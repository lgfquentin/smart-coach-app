import { useState } from 'react';
import { Navigate } from 'react-router-dom';
import { Activity } from 'lucide-react';
import { useAuth } from '../context/useAuth';

export default function Login() {
  const { user, loading: authLoading } = useAuth();
  const [loading, setLoading] = useState(false);

  // If already authenticated (e.g. dev mode), skip login
  if (authLoading) return null;
  if (user) return <Navigate to="/" replace />;

  const handleStravaConnect = async () => {
    setLoading(true);
    try {
      const res = await fetch('/auth/strava');
      const data = await res.json();
      // Redirect to Strava OAuth page
      window.location.href = data.auth_url || data.authorization_url;
    } catch (err) {
      console.error('Failed to initiate Strava auth:', err);
      setLoading(false);
    }
  };

  return (
    <div className="auth-shell">
      <div className="card auth-card">
        <div className="auth-brand">
          <Activity color="var(--accent-primary)" size={36} />
          <h1 className="text-gradient" style={{ margin: 0 }}>SmartCoach</h1>
        </div>

        <p className="auth-subtitle">
          AI-powered training prescription engine.<br />
          Connect your Strava account to get started.
        </p>

        <button
          className="btn btn-primary"
          onClick={handleStravaConnect}
          disabled={loading}
          style={{ width: '100%' }}
        >
          <svg width="20" height="20" viewBox="0 0 16 16" fill="currentColor">
            <path d="M6.731 0L2 9.125h3.022L6.731 5.3l1.71 3.825H11.462L6.731 0zm3.257 9.125l-1.538 3.397-1.538-3.397H4.923L9.988 16l5.066-6.875h-1.989l-1.539 3.397-1.538-3.397z"/>
          </svg>
          {loading ? 'Connecting...' : 'Connect with Strava'}
        </button>
      </div>
    </div>
  );
}
