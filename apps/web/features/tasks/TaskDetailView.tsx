'use client';

import { Alert, Button, Card, Col, Row, Skeleton, Space, Statistic, Tag, Typography } from 'antd';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';

import { ArticleDiffView } from '../../components/article/ArticleDiffView';
import { ArticleReader } from '../../components/article/ArticleReader';
import { DownloadMarkdownButton } from '../../components/article/DownloadMarkdownButton';
import { EditArticleBodyButton } from '../../components/article/EditArticleBodyButton';
import { TableOfContents } from '../../components/article/TableOfContents';
import type { ThemeValue } from '../../components/article/ThemeSwitcher';
import { loadStoredTheme, ThemeSwitcher } from '../../components/article/ThemeSwitcher';
import { CollapsibleCard } from '../../components/common/CollapsibleCard';
import { ReviewPanel } from '../../components/review/ReviewPanel';
import { PublishPanel } from '../../components/publish/PublishPanel';
import { CancelTaskButton } from '../../components/task/CancelTaskButton';
import { RerunButton } from '../../components/task/RerunButton';
import { StageTimeline } from '../../components/task/StageTimeline';
import { StatusBadge } from '../../components/task/StatusBadge';
import { TaskInfoCard } from '../../components/task/TaskInfoCard';
import { StyleEvolutionProposals } from '../../components/style/StyleEvolutionProposals';
import {
  useParagraphs,
  useStyleDetail,
  useTaskDetail,
  useTaskRuns,
  useTaskVersions,
} from '../../lib/api/hooks';
import { useTaskEvents } from '../../lib/websocket/event_bridge';
import { useUiStore } from '../../stores';
import type { TaskStatus } from '../../types';

const { Title, Text, Paragraph } = Typography;

interface Props {
  taskId: string;
}

