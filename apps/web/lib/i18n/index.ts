/**
 * T153 / Phase 10: i18n re-exports.
 *
 * Single entry so consumers can write::
 *
 *     import { useTranslationsClient, defaultLocale } from '@/lib/i18n';
 *
 * without knowing which file the helper lives in.
 */

export { locales, defaultLocale, isLocale, type Locale } from './config';
export { I18nProvider, useI18n, useTranslationsClient } from './client';
export { getTranslator, loadMessages } from './server';