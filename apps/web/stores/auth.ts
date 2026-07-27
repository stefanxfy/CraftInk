'use client';

import { create } from 'zustand';

import { apiPost } from '../lib/api/client';

/** Single-user MVP: store a randomly generated user id + WS token locally.
 *
 * The WS token is short-lived (HMAC-signed, server-issued via
 * ``POST /v1/auth/ws-token``). ``ensureWsToken`` lazily fetches one the
 * first time the WS transport needs it; the workspace layout also calls it
 * proactively on mount so a detail page can connect without a round-trip.
 */
interface AuthState {
  userId: string;
  wsToken: string | null;
  /** In-flight token fetch so concurrent callers share one request. */
  _pending: Promise<string | null> | null;
  setWsToken: (token: string | null) => void;
  /** Return a still-valid cached token, or fetch + cache a fresh one.
   *  Resolves to ``null`` if issuance is unreachable.
   *
   *  The cached token is probed best-effort against the format's
   *  ``expires_at`` segment (issue format is ``head.expires.nonce.digest``).
   *  An expired cache is treated as missing — otherwise a stale token in
   *  ``localStorage`` causes ``WS_TOKEN_EXPIRED`` to ricochet forever
   *  through the reconnect loop.  We deliberately do NOT verify the HMAC
   *  here: ``auth_token.py`` is authoritative on the server side; we only
   *  need to skip the obvious case where ``Date.now() / 1000 >= expires``.
   *  Pass ``{ force: true }`` to bypass the cache (used by the WS
   *  reconnect path when the server rejected the previous token). */
  ensureWsToken: (opts?: { force?: boolean }) => Promise<string | null>;
}

/** Best-effort expiry probe used by ``ensureWsToken``.
 *  Returns ``true`` iff the token looks unexpired. Malformed tokens are
 *  treated as expired so the caller falls through to a fresh fetch. */
function wsTokenLooksFresh(token: string): boolean {
  const parts = token.split('.');
  if (parts.length !== 4) return false;
  const expRaw = parts[1];
  const exp = Number(expRaw);
  if (!Number.isFinite(exp) || exp <= 0) return false;
  return exp > Math.floor(Date.now() / 1000);
}

const FALLBACK_USER_ID =
  typeof window !== 'undefined'
    ? (window.localStorage.getItem('craftink.user_id') ??
      (() => {
        const id = crypto.randomUUID();
        window.localStorage.setItem('craftink.user_id', id);
        return id;
      })())
    : 'server';

export const useAuthStore = create<AuthState>((set, get) => ({
  userId: FALLBACK_USER_ID,
  wsToken:
    typeof window !== 'undefined' ? window.localStorage.getItem('craftink.ws_token') ?? null : null,
  _pending: null,
  setWsToken: (token) => {
    if (typeof window !== 'undefined') {
      if (token) window.localStorage.setItem('craftink.ws_token', token);
      else window.localStorage.removeItem('craftink.ws_token');
    }
    set({ wsToken: token });
  },
  ensureWsToken: async (opts) => {
    const cached = get().wsToken;
    // Reuse cache only when it's still (best-effort) unexpired AND the
    // caller didn't force-refresh. ``wsTokenLooksFresh`` covers the common
    // "stale token in localStorage from a previous session" case; the
    // ``force`` flag covers "server rejected the previous token for a
    // reason we can't predict client-side (HMAC mismatch, revocation, etc.)".
    if (cached && !opts?.force && wsTokenLooksFresh(cached)) {
      return cached;
    }
    // Drop a known-stale token from the cache so the FAILED banner isn't
    // forever stuck on an expired credential.
    if (cached && !wsTokenLooksFresh(cached)) {
      get().setWsToken(null);
    }
    // Coalesce concurrent callers onto a single in-flight request.
    const existing = get()._pending;
    if (existing) return existing;
    const pending = (async () => {
      try {
        const res = await apiPost<{ token: string }>('/auth/ws-token', {});
        if (res?.token) {
          get().setWsToken(res.token);
          return res.token;
        }
        return null;
      } catch {
        return null;
      } finally {
        set({ _pending: null });
      }
    })();
    set({ _pending: pending });
    return pending;
  },
}));