function formatMs(ms: number): string {
  if (!ms) return '—';
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${(ms / 60_000).toFixed(1)} min`;
}

/** Task statuses where work is still in flight — the stage timeline polls
 *  every 2s while true so it advances live, and stops once terminal. */
function isTaskInFlight(status: TaskStatus): boolean {
  return (
    status === 'QUEUED' || status === 'RUNNING' || status === 'REFLECTING' || status === 'REWORKING'
  );
}

export function TaskDetailView({ taskId }: Props) {
  const router = useRouter();
  const dismiss = useUiStore((s) => s.dismissDestructive);

  const detail = useTaskDetail(taskId);
  const runs = useTaskRuns(taskId);
  const versions = useTaskVersions(taskId);
  // Self-evolving style — the right column shows pending evolution
  // proposals for the task's style, sourced from style detail (current
  // description = diff baseline). The proposal panel itself hides on
  // empty (0 PENDING), so a no-style task degrades to a no-op render.
  const styleId = detail.data?.style_id ?? null;
  const styleDetail = useStyleDetail(styleId ?? '');
  // Page-level WS subscription (moved here from TaskLiveRunPanel): keeps one
  // socket open per task so STAGE_* events invalidate the stages query and the
  // single StageTimeline stays live. No onEvent — we no longer render an event
  // feed; all progress surfaces through the stage timeline below.
  useTaskEvents(taskId);
  // 当前 latest_version 的 paragraphs(供「最新正文」卡片的「编辑」按钮预填
  // textarea)。RQ 按 key 去重——ArticleReader 内部已经订阅过同一 key,这里
  // 不会多打请求,只是让 EditArticleBodyButton 拿到同一份缓存。
  const latestVersionId = detail.data?.latest_version?.id ?? null;
  const paragraphs = useParagraphs(latestVersionId ?? '').data;

  // Cherry 主题状态。SSR/CSR 首屏都给 `'default'`（保证 hydration 一致），
  // 客户端 mount 后从 localStorage 拉一次；持久化写入由 ThemeSwitcher 自己负责。
  const [articleTheme, setArticleTheme] = useState<ThemeValue>('default');
  useEffect(() => setArticleTheme(loadStoredTheme()), []);

  if (detail.isLoading) return <Skeleton active paragraph={{ rows: 6 }} />;
  if (!detail.data) {
    return (
      <Alert
        type="error"
        showIcon
        message="找不到该任务"
        description="可能已被删除或链接失效。"
        action={<Button onClick={() => router.push('/tasks')}>返回任务列表</Button>}
      />
    );
  }

  const task = detail.data;
  const latestRun = task.latest_run;
  const usage = task.usage;

  const versionOptions = (versions.data ?? []).map((v) => ({
    value: v.id,
    label: `v${v.version_index}`,
  }));
  // Pre-select the first and last versions so the diff view shows
  // something useful on first paint — without this the user lands on
  // "请选择两个版本进行对比" even when v1 vs v2 is the obvious pick.
  const diffDefaults =
    versionOptions.length >= 2
      ? {
          a: versionOptions[0].value,
          b: versionOptions[versionOptions.length - 1].value,
        }
      : { a: undefined, b: undefined };

  return (
    <div>
      <Space style={{ marginBottom: 16, justifyContent: 'space-between', width: '100%' }} size={12}>
        <Space size={10} align="baseline">
          <Title level={3} style={{ margin: 0 }}>
            {task.topic}
          </Title>
          <StatusBadge status={task.status} />
        </Space>
        <Space>
          <Button onClick={() => router.push('/tasks')}>返回列表</Button>
          <RerunButton task={task} />
          <CancelTaskButton task={task} />
        </Space>
      </Space>

      <Paragraph type="secondary" style={{ marginTop: -8 }}>
        最长反思轮数：{task.max_reflection_rounds}
      </Paragraph>

      <Row gutter={16}>
        <Col xs={24} md={16}>
          <CollapsibleCard
            title="实时进度"
            size="small"
            style={{ marginBottom: 16 }}
          >
            <StageTimeline
              taskId={task.id}
              runs={runs.data ?? []}
              pollRunId={latestRun?.id ?? null}
              refetchInterval={isTaskInFlight(task.status) ? 2000 : false}
              paragraphMode={task.paragraph_mode}
            />
          </CollapsibleCard>
          {usage ? (
            <CollapsibleCard
              title="Token 与耗时"
              size="small"
              style={{ marginBottom: 16 }}
            >
              <Row gutter={16}>
                <Col span={6}>
                  <Statistic title="输入 tokens" value={usage.prompt_tokens} />
                </Col>
                <Col span={6}>
                  <Statistic title="输出 tokens" value={usage.completion_tokens} />
                </Col>
                <Col span={6}>
                  <Statistic title="合计 tokens" value={usage.total_tokens} />
                </Col>
                <Col span={6}>
                  <Statistic title="累计耗时" value={formatMs(usage.elapsed_ms)} />
                </Col>
              </Row>
              {usage.breakdown.length > 1 ? (
                <Space direction="vertical" size={4} style={{ marginTop: 12, width: '100%' }}>
                  {usage.breakdown.map((row) => (
                    <Space key={row.run_id} size={8}>
                      <Tag>v{row.run_index}</Tag>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {row.total_tokens} tokens · {formatMs(row.elapsed_ms)}
                      </Text>
                    </Space>
                  ))}
                </Space>
              ) : null}
            </CollapsibleCard>
          ) : null}
          <CollapsibleCard
            title="最新正文"
            size="small"
            className="latest-article-card"
            style={{ marginBottom: 16 }}
            extra={
              task.latest_version ? (
                <Space size={8}>
                  <EditArticleBodyButton
                    versionId={task.latest_version.id}
                    taskStatus={task.status}
                    paragraphs={paragraphs}
                  />
                  <DownloadMarkdownButton
                    versionId={task.latest_version.id}
                    topic={task.topic}
                  />
                  <ThemeSwitcher value={articleTheme} onChange={setArticleTheme} />
                </Space>
              ) : null
            }
          >
            {task.latest_version ? (
              <Row gutter={16}>
                <Col xs={24} md={18} className="article-body-col">
                  <ArticleReader versionId={task.latest_version.id} theme={articleTheme} />
                </Col>
                <Col xs={24} md={6} className="article-toc-col">
                  <TableOfContents versionId={task.latest_version.id} theme={articleTheme} />
                </Col>
              </Row>
            ) : (
              <Text type="secondary">尚无版本可展示</Text>
            )}
          </CollapsibleCard>
          <CollapsibleCard title="版本对比" size="small" style={{ marginBottom: 16 }}>
            <ArticleDiffView
              versions={versionOptions}
              defaultVersionA={diffDefaults.a}
              defaultVersionB={diffDefaults.b}
            />
          </CollapsibleCard>
          <CollapsibleCard title="运行历史" size="small" loading={runs.isLoading}>
            <Space direction="vertical" style={{ width: '100%' }} size={8}>
              {(runs.data ?? []).map((run) => (
                <Space key={run.id} size={8}>
                  <Tag>v{run.run_index}</Tag>
                  {/* TaskRunStatus is a subset of TaskStatus, so the cast is sound. */}
                  <StatusBadge status={run.status as TaskStatus} size="small" />
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    开始：{run.started_at ? new Date(run.started_at).toLocaleString('zh-CN') : '—'}
                  </Text>
                </Space>
              ))}
            </Space>
          </CollapsibleCard>
        </Col>
        <Col xs={24} md={8}>
          <Card title="任务信息" size="small" style={{ marginBottom: 16 }}>
            <TaskInfoCard task={task} />
          </Card>
          {task.latest_version ? (
            <ReviewPanel
              versionId={task.latest_version.id}
              taskStatus={task.status}
              maxReflectionRounds={task.max_reflection_rounds}
              llmProviderConfigId={task.llm_provider_config_id}
              styleId={styleId ?? undefined}
              pinnedStyleVersionId={task.style_version_id ?? undefined}
            />
          ) : null}
          {task.latest_version ? (
            <PublishPanel taskId={task.id} versionId={task.latest_version.id} taskStatus={task.status} />
          ) : null}
          {/* Self-evolving style — only render for tasks tied to a style.
              The component returns null when there are 0 PENDING proposals,
              so this collapses to nothing on the common path. */}
          {styleId ? (
            <div style={{ marginTop: 16 }}>
              <StyleEvolutionProposals
                styleId={styleId}
                currentDescription={styleDetail.data?.current_version?.description}
              />
            </div>
          ) : null}
        </Col>
      </Row>

      {/* Ensure modal renders when triggered (route already mounts the provider). */}
      <div hidden>{dismiss.length}</div>
    </div>
  );
}
