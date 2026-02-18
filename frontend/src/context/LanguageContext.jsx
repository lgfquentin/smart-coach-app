import { useState } from 'react';
import { LanguageContext } from './language-context';
import { translations } from '../i18n/translations';

const STORAGE_KEY = 'smartcoach_language';

function getByPath(obj, path) {
  return path.split('.').reduce((acc, key) => (acc && acc[key] != null ? acc[key] : undefined), obj);
}

export function LanguageProvider({ children }) {
  const [language, setLanguageState] = useState(() => {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored === 'fr' || stored === 'en') return stored;
    return 'en';
  });

  const setLanguage = (nextLanguage) => {
    if (nextLanguage !== 'fr' && nextLanguage !== 'en') return;
    setLanguageState(nextLanguage);
    localStorage.setItem(STORAGE_KEY, nextLanguage);
  };

  const t = (key, fallback) => {
    const langBundle = translations[language] || {};
    const value = getByPath(langBundle, key);
    if (typeof value === 'string') return value;
    if (typeof fallback === 'string') return fallback;
    return key;
  };

  const value = { language, setLanguage, t };

  return <LanguageContext.Provider value={value}>{children}</LanguageContext.Provider>;
}
