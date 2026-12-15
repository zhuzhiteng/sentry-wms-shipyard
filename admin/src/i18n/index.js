import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import en from './en.json';
import zhCN from './zh-CN.json';

export const LOCALE_STORAGE_KEY = 'sentry.locale';
export const DEFAULT_LOCALE = 'zh-CN';
export const SUPPORTED_LOCALES = [DEFAULT_LOCALE, 'en'];

/** Locale persisted by the last switch, or the default when absent/invalid. */
export function readStoredLocale() {
  try {
    const stored = localStorage.getItem(LOCALE_STORAGE_KEY);
    if (SUPPORTED_LOCALES.includes(stored)) return stored;
  } catch {
    /* private mode / quota: fall through to the default */
  }
  return DEFAULT_LOCALE;
}

// Resources are imported inline, so init() completes synchronously and t()
// is usable during the first render (no suspense / async backend).
i18n.use(initReactI18next).init({
  resources: {
    en: { translation: en },
    'zh-CN': { translation: zhCN },
  },
  lng: readStoredLocale(),
  fallbackLng: 'en',
  supportedLngs: SUPPORTED_LOCALES,
  // Missing keys fall back to `en`, then to the key itself. Never render null.
  returnNull: false,
  interpolation: { escapeValue: false },
});

/** Keep the <html lang> attribute in step with the active locale. */
function syncDocumentLang(locale) {
  if (typeof document !== 'undefined') {
    document.documentElement.lang = locale;
  }
}

syncDocumentLang(i18n.language);

/** Switch locale, persist it and update <html lang>. Returns the change promise. */
export function changeLocale(locale) {
  const next = SUPPORTED_LOCALES.includes(locale) ? locale : DEFAULT_LOCALE;
  try {
    localStorage.setItem(LOCALE_STORAGE_KEY, next);
  } catch {
    /* switching still applies for this session */
  }
  syncDocumentLang(next);
  return i18n.changeLanguage(next);
}

export function currentLocale() {
  return i18n.language;
}

export default i18n;
