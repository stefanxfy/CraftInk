/**
 * T158 / Phase 10: Sentry SDK init for the browser.
 *
 * Spec says "init only — don't enable reporting". So:
 *
 *   1. ``initSentry()`` reads ``NEXT_PUBLIC_SENTRY_DSN`` at boot. If
 *      unset, the function is a no-op (we still set a flag so we
 *      don't re-attempt later).
 *   2. We lazy-import the SDK so dev bundles don't pay the cost.
 *   3. PII is off by default. We also redact
 *      ``Authorization``/``Cookie`` headers in the ``beforeSend`` hook
 *      to mirror the backend's belt-and-braces approach.
 *
 * Wire it in ``app/layout.tsx``::
 *
 *     import { initSentry } from '@/lib/sentry';
 *     initSentry();
 */
'use client';

interface SentryConfig {
  dsn: string;
  environment: string;
  release: string;
  tracesSampleRate: number;
  replaysSessionSampleRate: number;
  replaysOnErrorSampleRate: number;
}

let initialised = false;

function resolveConfig(): SentryConfig | null {
  const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN ?? '';
  if (!dsn) return null;
  return {
    dsn,
    environment: process.env.NEXT_PUBLIC_ENV ?? process.env.NODE_ENV ?? 'development',
    release: process.env.NEXT_PUBLIC_APP_VERSION ?? '0.1.0',
    // Spec says "init only — don't enable reporting", so defaults
    // are 0.0 / 0.0. Ops overrides these in env when the team is
    // ready to switch on.
    tracesSampleRate: Number(process.env.NEXT_PUBLIC_SENTRY_TRACES ?? 0),
    replaysSessionSampleRate: Number(
      process.env.NEXT_PUBLIC_SENTRY_REPLAYS_SESSION ?? 0,
    ),
    replaysOnErrorSampleRate: Number(
      process.env.NEXT_PUBLIC_SENTRY_REPLAYS_ERROR ?? 0,
    ),
  };
}

const REDACTED_HEADER_KEYS = new Set([
  'authorization',
  'cookie',
  'x-api-key',
  'x-csrf-token',
]);

function redactHeaders(headers: Record<string, string> | undefined): Record<string, string> | undefined {
  if (!headers) return headers;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(headers)) {
    out[k] = REDACTED_HEADER_KEYS.has(k.toLowerCase()) ? '[Redacted]' : v;
  }
  return out;
}

export function initSentry(): boolean {
  if (initialised) return true;
  if (typeof window === 'undefined') return false; // SSR — skip
  const cfg = resolveConfig();
  if (!cfg) return false;

  // Dynamic import — sentry-sdk must NOT end up in the dev bundle.
  // We import and then call init lazily.
  //
  // @sentry/nextjs is OPTIONAL — we type the dynamic import as
  // ``any`` because the package may not be installed in the MVP
  // build. Plan T158 explicitly says "init only — don't enable
  // reporting" so we don't pull a new runtime dep.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  void (import('@sentry/nextjs' as string) as Promise<any>)
    .then((mod) => {
      mod.init({
        dsn: cfg.dsn,
        environment: cfg.environment,
        release: `craftink-web@${cfg.release}`,
        tracesSampleRate: cfg.tracesSampleRate,
        replaysSessionSampleRate: cfg.replaysSessionSampleRate,
        replaysOnErrorSampleRate: cfg.replaysOnErrorSampleRate,
        sendDefaultPii: false,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        beforeSend(event: any) {
          try {
            const req = event.request;
            if (req) {
              req.headers = redactHeaders(req.headers);
            }
          } catch {
            /* swallow — never break the transport */
          }
          return event;
        },
      });
      initialised = true;
      // eslint-disable-next-line no-console
      console.info('[sentry] initialised env=%s', cfg.environment);
    })
    .catch((err: unknown) => {
      // The SDK isn't installed — that's fine in MVP. Log once so
      // ops can see it but don't pollute every page nav.
      // eslint-disable-next-line no-console
      console.info('[sentry] SDK not installed; skipping init', err);
    });
  return true;
}

export function captureClientError(err: unknown, extra?: Record<string, unknown>): void {
  if (!initialised) return;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  void (import('@sentry/nextjs' as string) as Promise<any>)
    .then((mod) => {
      mod.captureException(err, { extra });
    })
    .catch(() => {
      /* no-op */
    });
}