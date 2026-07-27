/** @vitest-environment jsdom
 *
 *  Auth store — stale-token refresh regression suite.
 *
 *  Background (2026-07-20):  the live ``/ws/tasks/{id}`` socket was stuck
 *  in a 1/5 reconnect loop because ``ensureWsToken`` returned the cached
 *  ``craftink.ws_token`` from ``localStorage`` even after its 5-minute
 *  TTL had elapsed. The server (correctly) closed the socket with
 *  ``WS_TOKEN_EXPIRED`` immediately after accepting; the reconnect
 *  handler re-used the same captured stale token and the loop never
 *  recovered.
 *
 *  These tests pin down the three rules the fix relies on:
 *
 *  1.  A cached token whose ``expires`` segment is in the past is treated
 *      as missing: ``ensureWsToken`` falls through to a fresh fetch.
 *  2.  ``ensureWsToken({ force: true })`` bypasses the cache unconditionally
 *      so the WS reconnect path can refresh after a server-side rejection.
 *  3.  A still-valid cached token short-circuits the fetch (no surprise
 *      round-trip on the happy path).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiPost } from '../../lib/api/client';
import { useAuthStore } from '../../stores/auth';

vi.mock('../../lib/api/client', () => ({
  apiPost: vi.fn(),
}));

const apiPostMock = vi.mocked(apiPost);

/** Build a synthetic ``WsToken``-shaped string with controllable expiry.
 *  Mirrors ``WsToken.encode()`` in ``auth_token.py`` — we never verify the
 *  digest client-side so the value can be anything 64 hex chars long. */
function makeToken(expiresAt: number, nonce = 'a'.repeat(16)): string {
  const head = JSON.stringify({ scopes: ['tasks:read'], user_id: 'u' });
  const digest = 'f'.repeat(64);
  return `${head}.${expiresAt}.${nonce}.${digest}`;
}

describe('useAuthStore.ensureWsToken', () => {
  const NOW_SEC = 1_780_000_000;

  beforeEach(() => {
    apiPostMock.mockReset();
    // Reset between tests. We MUST keep ``replace=false`` here so the
    // actions ( ``setWsToken`` / ``ensureWsToken`` ) survive — wiping them
    // would make every assertion fail with "is not a function".
    useAuthStore.setState({ wsToken: null, _pending: null });
    window.localStorage.clear();
    vi.useFakeTimers();
    vi.setSystemTime(NOW_SEC * 1000);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('treats an expired cached token as missing and falls through to a fetch', async () => {
    const expired = makeToken(NOW_SEC - 60);
    useAuthStore.getState().setWsToken(expired);

    const fresh = makeToken(NOW_SEC + 300);
    apiPostMock.mockResolvedValueOnce({ token: fresh });

    const result = await useAuthStore.getState().ensureWsToken();

    expect(result).toBe(fresh);
    // The expired token must be cleared from the store so the FAILED
    // banner isn't pinned to a known-stale credential.
    expect(useAuthStore.getState().wsToken).toBe(fresh);
    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(apiPostMock).toHaveBeenCalledWith('/auth/ws-token', {});
  });

  it('refreshes on { force: true } even when the cached token looks fresh', async () => {
    const fresh = makeToken(NOW_SEC + 600);
    useAuthStore.getState().setWsToken(fresh);

    const reissued = makeToken(NOW_SEC + 600, 'b'.repeat(16));
    apiPostMock.mockResolvedValueOnce({ token: reissued });

    const result = await useAuthStore.getState().ensureWsToken({ force: true });

    expect(result).toBe(reissued);
    expect(apiPostMock).toHaveBeenCalledTimes(1);
  });

  it('reuses a still-valid cached token without a network round-trip', async () => {
    const fresh = makeToken(NOW_SEC + 600);
    useAuthStore.getState().setWsToken(fresh);

    const result = await useAuthStore.getState().ensureWsToken();

    expect(result).toBe(fresh);
    expect(apiPostMock).not.toHaveBeenCalled();
  });

  it('treats malformed tokens (wrong segment count) as expired', async () => {
    useAuthStore.getState().setWsToken('not-a-real-token');

    const fresh = makeToken(NOW_SEC + 300);
    apiPostMock.mockResolvedValueOnce({ token: fresh });

    const result = await useAuthStore.getState().ensureWsToken();

    expect(result).toBe(fresh);
    expect(apiPostMock).toHaveBeenCalledTimes(1);
  });

  it('coalesces concurrent callers onto a single in-flight fetch', async () => {
    const fresh = makeToken(NOW_SEC + 300);
    let resolveFetch!: (v: { token: string }) => void;
    apiPostMock.mockReturnValueOnce(
      new Promise<{ token: string }>((resolve) => {
        resolveFetch = resolve;
      }),
    );

    const p1 = useAuthStore.getState().ensureWsToken();
    const p2 = useAuthStore.getState().ensureWsToken();
    const p3 = useAuthStore.getState().ensureWsToken({ force: true });

    resolveFetch({ token: fresh });
    await Promise.all([p1, p2, p3]);

    // ``p1`` and ``p2`` share the cache-miss path; ``p3`` opts into
    // refresh. The store deduplicates by ignoring the third call's
    // in-flight promise because it's still active.
    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(await p3).toBe(fresh);
  });

  it('returns null (not throws) when the issuance endpoint is unreachable', async () => {
    useAuthStore.getState().setWsToken(makeToken(NOW_SEC - 60));
    apiPostMock.mockRejectedValueOnce(new Error('network down'));

    const result = await useAuthStore.getState().ensureWsToken();

    expect(result).toBeNull();
    // Cache must remain null so the next call retries — a preserved
    // expired token would re-trigger the WS reconnect loop on the next
    // socket open.
    expect(useAuthStore.getState().wsToken).toBeNull();
  });
});
