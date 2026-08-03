'use client';

/**
 * 发布面板 — 三阶段流水线 (2026-08-01 重构).
 *
 * 阶段:
 *   ① preprocess (mermaid→PNG, 产物: images_count/errors/output_dir)
 *   ② render     (主题渲染, 产物: preview_html)
 *   ③ publish    (推平台, 产物: media_id)
 *
 * 门控 (强依赖):
 *   - preprocess !SUCCESS → render 按钮 disabled, publish 按钮 disabled
 *   - render !SUCCESS     → publish 按钮 disabled
 *   - 任一阶段 RUNNING    → 该阶段按钮 disabled (其他阶段不受影响)
 *
 * 重新执行 (覆盖原产物):
 *   - 每阶段独立可重跑; 重跑 preprocess → domain 自动 reset render/publish
 *   - 重跑 render → domain 自动 reset publish
 *   - 主题切换 = rerender (只重 render, 不动 preprocess)
 *
 * 一键发布按钮 (顶部): 一键 preprocess → render (不发布, 用户后续手动确认).
 *
 * Bug 1 (2026-08-01 修复): 任务未审核通过时, 整个 PublishPanel 不渲染 (return null),
 * 不再显示"文章审核通过后可发布到平台"提示框.
 *
 * WS 路径: event_bridge 处理 PUBLISH_PREPROCESS_* / PUBLISH_RENDERED / PUBLISH_DONE /
 * PUBLISH_FAILED, 失效单 job + 列表 (KEYS.publishJobs).
 * 轮询兜底: 顶层 status === 'RUNNING' 时每 2s refetch.
 */
import {
  Alert,
  Badge,
  Button,
  Card,
  Collapse,
  Empty,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useEffect, useMemo, useState } from 'react';

import {
  usePublishBeautify,
  usePublishConfirm,
  usePublishJob,
  usePublishJobs,
  usePublishOneClick,
  usePublishPreprocess,
  usePublishRender,
  usePublishRerender,
  usePublishThemes,
  type PublishJobDto,
  type PublishJobStatus,
  type SubStageStatus,
} from '../../lib/api/hooks';
import type { TaskStatus } from '../../types';

const { Text } = Typography;

interface Props {
  taskId: string;
  versionId: string;
  taskStatus: TaskStatus;
}

const STAGE_LABEL: Record<SubStageStatus, { text: string; color: string }> = {
  PENDING: { text: '待执行', color: 'default' },
  RUNNING: { text: '执行中', color: 'processing' },
  SUCCESS: { text: '已完成', color: 'success' },
  FAILED: { text: '失败', color: 'error' },
};

const TOP_STATUS_LABEL: Record<PublishJobStatus, string> = {
  PENDING: '待启动',
  RUNNING: '进行中',
  RENDERING: '渲染中',
  AWAITING_CONFIRM: '待确认',
  PUBLISHING: '发布中',
  PUBLISHED: '已发布',
  FAILED: '失败',
};

function StageBadge({ status }: { status: SubStageStatus }) {
  const { text, color } = STAGE_LABEL[status];
  return <Badge status={color as 'success' | 'processing' | 'error' | 'default'} text={text} />;
}

