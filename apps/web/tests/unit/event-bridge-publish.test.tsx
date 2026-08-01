/** @vitest-environment jsdom
 *
 * Unit tests for the PUBLISH_* branch in ``event_bridge`` (2026-08-01 三阶段流水线).
 *
 * The branch lives inside a closed-over `handleEvent` of `useTaskEvents`,
 * so the test strategy mirrors event-bridge-style-diagnosis.test.tsx:
 *
 *   1. Mock ``openTaskStream`` to capture handlers.onEvent
 *   2. Render ``useTaskEvents`` with a real QueryClient
 *   3. Fire the captured onEvent with a fabricated PUBLISH_* envelope
 *   4. Assert which keys were invalidated
 *
 * Cases (closes three bugs surfaced in 2026-08-01 refactor):
 *   - PUBLISH_PREPROCESS_DONE MUST invalidate both single-job key
 *     ``['publish','jobs',<jobId>]`` AND the list key
 *     ``['tasks',<taskId>,'article-versions',<versionId>,'publish','jobs']``.
 *     Before the fix, the list endpoint was only invalidated by mutations,
 *     leaving the panel stale after a WS-driven transition.
 *   - Drift guard: the invalidation key MUST match ``KEYS.publishJobs(...)``
 *     so React Query actually refetches. A typo here would silently break
 *     the panel.
 *   - Missing ``article_version_id`` in payload → single-job invalidation
 *     still fires; list invalidation is skipped (avoids empty refetch).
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
    return { close: vi.fn(), sendPing: vi.fn() };
  },
}));

vi.mock('antd', async () => {
  const actual = await vi.importActual<typeof import('antd')>('antd');
  return {
    ...actual,
    message: { info: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn() },
  };
});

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
    occurred_at: '2026-08-01T12:00:00Z',
    type,
    payload,
    ...extra,
  };
}

describe('event_bridge — PUBLISH_* branches (三阶段流水线)', () => {
  beforeEach(() => {
    handlersHolder.captured = null;
    handlersHolder.callCount = 0;
    useAuthStore.setState({ wsToken: 'test-token', _pending: null });
  });
  afterEach(() => cleanup());

  it('PUBLISH_PREPROCESS_DONE: invalidates BOTH single-job and list keys', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_PREPROCESS_DONE', {
        status: 'SUCCESS',
        images_count: 3,
        images_failed: 0,
        output_dir: '/tmp/imgs',
        article_version_id: 'ver-1',
        publish_job_id: 'job-1',
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    expect(keys).toContainEqual([
      'tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs',
    ]);
  });

  it('PUBLISH_RENDERED: same dual-invalidation', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_RENDERED', {
        status: 'SUCCESS',
        theme_id: 'moyu-green',
        article_version_id: 'ver-1',
        publish_job_id: 'job-1',
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    expect(keys).toContainEqual([
      'tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs',
    ]);
  });

  it('PUBLISH_DONE: same dual-invalidation', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_DONE', {
        status: 'PUBLISHED',
        media_id: 'wechat-abc',
        article_version_id: 'ver-1',
        publish_job_id: 'job-1',
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    expect(keys).toContainEqual([
      'tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs',
    ]);
  });

  it('PUBLISH_FAILED: same dual-invalidation', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_FAILED', {
        status: 'FAILED',
        error: 'wechat api 500',
        article_version_id: 'ver-1',
        publish_job_id: 'job-1',
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    expect(keys).toContainEqual([
      'tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs',
    ]);
  });

  it('PUBLISH_PREPROCESS_STARTED: same dual-invalidation', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_PREPROCESS_STARTED', {
        status: 'RUNNING',
        article_version_id: 'ver-1',
        publish_job_id: 'job-1',
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    expect(keys).toContainEqual([
      'tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs',
    ]);
  });

  it('PUBLISH_PREPROCESS_FAILED: same dual-invalidation', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_PREPROCESS_FAILED', {
        status: 'FAILED',
        error: 'mermaid render error',
        article_version_id: 'ver-1',
        publish_job_id: 'job-1',
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    expect(keys).toContainEqual([
      'tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs',
    ]);
  });

  it('missing article_version_id in payload: only single-job invalidated', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      // 老 backend payload 可能没有 article_version_id (pre-2026-08-01 events)
      makeEnvelope('PUBLISH_DONE', {
        status: 'PUBLISHED',
        media_id: 'wechat-abc',
        publish_job_id: 'job-1',
        // article_version_id 缺失
      }),
    );

    const keys = invalidateSpy.mock.calls.map((c) => c[0]?.queryKey);
    // 单 job 仍然 invalidate
    expect(keys).toContainEqual(['publish', 'jobs', 'job-1']);
    // 列表 endpoint 不 invalidate (避免在没 version_id 时瞎打)
    const listKey = ['tasks', 'task-1', 'article-versions', 'ver-1', 'publish', 'jobs'];
    expect(keys).not.toContainEqual(listKey);
  });

  it('drift guard: invalidated list key prefix MUST match KEYS.publishJobs', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('PUBLISH_RENDERED', {
        status: 'SUCCESS',
        article_version_id: 'ver-drift',
        publish_job_id: 'job-drift',
      }),
    );

    const expected = KEYS.publishJobs('task-1', 'ver-drift');
    const listHits = invalidateSpy.mock.calls
      .map((c) => c[0]?.queryKey)
      .filter((k): k is readonly unknown[] =>
        Array.isArray(k) &&
        k[0] === 'tasks' &&
        k[1] === 'task-1' &&
        k[2] === 'article-versions' &&
        k[3] === 'ver-drift' &&
        k[4] === 'publish' &&
        k[5] === 'jobs',
      );
    expect(listHits).toHaveLength(1);
    expect(listHits[0]).toEqual(expected);
  });

  it('unrelated event (e.g. ARTICLE_BODY_EDITED): MUST NOT invalidate publish keys', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    renderWithClient(qc);

    await waitFor(() => expect(handlersHolder.captured).not.toBeNull());
    handlersHolder.captured!.onEvent(
      makeEnvelope('ARTICLE_BODY_EDITED', {
        article_version_id: 'ver-1',
        paragraph_id: 'p-1',
      }),
    );

    const publishKeys = invalidateSpy.mock.calls
      .map((c) => c[0]?.queryKey)
      .filter((k) => Array.isArray(k) && k[0] === 'publish');
    expect(publishKeys).toEqual([]);
  });
});