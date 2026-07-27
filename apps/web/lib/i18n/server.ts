/**
 * T153 / Phase 10: server-side i18n helper.
 *
 * Used by Server Components and route handlers to translate copy. We
 * deliberately keep this thin — the bulk of the UI is client-side
 * (Ant Design components), and for those we use the ``useTranslations``
 * hook in ``client.ts``.
 *
 * Usage (Server Component)::
 *
 *     import { getTranslator } from '@/lib/i18n/server';
 *     const t = await getTranslator(locale);
 *     return <h1>{t('tasks.title')}</h1>;
 */

import 'server-only';

import { createTranslator } from 'next-intl';

import { defaultLocale, isLocale, type Locale } from './config';

type MessageRecord = import('next-intl').AbstractIntlMessages;

const messageLoaders: Record<Locale, () => Promise<MessageRecord>> = {
  'zh-CN': () => import('../../messages/zh-CN.json').then((m) => m.default as unknown as MessageRecord),
  'en-US': () => import('../../messages/en-US.json').then((m) => m.default as unknown as MessageRecord),
};

export async function loadMessages(locale: Locale): Promise<MessageRecord> {
  const loader = messageLoaders[locale] ?? messageLoaders[defaultLocale];
  return await loader();
}

/**
 * Resolve a translator bound to the given locale. Falls back to the
 * default locale if an unknown value is passed (defence in depth —
 * middleware already filters).
 */
export async function getTranslator(locale: string) {
  const safe: Locale = isLocale(locale) ? locale : defaultLocale;
  const messages = await loadMessages(safe);
  return createTranslator({ locale: safe, messages });
}