/** @vitest-environment jsdom
 *
 *  Unit tests for the synthetic REVIEWED node in ``StageTimeline``.
 *
 *  Mocks the hooks layer so ``useRunStages`` returns a REVIEW stage followed
 *  by the synthetic REVIEWED stage (as the backend ``list_run_stages``
 *  route now does once a human review lands), and asserts the timeline
 *  renders the 「已审核」 node with the right 通过 / 打回 chip + score.
 *  Three-dimension breakdown + comment live inside the antd Collapse panel
 *  (lazy-mounted); jsdom does not reliably expand antd Collapse, so those
 *  details are covered by the e2e / manual QA path in the plan — these
 *  tests pin the always-visible header presentation.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, cleanup } from '@testing-library/react';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import React from 'react';
import { describe, expect, it, vi, afterEach } from 'vitest';

import { StageTimeline } from '../../components/task/StageTimeline';
import type { StageDto, TaskRunSnapshot } from '../../types';

// Holder mutated per-test; vi.hoisted keeps it available to the mock factory.
const mockHolder = vi.hoisted(() => ({ stages: [] as StageDto[] }));

vi.mock('../../lib/api/hooks', () => ({
  useRunStages: () => ({ data: mockHolder.stages, isLoading: false }),
  useParagraphs: () => ({ data: [], isLoading: false }),
  // StageTimeline also calls useTaskDetail (style resolve, AC-14) and the
  // streaming-paragraphs / diagnose hooks. Return safe defaults so the
  // tree renders without a real API — these were missing pre-existing
  // test debt that surfaced once useTaskDetail landed at the top of the
  // component (every test crashed before reaching its assertion).
  useStreamingParagraphs: () => ({ data: [], isLoading: false }),
  useTaskDetail: () => ({ data: undefined }),
  useDiagnoseStyle: () => ({ mutateAsync: vi.fn(async () => {}), isPending: false }),
}));

function renderWithProviders(ui: React.ReactNode) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <ConfigProvider locale={zhCN}>
        <AntApp>{ui}</AntApp>
      </ConfigProvider>
    </QueryClientProvider>,
  );
}

const RUN: TaskRunSnapshot = {
  id: 'run-1',
  run_index: 1,
  status: 'COMPLETED',
  started_at: null,
  finished_at: null,
};

function makeStage(partial: Partial<StageDto>): StageDto {
  return {
    id: partial.id ?? 'stage-x',
    run_id: 'run-1',
    task_id: 'task-1',
    stage_key: partial.stage_key ?? 'X',
    stage_type: partial.stage_type ?? 'REVIEW',
    status: partial.status ?? 'COMPLETED',
    round_index: null,
    reasoning_content: null,
    result_summary: partial.result_summary ?? {},
    article_version_id: partial.article_version_id ?? null,
    reflection_round_id: null,
    started_at: null,
    finished_at: partial.finished_at ?? null,
    elapsed_ms: partial.elapsed_ms ?? null,
    prompt_tokens: partial.prompt_tokens ?? null,
    completion_tokens: partial.completion_tokens ?? null,
    total_tokens: partial.total_tokens ?? null,
    cached_tokens: partial.cached_tokens ?? null,
    created_at: null,
  };
}

describe('StageTimeline — REVIEWED node', () => {
  afterEach(() => {
    cleanup();
  });

  it('renders 已审核 + 通过 chip + 人工评分 on an approving review', () => {
    mockHolder.stages = [
      makeStage({
        id: 's-review',
        stage_key: 'REVIEW',
        stage_type: 'REVIEW',
        article_version_id: 'v1',
        result_summary: { article_version_id: 'v1' },
      }),
      makeStage({
        id: 's-reviewed',
        stage_key: 'REVIEWED',
        stage_type: 'REVIEWED',
        finished_at: '2026-07-25T10:00:00Z',
        result_summary: {
          decision: 'APPROVE',
          score: 92,
          rating_detail: { factuality: 90, style_match: 88, readability: 91 },
          comment: '结构清晰，论据充分。',
          rework_suggestion: null,
          reviewed_at: '2026-07-25T10:00:00Z',
        },
      }),
    ];
    const { getByText, queryByText } = renderWithProviders(
      <StageTimeline taskId="task-1" runs={[RUN]} />,
    );
    expect(getByText('已审核')).toBeTruthy();
    expect(getByText('通过')).toBeTruthy();
    expect(getByText('人工评分 92/100')).toBeTruthy();
    // A rework chip must not appear on an approve.
    expect(queryByText('打回')).toBeNull();
  });

  it('renders 打回 chip + score on a rework review', () => {
    mockHolder.stages = [
      makeStage({ id: 's-review', stage_key: 'REVIEW', stage_type: 'REVIEW' }),
      makeStage({
        id: 's-reviewed',
        stage_key: 'REVIEWED',
        stage_type: 'REVIEWED',
        result_summary: {
          decision: 'REQUEST_REWORK',
          score: 55,
          rating_detail: { factuality: 50, style_match: 60, readability: 55 },
          rework_suggestion: '第二段缺少事实标注，请补充材料。',
          comment: '',
          reviewed_at: '2026-07-25T11:00:00Z',
        },
      }),
    ];
    const { getByText, queryByText } = renderWithProviders(
      <StageTimeline taskId="task-1" runs={[RUN]} />,
    );
    expect(getByText('已审核')).toBeTruthy();
    expect(getByText('打回')).toBeTruthy();
    expect(getByText('人工评分 55/100')).toBeTruthy();
    expect(queryByText('通过')).toBeNull();
  });

  it('does not render 已审核 when no REVIEWED stage is present', () => {
    mockHolder.stages = [
      makeStage({
        id: 's-review',
        stage_key: 'REVIEW',
        stage_type: 'REVIEW',
        article_version_id: 'v1',
        result_summary: { article_version_id: 'v1' },
      }),
    ];
    const { queryByText } = renderWithProviders(
      <StageTimeline taskId="task-1" runs={[RUN]} />,
    );
    expect(queryByText('已审核')).toBeNull();
  });

  it('renders 合计 tokens chip on a stage carrying token usage', () => {
    mockHolder.stages = [
      makeStage({
        id: 's-draft',
        stage_key: 'DRAFT',
        stage_type: 'DRAFT',
        status: 'COMPLETED',
        elapsed_ms: 12300,
        prompt_tokens: 1234,
        completion_tokens: 821,
        total_tokens: 2055,
        cached_tokens: 617,
      }),
    ];
    const { getByText } = renderWithProviders(
      <StageTimeline taskId="task-1" runs={[RUN]} />,
    );
    // 合计 chip is always rendered when total_tokens > 0 (the Tooltip title
    // with 输入/输出/缓存/缓存率 only appears on hover, which jsdom skips).
    expect(getByText(/合计 2,055 tokens/)).toBeTruthy();
  });
});
