import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../context/useAuth';

export default function AuthCallback() {
  const [searchParams] = useSearchParams();
  const code = searchParams.get('code');
  const scope = searchParams.get('scope');
  const missingCode = !code;
  const navigate = useNavigate();
  const { login } = useAuth();
  const [error, setError] = useState(null);
  const callbackTriggeredRef = useRef(false);

  const parseResponseBody = async (res) => {
    const contentType = res.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
      return res.json();
    }
    const text = await res.text();
    return { detail: text || 'Request failed' };
  };

  useEffect(() => {
    if (!code) {
      return;
    }

    if (callbackTriggeredRef.current) {
      return;
    }
    callbackTriggeredRef.current = true;

    fetch('/auth/strava/callback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, scope: scope || undefined }),
    })
      .then(async (res) => {
        const body = await parseResponseBody(res).catch(() => ({}));
        if (!res.ok) {
          throw new Error(body?.detail || 'Authentication failed');
        }
        return body;
      })
      .then(data => {
        login({
          id: data.user_id,
          name: data.athlete_name || 'Athlete',
          strava_id: data.strava_id,
          strava_access_token: data.access_token,
          strava_refresh_token: data.refresh_token,
          strava_expires_at: data.expires_at,
        });
        navigate('/', { replace: true });
      })
      .catch(err => {
        console.error('Auth callback error:', err);
        setError(err.message || 'Authentication failed. Please try again.');
      });
  }, [code, scope, login, navigate]);

  if (missingCode) {
    return (
      <div className="auth-shell">
        <div className="card auth-card">
          <p style={{ color: 'var(--danger)', marginBottom: '1rem' }}>No authorization code received from Strava.</p>
          <button className="btn btn-primary" onClick={() => navigate('/login', { replace: true })}>
            Back to Login
          </button>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="auth-shell">
        <div className="card auth-card">
          <p style={{ color: 'var(--danger)', marginBottom: '1rem' }}>{error}</p>
          <button className="btn btn-primary" onClick={() => navigate('/login', { replace: true })}>
            Back to Login
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="auth-shell">
      <p className="auth-subtitle">Authenticating with Strava...</p>
    </div>
  );
}
