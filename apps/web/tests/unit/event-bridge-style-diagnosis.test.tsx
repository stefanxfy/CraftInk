/** @vitest-environment jsdom
 *
 *  Unit tests for the STYLE_DIAGNOSIS_COMPLETED branch in ``event_bridge``
 *  (added 2026-07-30 to close the WS gap on StyleEvolutionProposals).
 *
 *  The branch lives inside a closed-over `handleEvent` of `useTaskEvents`,
 *  so the test strategy is:
 *
 *    1. Mock ``openTaskStream`` to capture the ``handlers.onEvent`` callback
 *       on the first invocation (captured at test-time).
 *    2. Render ``useTaskEvents('task-1')`` inside a TestProvider that wraps
 *       a real ``QueryClient`` so we can spy on its ``invalidateQueries``.
 *    3. Wait for ``openTaskStream`` to be called (the WS handshake path),
 *       then directly invoke the captured ``onEvent`` with a fabricated
 *       ``STYLE_DIAGNOSIS_COMPLETED`` envelope.
 *    4. Assert which keys were invalidated.
 *
 *  Three cases:
 *
 *    - STYLE root cause: both ``['styles', <id>, 'evolution', 'proposals']``
 *      AND ``['styles', <id>, 'versions']`` MUST be invalidated. Without
 *      the second key the diff right-column shows blank because
 *      ``StyleEvolutionProposals`` looks up
 *      ``versions.find(v => v.id === p.proposed_version_id)``.
 *    - NON_STYLE / PARSE_FAILED: ``proposed_version_id`` is null so only the
 *      proposals key fires. The card renders without a diff / 采纳 button.
 *    - Drift guard: the prefix invalidated by the bridge must remain
 *      compatible with ``KEYS.styleProposals(...)`` so React Query actually
 *      re-fetches the cached proposals query. A typo here silently breaks
 *      the feature without ever being caught at runtime.
 *    - Negative: payload missing ``style_id`` MUST NOT trigger an
 *      invalidation (avoids infinite refetch storms on malformed frames).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, waitFor, cleanup } from '@testing-library/react';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';

import { KEYS } from '../../lib/api/hooks';
import { useTaskEvents } from '../../lib/websocket/event_bridge';
import { useAuthStore } from '../../stores/auth';
import type { TaskEventEnvelope } from '../../types';

// ---- Capture seam --------------------------------------------------------

// ``openTaskStream`` is captured by the bridge on the first connect. We
// keep the handlers in a hoist-scoped holder so the vi.mock factory below
// (which must run before any module that imports it) can mutate it.
const handlersHolder = vi.hoisted(() => {
  return {
    captured: null as null | {
      onEvent: (env: TaskEventEnvelope) => void;
      onConnected?: () => void;
      onDisconnected?: (reason?: string) => void;
      onError?: (code: string, message: string) => void;
    },
    callCount: 0,
  };
});

vi.mock('../../lib/websocket/client', () => ({
  openTaskStream: (
    _taskId: string,
    _token: string,
    handlers: {
      onEvent: (env: TaskEventEnvelope) => void;
      onConnected?: () => void;
      onDisconnected?: (reason?: string) => void;
      onError?: (code: string, message: string) => void;
    },
  ) => {
    handlersHolder.captured = handlers;
    handlersHolder.callCount += 1;
    return {
      close: vi.fn(),
      sendPing: vi.fn(),
    };
  },
}));

// antd's static ``message`` throws outside an App context — null it out so
// the test doesn't need the full antd App component hierarchy just to
// exercise the invalidation path.
vi.mock('antd', async () => {
  const actual = await vi.importActual<typeof import('antd')>('antd');
  return {
    ...actual,
    message: {
      info: vi.fn(),
      success: vi.fn(),
      warning: vi.fn(),
      error: vi.fn(),
    },
  };
});

// ---- Test harness --------------------------------------------------------

function Probe({ taskId }: { taskId: string }) {
  useTaskEvents(taskId);
  return null;
}

function renderWithClient(qc: QueryClient) {
  return render(
    <QueryClientProvider client={qc}>
      <ConfigProvider locale={zhCN}>
        <AntApp>
          <Probe taskId="task-1" />
        </AntApp>
      </ConfigProvider>
    </QueryClientProvider>,
  );
}

function makeEnvelope(
  type: string,
  payload: Record<string, unknown>,
  extra: Partial<TaskEventEnvelope> = {},
): TaskEventEnvelope {
  return {
    event_id: `evt-${Math.random().toString(36).slice(2)}`,
    task_id: 'task-1',
    run_id: null,
    sequence: 1,
    occurred_at: '2026-07-30T12:00:00Z',
    type,
    payload,
    ...extra,
  };
}

// ---- The tests -----------------------------------------------------------

describe('event_bridge — STYLE_DIAGNOSIS_COMPLETED branch', () => {
  beforeEach(() => {
    handlersHolder.captured = null;
    handlersHolder.callCount = 0;
    // Seed a wsToken so the bridge doesn't try to ``ensureWsToken`` →
    // ``apiPost('/auth/ws-token')`` (un-mocked; the test cares about the
    // invalidation branch, not the auth round-trip).
    useAuthStore.setState({ wsToken: 'test-token', _pending: null });
  });
  afterEach(() => {
    cleanup();
  });

  it('STYLE root cause: invalidates BOTH proposals and versions keys', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('STYLE_DIAGNOSIS_COMPLETED', {
        style_id: 'style-A',
        proposal_id: 'prop-1',
        root_cause: 'STYLE',
        proposed_version_id: 'v-new',
        status: 'PENDING',
        triggered_by_version_id: 'v-old',
      }),
    );

    const calledKeys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(calledKeys).toContainEqual(['styles', 'style-A', 'evolution', 'proposals']);
    expect(calledKeys).toContainEqual(['styles', 'style-A', 'versions']);
    // The list/detail keys are also invalidated by the bridge's catch-all
    // (`['tasks']` + `['tasks', taskId]`); assert that those still fire so
    // we don't regress the existing refresh.
    expect(calledKeys).toContainEqual(['tasks']);
    expect(calledKeys).toContainEqual(['tasks', 'task-1']);
  });

  it('NON_STYLE root cause: invalidates only proposals (no proposed_version_id → no versions key)', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('STYLE_DIAGNOSIS_COMPLETED', {
        style_id: 'style-B',
        proposal_id: 'prop-2',
        root_cause: 'NON_STYLE',
        proposed_version_id: null,
        status: 'PENDING',
        triggered_by_version_id: 'v-x',
      }),
    );

    const calledKeys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(calledKeys).toContainEqual(['styles', 'style-B', 'evolution', 'proposals']);
    expect(calledKeys).not.toContainEqual(['styles', 'style-B', 'versions']);
  });

  it('drift guard: invalidated proposals key prefix MUST match KEYS.styleProposals', async () => {
    // If a future refactor renames the proposal key in hooks.ts but misses
    // event_bridge.ts, this test catches it before runtime does. Cheap
    // insurance against "card still empty after diagnose" coming back.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('STYLE_DIAGNOSIS_COMPLETED', {
        style_id: 'style-C',
        proposal_id: 'p',
        root_cause: 'STYLE',
        proposed_version_id: 'vp',
        status: 'PENDING',
        triggered_by_version_id: 'vt',
      }),
    );

    const proposalsKey = KEYS.styleProposals('style-C', { status: 'PENDING' });
    const bridgeInvocations = invalidateSpy.mock.calls
      .map((c) => c[0]?.queryKey)
      .filter((k): k is readonly unknown[] => Array.isArray(k));
    const bridgeHit = bridgeInvocations.find(
      (k) =>
        k[0] === 'styles' &&
        k[1] === 'style-C' &&
        k[2] === 'evolution' &&
        k[3] === 'proposals',
    );
    expect(bridgeHit).toBeDefined();
    // The bridge invalidates by PREFIX; React Query treats any key with
    // this prefix as the same logical query. We assert deep equality on the
    // truncated bridge key (4 elements) so a future widening of
    // ``KEYS.styleProposals``'s tail does not silently invalidate too
    // little.
    expect(bridgeHit!.slice(0, 4)).toEqual(proposalsKey.slice(0, 4));
    // Versions key must also match the hook's prefix (so StyleEvolutionProposals
    // can read the freshly-created AI candidate).
    expect(bridgeInvocations).toContainEqual(['styles', 'style-C', 'versions']);
  });

  it('no invalidate when payload.style_id is missing (do not crash on malformed frame)', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('STYLE_DIAGNOSIS_COMPLETED', {
        proposal_id: 'lonely',
        root_cause: 'STYLE',
        proposed_version_id: 'vp',
        status: 'PENDING',
        triggered_by_version_id: 'vt',
      }),
    );

    const bridgeKeysOnly = invalidateSpy.mock.calls
      .map((c) => c[0]?.queryKey)
      .filter((k) => Array.isArray(k) && k[0] === 'styles');
    expect(bridgeKeysOnly).toEqual([]);
    // Catch-all task keys still fire (they're outside the if-block, so the
    // common task-list refresh path is unaffected by the new branch).
    const taskKeys = invalidateSpy.mock.calls
      .map((c) => c[0]?.queryKey)
      .filter((k) => Array.isArray(k) && k[0] === 'tasks');
    expect(taskKeys.length).toBeGreaterThan(0);
  });
});
