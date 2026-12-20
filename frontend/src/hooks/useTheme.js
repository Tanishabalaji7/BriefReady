import { useEffect, useState } from 'react';

const SESSION_KEY = 'briefready_theme';

export function useTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      const saved = window.sessionStorage.getItem(SESSION_KEY);
      if (saved === 'light' || saved === 'dark') {
        return saved;
      }
    } catch {
      // sessionStorage unavailable
    }
    return 'light';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      window.sessionStorage.setItem(SESSION_KEY, theme);
    } catch {
      // ignore storage errors
    }
  }, [theme]);

  const toggleTheme = () => {
    setTheme((prev) => (prev === 'light' ? 'dark' : 'light'));
  };

  return { theme, toggleTheme };
}

