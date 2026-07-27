'use client';

/**
 * T153 / Phase 10: client-side i18n provider + hook.
 *
 * Wraps the app with ``NextIntlClientProvider`` so client components
 * can call ``useTranslations('tasks')`` without re-implementing the
 * locale plumbing.
 *
 * The locale here is the one resolved by the middleware at request
 * time; we pass it down via a small context so deeply-nested client
 * components don't have to know about cookies / URL.
 */

import { AbstractIntlMessages, NextIntlClientProvider, useTranslations } from 'next-intl';
import {
  createContext,
  ReactNode,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';

import { defaultLocale, isLocale, type Locale } from './config';

type MessageRecord = AbstractIntlMessages;

interface I18nContextValue {
  locale: Locale;
  setLocale: (next: Locale) => void;
}

const I18nContext = createContext<I18nContextValue | null>(null);

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) {
    throw new Error('useI18n must be used inside <I18nProvider>');
  }
  return ctx;
}

export function useTranslationsClient(namespace: string) {
  // Re-export next-intl's hook bound to the provider's locale so the
  // caller doesn't need to pass `locale` explicitly. ``NextIntlClientProvider``
  // is the single source of truth for the active locale.
  return useTranslations(namespace);
}

export interface I18nProviderProps {
  initialLocale: Locale;
  initialMessages: MessageRecord;
  children: ReactNode;
}

export function I18nProvider({
  initialLocale,
  initialMessages,
  children,
}: I18nProviderProps) {
  const [locale, setLocaleState] = useState<Locale>(
    isLocale(initialLocale) ? initialLocale : defaultLocale,
  );
  const [messages, setMessages] = useState<MessageRecord>(initialMessages);

  const setLocale = useMemo(
    () => (next: Locale) => {
      if (!isLocale(next)) return;
      setLocaleState(next);
      // Lazy-load the message file so we don't bundle both.
      import(`../../messages/${next}.json`).then((m) => {
        setMessages(m.default as unknown as MessageRecord);
      });
      // Persist preference for the next request so the middleware can
      // skip re-detection on the next navigation.
      document.cookie = `craftink-locale=${next}; path=/; max-age=31536000; samesite=lax`;
    },
    [],
  );

  // Hydration guard: if a different locale cookie arrives after mount
  // (e.g. via dev-tools), reload the messages.
  useEffect(() => {
    const match = document.cookie.match(/(?:^|;\s*)craftink-locale=([^;]+)/);
    if (!match) return;
    const cookieLocale = decodeURIComponent(match[1]);
    if (isLocale(cookieLocale) && cookieLocale !== locale) {
      setLocale(cookieLocale);
    }
    // We intentionally don't depend on `locale` to avoid an infinite
    // loop — the cookie check runs once on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <I18nContext.Provider value={{ locale, setLocale }}>
      <NextIntlClientProvider locale={locale} messages={messages}>
        {children}
      </NextIntlClientProvider>
    </I18nContext.Provider>
  );
}