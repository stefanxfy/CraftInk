/** @vitest-environment jsdom
 *
 * Unit tests for PublishPanel (2026-08-01 三阶段流水线重构).
 *
 * Cases:
 *  - Bug 1: taskStatus !== 'COMPLETED' → panel returns null (无 Card, 无提示文字)
 *  - 三阶段按钮 disabled 联动: preprocess PENDING → render 按钮 disabled;
 *    render PENDING → publish 按钮 disabled
 *  - preprocess SUCCESS + render PENDING → publish 按钮仍 disabled
 *  - 三阶段 SUCCESS → 所有按钮 enabled (除 publish 完成后禁用)
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PublishPanel } from '../../components/publish/PublishPanel';
import type { PublishJobDto } from '../../lib/api/hooks';

// ---- Mock all publish hooks (API surface) ---------------------------------

const mocks = vi.hoisted(() => {
  return {
    jobsData: [] as PublishJobDto[] | undefined,
    jobData: null as PublishJobDto | null | undefined,
    themesData: [{ id: 'moyu-green', display_name: '默认', accent: '#888' }],
    preprocessMut: { mutate: vi.fn(), isPending: false },
    renderMut: { mutate: vi.fn(), isPending: false },
    rerenderMut: { mutate: vi.fn(), isPending: false },
    beautifyMut: { mutate: vi.fn(), isPending: false },
    confirmMut: { mutate: vi.fn(), isPending: false },
    oneClickMut: { mutate: vi.fn(), isPending: false },
  };
});

vi.mock('../../lib/api/hooks', async () => {
  const actual = await vi.importActual<typeof import('../../lib/api/hooks')>(
    '../../lib/api/hooks',
  );
  return {
    ...actual,
    usePublishJobs: () => ({ data: mocks.jobsData, isLoading: false }),
    usePublishJob: () => ({ data: mocks.jobData, isLoading: false }),
    usePublishThemes: () => ({ data: mocks.themesData, isLoading: false }),
    usePublishPreprocess: () => mocks.preprocessMut,
    usePublishRender: () => mocks.renderMut,
    usePublishRerender: () => mocks.rerenderMut,
    usePublishBeautify: () => mocks.beautifyMut,
    usePublishConfirm: () => mocks.confirmMut,
    usePublishOneClick: () => mocks.oneClickMut,
  };
});

// antd static ``message`` outside App context — silence.
vi.mock('antd', async () => {
  const actual = await vi.importActual<typeof import('antd')>('antd');
  return {
    ...actual,
    message: { info: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn() },
  };
});

type TaskStatusProbe = 'DRAFT' | 'QUEUED' | 'RUNNING' | 'REFLECTING' | 'WAITING_REVIEW' | 'REWORKING' | 'COMPLETED' | 'FAILED' | 'CANCELLED';

function renderPanel(taskStatus: TaskStatusProbe) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ConfigProvider locale={zhCN}>
        <AntApp>
          <PublishPanel taskId="task-1" versionId="ver-1" taskStatus={taskStatus} />
        </AntApp>
      </ConfigProvider>
    </QueryClientProvider>,
  );
}

function makeJob(overrides: Partial<PublishJobDto>): PublishJobDto {
  return {
    id: 'job-1',
    article_version_id: 'ver-1',
    task_id: 'task-1',
    platform: 'wechat',
    theme_id: 'moyu-green',
    status: 'PENDING',
    preview_html: null,
    media_id: null,
    error_code: null,
    error_message: null,
    created_at: '2026-08-01T00:00:00Z',
    preprocess_status: 'PENDING',
    preprocess_started_at: null,
    preprocess_finished_at: null,
    preprocess_images_count: 0,
    preprocess_images_failed: 0,
    preprocess_errors: [],
    preprocess_output_dir: null,
    preprocess_error_code: null,
    preprocess_error_message: null,
    render_status: 'PENDING',
    render_started_at: null,
    render_finished_at: null,
    render_error_code: null,
    render_error_message: null,
    publish_status: 'PENDING',
    publish_started_at: null,
    publish_finished_at: null,
    publish_error_code: null,
    publish_error_message: null,
    ...overrides,
  };
}

describe('PublishPanel — 三阶段 UI', () => {
  beforeEach(() => {
    mocks.jobsData = [];
    mocks.jobData = null;
    mocks.preprocessMut = { mutate: vi.fn(), isPending: false };
    mocks.renderMut = { mutate: vi.fn(), isPending: false };
    mocks.confirmMut = { mutate: vi.fn(), isPending: false };
    mocks.oneClickMut = { mutate: vi.fn(), isPending: false };
  });
  afterEach(() => cleanup());

  it('Bug 1: taskStatus !== COMPLETED → 整个 PublishPanel 不渲染 (return null)', () => {
    const { container } = renderPanel('REWORKING');
    expect(container.querySelector('.ant-card')).toBeNull();
    // 没有 "审核通过后可发布" 文字
    expect(screen.queryByText(/审核通过后可发布到平台/)).toBeNull();
  });

  it('Bug 1: DRAFT 同样不渲染', () => {
    const { container } = renderPanel('WAITING_REVIEW');
    expect(container.querySelector('.ant-card')).toBeNull();
  });

  it('taskStatus === COMPLETED + 无 job → 显示三阶段面板 + 空态提示', () => {
    const { container } = renderPanel('COMPLETED');
    // 标题存在
    expect(screen.getByText('发布')).toBeTruthy();
    // 一键发布按钮
    expect(screen.getByText(/一键发布.*预处理.*排版/)).toBeTruthy();
    // 阶段 Card 标题
    expect(screen.getByText('① 预处理 (mermaid → 图片)')).toBeTruthy();
    expect(screen.getByText('② 主题排版')).toBeTruthy();
    expect(screen.getByText('③ 发布到平台')).toBeTruthy();
    // 空态提示
    expect(container.textContent).toContain('尚未创建发布任务');
  });

  it('preprocess PENDING + render PENDING → render 按钮 disabled', () => {
    mocks.jobsData = [makeJob({ preprocess_status: 'PENDING', render_status: 'PENDING' })];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    const renderBtn = screen.getByRole('button', { name: '执行主题排版' });
    expect((renderBtn as HTMLButtonElement).disabled).toBe(true);
  });

  it('preprocess SUCCESS + render PENDING → render 按钮 enabled, publish 按钮 disabled', () => {
    mocks.jobsData = [
      makeJob({
        preprocess_status: 'SUCCESS',
        render_status: 'PENDING',
        preprocess_images_count: 3,
        preprocess_output_dir: '/tmp/imgs',
      }),
    ];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    const renderBtn = screen.getByRole('button', { name: '执行主题排版' });
    expect((renderBtn as HTMLButtonElement).disabled).toBe(false);
    const publishBtn = screen.getByRole('button', { name: '发布到微信公众号' });
    expect((publishBtn as HTMLButtonElement).disabled).toBe(true);
  });

  it('preprocess SUCCESS + render SUCCESS + publish PENDING → publish 按钮 enabled', () => {
    mocks.jobsData = [
      makeJob({
        preprocess_status: 'SUCCESS',
        render_status: 'SUCCESS',
        publish_status: 'PENDING',
        preview_html: '<p>hi</p>',
      }),
    ];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    const publishBtn = screen.getByRole('button', { name: '发布到微信公众号' });
    expect((publishBtn as HTMLButtonElement).disabled).toBe(false);
  });

  it('publish SUCCESS → publish 按钮变 "已发布" 且 disabled', () => {
    mocks.jobsData = [
      makeJob({
        preprocess_status: 'SUCCESS',
        render_status: 'SUCCESS',
        publish_status: 'SUCCESS',
        status: 'PUBLISHED',
        media_id: 'wechat-abc-123',
      }),
    ];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    const publishBtn = screen.getByRole('button', { name: '已发布' });
    expect((publishBtn as HTMLButtonElement).disabled).toBe(true);
    // media_id 摘要
    expect(screen.getByText(/wechat-abc-123/)).toBeTruthy();
  });

  it('publish SUCCESS → 显示 "重新发布" 按钮, 点击调 confirm 重新推送', () => {
    mocks.jobsData = [
      makeJob({
        preprocess_status: 'SUCCESS',
        render_status: 'SUCCESS',
        publish_status: 'SUCCESS',
        status: 'PUBLISHED',
        media_id: 'wechat-abc-123',
      }),
    ];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    const republishBtn = screen.getByRole('button', { name: '重新发布' });
    expect((republishBtn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(republishBtn);
    expect(mocks.confirmMut.mutate).toHaveBeenCalledWith(
      'job-1',
      expect.objectContaining({ onError: expect.any(Function) }),
    );
  });

  it('preprocess RUNNING → 阶段① 按钮 disabled + 显示 "正在转换 mermaid 块…"', () => {
    mocks.jobsData = [makeJob({ preprocess_status: 'RUNNING' })];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    const preprocessBtn = screen.getByRole('button', { name: /执行预处理|重新预处理/ });
    expect((preprocessBtn as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/正在转换 mermaid 块/)).toBeTruthy();
  });

  it('preprocess FAILED → 阶段① 卡片显示 "预处理失败" Alert + 错误信息', () => {
    mocks.jobsData = [
      makeJob({
        preprocess_status: 'FAILED',
        preprocess_error_message: 'mmdc not found',
      }),
    ];
    mocks.jobData = mocks.jobsData[0];
    renderPanel('COMPLETED');

    expect(screen.getByText(/预处理失败: mmdc not found/)).toBeTruthy();
  });
});