export function PublishPanel({ taskId, versionId, taskStatus }: Props) {
  // ===== Hooks 必须在 early-return 之前调用 (Rules of Hooks) =====
  // Bug 1 修复 (2026-08-01): 未审核通过 → 整个面板不渲染。下面 hooks 仍
  // 会跑,只是末尾 return null。这正是 react-hooks/rules-of-hooks 的设计:
  // hook 调用顺序必须稳定,early-return 决定渲染输出,不决定 hook 顺序。
  const jobs = usePublishJobs(taskId, versionId);
  const themes = usePublishThemes();
  const preprocessMut = usePublishPreprocess();
  const renderMut = usePublishRender();
  const rerenderMut = usePublishRerender();
  const beautifyMut = usePublishBeautify();
  const confirmMut = usePublishConfirm();
  const oneClickMut = usePublishOneClick();

  const latestJob: PublishJobDto | undefined = (jobs.data ?? [])[0];
  // 顶层 status 不在终态时持续轮询。2026-08-01: 旧逻辑只看 RUNNING/
  // RENDERING, 但 publish 失败时 status 立刻变 FAILED, 轮询停, 而 WS
  // 又因为 celery worker ``Event loop is closed`` 推不出 Redis, 前端
  // 永远卡在老 RUNNING snapshot → 加载图标一直转。放宽到只要不是终态
  // (PUBLISHED / FAILED) 就 2s refetch 兜底; 终态后轮询自动停。
  const jobQuery = usePublishJob(latestJob?.id, {
    refetchInterval:
      latestJob && latestJob.status !== 'PUBLISHED' && latestJob.status !== 'FAILED'
        ? 2000
        : false,
  });
  const job: PublishJobDto | undefined = jobQuery.data ?? latestJob;

  const [themeId, setThemeId] = useState('moyu-green');
  const [enableThinking, setEnableThinking] = useState(false);

  // ===== 派生阶段状态 =====
  const ppStatus: SubStageStatus = job?.preprocess_status ?? 'PENDING';
  const rdStatus: SubStageStatus = job?.render_status ?? 'PENDING';
  const pbStatus: SubStageStatus = job?.publish_status ?? 'PENDING';
  const preprocessOk = ppStatus === 'SUCCESS';
  const renderOk = rdStatus === 'SUCCESS';

  const anyRunning =
    ppStatus === 'RUNNING' || rdStatus === 'RUNNING' || pbStatus === 'RUNNING';

  // ===== 预览消毒 (动态 import 避免 SSR dompurify window 问题) =====
  const [safeHtml, setSafeHtml] = useState('');
  useEffect(() => {
    const html = job?.preview_html;
    if (!html) {
      setSafeHtml('');
      return;
    }
    let cancelled = false;
    import('dompurify')
      .then(({ default: DOMPurify }) => {
        if (!cancelled) setSafeHtml(DOMPurify.sanitize(html, { ADD_ATTR: ['style', 'leaf'] }));
      })
      .catch(() => {
        if (!cancelled) setSafeHtml(html);
      });
    return () => {
      cancelled = true;
    };
  }, [job?.preview_html]);

  // ===== 操作处理 =====
  const runPreprocess = () => {
    preprocessMut.mutate(
      { taskId, versionId, themeId },
      {
        onError: (e: unknown) =>
          message.error(e instanceof Error ? e.message : '启动预处理失败'),
      },
    );
  };
  const runRender = (tid?: string) => {
    const useTheme = tid ?? job?.theme_id ?? themeId;
    renderMut.mutate(
      { taskId, versionId, themeId: useTheme },
      {
        onError: (e: unknown) =>
          message.error(e instanceof Error ? e.message : '启动主题排版失败'),
      },
    );
  };
  const runOneClick = () => {
    if (!latestJob) {
      message.warning('暂无 PublishJob, 请刷新页面');
      return;
    }
    oneClickMut.mutate(
      { jobId: latestJob.id, themeId },
      {
        onError: (e: unknown) =>
          message.error(e instanceof Error ? e.message : '一键发布失败'),
      },
    );
  };
  const runConfirm = () => {
    if (!job) return;
    confirmMut.mutate(job.id, {
      onError: (e: unknown) =>
        message.error(e instanceof Error ? e.message : '发布失败'),
    });
  };

  // ===== 顶层状态卡 (显示整体 + 一键按钮) =====
  const topStatusBadge = useMemo(() => {
    if (!job) {
      return <Tag color="default">尚未执行</Tag>;
    }
    return (
      <Tag color={job.status === 'PUBLISHED' ? 'success' : job.status === 'FAILED' ? 'error' : 'blue'}>
        {TOP_STATUS_LABEL[job.status] ?? job.status}
      </Tag>
    );
  }, [job]);

  // ===== Bug 1 修复 (2026-08-01): 未审核通过 → 整个面板不渲染 =====
  // hooks 全部已在上面调用,early-return 放在 useMemo 之后保持 Rules of Hooks。
  if (taskStatus !== 'COMPLETED') {
    return null;
  }

  const header = (
    <Space>
      <span style={{ fontWeight: 600 }}>发布</span>
      {topStatusBadge}
      {anyRunning && <Spin size="small" />}
    </Space>
  );

  return (
    <Card title={header} size="small" style={{ marginTop: 16 }}>
      <Space direction="vertical" style={{ width: '100%' }} size={16}>
        {/* ===== 顶部: 一键发布 + 主题选择 ===== */}
        <Space wrap>
          <Text type="secondary">主题：</Text>
          <Select
            value={themeId}
            onChange={setThemeId}
            style={{ width: 160 }}
            options={(themes.data ?? []).map((t) => ({ value: t.id, label: t.display_name }))}
          />
          <Tooltip title="一键执行预处理 + 主题排版 (不直接发布)。完成后可查看预览, 再决定是否发布到平台。">
            <Button
              type="primary"
              loading={oneClickMut.isPending}
              disabled={anyRunning}
              onClick={runOneClick}
            >
              一键发布 (预处理 + 排版)
            </Button>
          </Tooltip>
        </Space>

        {/* ===== 阶段一: 预处理 ===== */}
        <Card type="inner" size="small" title="① 预处理 (mermaid → 图片)">
          <Space direction="vertical" style={{ width: '100%' }} size={8}>
            <Space>
              <StageBadge status={ppStatus} />
              {job?.preprocess_finished_at && ppStatus === 'SUCCESS' && (
                <Text type="secondary" style={{ fontSize: 12 }}>
                  完成时间 {new Date(job.preprocess_finished_at).toLocaleString('zh-CN')}
                </Text>
              )}
            </Space>
            {ppStatus === 'SUCCESS' && job && (
              <Space direction="vertical" size={4} style={{ width: '100%' }}>
                <Text>
                  转 {job.preprocess_images_count} 张图
                  {job.preprocess_images_failed > 0 && (
                    <Text type="danger">
                      ，失败 {job.preprocess_images_failed} 张
                    </Text>
                  )}
                </Text>
                {job.preprocess_output_dir && (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    产物目录：{job.preprocess_output_dir}
                  </Text>
                )}
                {job.preprocess_errors.length > 0 && (
                  <Collapse
                    ghost
                    items={[
                      {
                        key: 'errs',
                        label: `失败原因 (${job.preprocess_errors.length})`,
                        children: (
                          <pre style={{ fontSize: 12, margin: 0 }}>
                            {JSON.stringify(job.preprocess_errors, null, 2)}
                          </pre>
                        ),
                      },
                    ]}
                  />
                )}
              </Space>
            )}
            {ppStatus === 'FAILED' && job?.preprocess_error_message && (
              <Alert
                type="error"
                showIcon
                message={`预处理失败: ${job.preprocess_error_message}`}
              />
            )}
            <Space>
              <Button
                loading={preprocessMut.isPending}
                disabled={ppStatus === 'RUNNING'}
                onClick={runPreprocess}
              >
                {ppStatus === 'SUCCESS' ? '重新预处理' : '执行预处理'}
              </Button>
              {ppStatus === 'RUNNING' && (
                <Text type="secondary">
                  <Spin size="small" />  正在转换 mermaid 块…
                </Text>
              )}
            </Space>
            <Text type="secondary" style={{ fontSize: 12 }}>
              产物 (图片) 同时是阶段② 主题排版的输入。
            </Text>
          </Space>
        </Card>

        {/* ===== 阶段二: 主题排版 ===== */}
        <Card type="inner" size="small" title="② 主题排版">
          <Space direction="vertical" style={{ width: '100%' }} size={8}>
            <Space>
              <StageBadge status={rdStatus} />
              {job?.render_finished_at && rdStatus === 'SUCCESS' && (
                <Text type="secondary" style={{ fontSize: 12 }}>
                  完成时间 {new Date(job.render_finished_at).toLocaleString('zh-CN')}
                </Text>
              )}
            </Space>
            {!preprocessOk && (
              <Alert
                type="info"
                showIcon
                message="需先完成预处理 (①) 才能执行主题排版"
              />
            )}
            {rdStatus === 'FAILED' && job?.render_error_message && (
              <Alert
                type="error"
                showIcon
                message={`排版失败: ${job.render_error_message}`}
              />
            )}
            {rdStatus === 'SUCCESS' && job && (
              <Space direction="vertical" size={8} style={{ width: '100%' }}>
                <Space wrap>
                  <Text type="secondary">切换主题：</Text>
                  <Select
                    value={job.theme_id}
                    onChange={(tid) => rerenderMut.mutate({ jobId: job.id, themeId: tid })}
                    style={{ width: 160 }}
                    loading={rerenderMut.isPending}
                    options={(themes.data ?? []).map((t) => ({
                      value: t.id,
                      label: t.display_name,
                    }))}
                  />
                </Space>
                <Space wrap>
                  <Text type="secondary">LLM 美化：</Text>
                  <Switch
                    checked={enableThinking}
                    onChange={setEnableThinking}
                    checkedChildren="思考"
                    unCheckedChildren="关"
                  />
                  <Button
                    size="small"
                    loading={beautifyMut.isPending}
                    onClick={() =>
                      beautifyMut.mutate({ jobId: job.id, enableThinking })
                    }
                  >
                    标注关键词
                  </Button>
                </Space>
                <Text type="secondary">预览（接近公众号效果）：</Text>
                <div
                  className="publish-preview"
                  style={{
                    border: '1px solid #f0f0f0',
                    borderRadius: 6,
                    padding: 12,
                    maxHeight: 420,
                    overflow: 'auto',
                    background: '#fff',
                  }}
                  dangerouslySetInnerHTML={{ __html: safeHtml }}
                />
              </Space>
            )}
            <Space>
              <Tooltip
                title={
                  preprocessOk
                    ? '重新执行主题渲染 (覆盖原 HTML)'
                    : '需先完成预处理 (①)'
                }
              >
                <Button
                  loading={renderMut.isPending}
                  disabled={!preprocessOk || rdStatus === 'RUNNING'}
                  onClick={() => runRender()}
                >
                  {rdStatus === 'SUCCESS' ? '重新排版' : '执行主题排版'}
                </Button>
              </Tooltip>
              {rdStatus === 'RUNNING' && (
                <Text type="secondary">
                  <Spin size="small" />  正在渲染…
                </Text>
              )}
            </Space>
          </Space>
        </Card>

        {/* ===== 阶段三: 发布 ===== */}
        <Card type="inner" size="small" title="③ 发布到平台">
          <Space direction="vertical" style={{ width: '100%' }} size={8}>
            <Space>
              <StageBadge status={pbStatus} />
              {job?.publish_finished_at && pbStatus === 'SUCCESS' && (
                <Text type="secondary" style={{ fontSize: 12 }}>
                  完成时间 {new Date(job.publish_finished_at).toLocaleString('zh-CN')}
                </Text>
              )}
            </Space>
            {!renderOk && (
              <Alert
                type="info"
                showIcon
                message="需先完成预处理 (①) 和主题排版 (②) 才能发布"
              />
            )}
            {pbStatus === 'FAILED' && job?.publish_error_message && (
              <Alert
                type="error"
                showIcon
                message={`发布失败: ${job.publish_error_message}`}
              />
            )}
            {pbStatus === 'SUCCESS' && job?.media_id && (
              <Alert
                type="success"
                showIcon
                message={
                  <span>
                    已发布到微信公众号草稿箱，
                    media_id: <Text code>{job.media_id}</Text>
                  </span>
                }
              />
            )}
            <Space>
              <Tooltip
                title={
                  renderOk
                    ? '推送到微信公众号草稿箱 (F4 人工闸)'
                    : '需先完成预处理 (①) 和主题排版 (②)'
                }
              >
                <Button
                  type="primary"
                  loading={confirmMut.isPending}
                  disabled={!renderOk || pbStatus === 'RUNNING' || pbStatus === 'SUCCESS'}
                  onClick={runConfirm}
                >
                  {pbStatus === 'SUCCESS' ? '已发布' : '发布到微信公众号'}
                </Button>
              </Tooltip>
              {pbStatus === 'SUCCESS' && (
                <Tooltip title="重新推送到微信公众号草稿箱 (生成新草稿, 旧草稿需在公众号后台手动清理)">
                  <Button
                    loading={confirmMut.isPending}
                    disabled={anyRunning}
                    onClick={runConfirm}
                  >
                    重新发布
                  </Button>
                </Tooltip>
              )}
              {pbStatus === 'RUNNING' && (
                <Text type="secondary">
                  <Spin size="small" />  正在推送 (换 token + 上传图 + 提交草稿)…
                </Text>
              )}
            </Space>
          </Space>
        </Card>

        {/* ===== 顶层失败摘要 (兼容老顶层 error_code/error_message) ===== */}
        {job?.status === 'FAILED' && job.error_message && pbStatus !== 'FAILED' && rdStatus !== 'FAILED' && ppStatus !== 'FAILED' && (
          <Alert type="error" showIcon message={job.error_message} />
        )}

        {/* ===== 空态: 没有 job ===== */}
        {!job && (
          <Empty description="尚未创建发布任务, 请点击「一键发布」或「执行预处理」" />
        )}
      </Space>
    </Card>
  );
}