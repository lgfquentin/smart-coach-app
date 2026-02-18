import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../context/useAuth';

export default function AuthCallback() {
  const [searchParams] = useSearchParams();
  const code = searchParams.get('code');
  const missingCode = !code;
  const navigate = useNavigate();
  const { login } = useAuth();
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!code) {
      return;
    }

    fetch('/auth/strava/callback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code }),
    })
      .then(res => {
        if (!res.ok) throw new Error('Authentication failed');
        return res.json();
      })
      .then(data => {
        login({
          id: data.user_id,
          name: data.athlete_name || 'Athlete',
          strava_id: data.strava_id,
        });
        navigate('/', { replace: true });
      })
      .catch(err => {
        console.error('Auth callback error:', err);
        setError('Authentication failed. Please try again.');
      });
  }, [code, login, navigate]);

  if (missingCode) {
    return (
      <div style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: 'var(--bg-primary)',
      }}>
        <div className="card" style={{ maxWidth: '420px', textAlign: 'center', padding: '2rem' }}>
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
      <div style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: 'var(--bg-primary)',
      }}>
        <div className="card" style={{ maxWidth: '420px', textAlign: 'center', padding: '2rem' }}>
          <p style={{ color: 'var(--danger)', marginBottom: '1rem' }}>{error}</p>
          <button className="btn btn-primary" onClick={() => navigate('/login', { replace: true })}>
            Back to Login
          </button>
        </div>
      </div>
    );
  }

  return (
    <div style={{
      minHeight: '100vh',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      background: 'var(--bg-primary)',
    }}>
      <p style={{ color: 'var(--text-secondary)' }}>Authenticating with Strava...</p>
    </div>
  );
}
