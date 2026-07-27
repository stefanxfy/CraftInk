/**
 * T153 / Phase 10: next-intl config.
 *
 * Defines the supported locales and the default. zh-CN is the project
 * default per the spec — we keep en-US as a secondary so the
 * scaffolds (login page, error toasts) can be re-skinned without a
 * copy-paste of the message files.
 *
 * The middleware in ``middleware.ts`` reads this list; do NOT hard-code
 * locales in the matcher or they will drift.
 */

export const locales = ['zh-CN', 'en-US'] as const;
export type Locale = (typeof locales)[number];

export const defaultLocale: Locale = 'zh-CN';

export function isLocale(value: string): value is Locale {
  return (locales as readonly string[]).includes(value);
}