import { useState } from 'react';
import { AuthContext } from './auth-context';

const STORAGE_KEY = 'smartcoach_user';

// Dev bypass user — used when VITE_DEV_AUTH=true
const DEV_USER = {
  id: 'e5bf45fb-52f8-42ae-9557-0bf918e80067',
  name: 'Dev User',
  strava_id: 0,
};

export function AuthProvider({ children }) {
  const isDevAuth = import.meta.env.VITE_DEV_AUTH === 'true';

  const [user, setUser] = useState(() => {
    if (isDevAuth) {
      return DEV_USER;
    }

    const stored = localStorage.getItem(STORAGE_KEY);
    if (!stored) {
      return null;
    }

    try {
      return JSON.parse(stored);
    } catch {
      localStorage.removeItem(STORAGE_KEY);
      return null;
    }
  });

  const loading = false;

  const login = (userData) => {
    setUser(userData);
    localStorage.setItem(STORAGE_KEY, JSON.stringify(userData));
  };

  const logout = () => {
    setUser(null);
    localStorage.removeItem(STORAGE_KEY);
  };

  return (
    <AuthContext.Provider value={{ user, loading, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}
