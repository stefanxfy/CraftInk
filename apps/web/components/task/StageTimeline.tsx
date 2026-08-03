'use client';

/**
 * StageTimeline — refresh-resilient per-actor progress for a run (2026-07).
 *
 * Renders every DRAFT / REFLECT_n / REWRITE_n / REVIEW stage for the latest
 * run, fetched from ``GET /v1/tasks/{id}/runs/{runId}/stages`` (so a page
 * refresh rebuilds the timeline from the DB — the prior ``TaskLiveRunPanel``
 * lost all progress on reload). Each stage expands (Collapse, ghost) to show:
 *   - the model's ``reasoning_content`` (CoT, verbatim — single-user project,
 *     no redaction on this REST path);
 *   - for REFLECT: issues / suggestions / reflection_summary / rewrite_summary
 *     + the AI self-score;
 *   - for DRAFT / REWRITE / REVIEW: the article body via ``ArticleReader``.
 *
 * WS ``STAGE_STARTED`` / ``STAGE_COMPLETED`` events invalidate the query (see
 * event_bridge), so the list stays live while the run is in flight.
 */
import { App as AntApp, Button, Collapse, Empty, Form, Modal, Skeleton, Space, Statistic, Tag, Timeline, Tooltip, Typography } from 'antd';
import { useState } from 'react';

import { useDiagnoseStyle, useRunStages, useStreamingParagraphs, useTaskDetail } from '../../lib/api/hooks';
import { STAGE_STATUS_COLOR } from '../../lib/theme/status';
import type { StageDto, TaskRunSnapshot } from '../../types';
import { DiagnoseStyleFields } from '../style/DiagnoseStyleFields';

const { Paragraph, Text } = Typography;

interface Props {
  taskId: string;
  /** All runs of the task (oldest first) — stages are accumulated across
   *  runs so a rework's progress appends to the previous run instead of
   *  clearing it. */
  runs: TaskRunSnapshot[];
  /** The run currently in flight (latest) — polled while the task runs. */
  pollRunId?: string | null;
  /** When >0, poll the in-flight run's stages endpoint every N ms. */
  refetchInterval?: number | false;
  /** True = 分段生成模式,stage RUNNING 时按 run_id 累积 PARAGRAPH_STREAMED
   *  逐段渲染;false/缺省 = 仅 stage COMPLETED 后按 version_id 拉。 */
  paragraphMode?: boolean;
}

function stageLabel(s: StageDto): string {
  switch (s.stage_type) {
    case 'DRAFT':
      return '草稿生成';
    case 'REVIEW':
      return '待审核';
    case 'REVIEWED':
      return '已审核';
    case 'REFLECT':
      return `第 ${s.round_index ?? '?'} 轮 · 反思`;
    case 'REWRITE':
      return `第 ${s.round_index ?? '?'} 轮 · 重写`;
    default:
      return s.stage_key;
  }
}

function statusText(status: StageDto['status']): string {
  switch (status) {
    case 'RUNNING':
      return '进行中';
    case 'COMPLETED':
      return '已完成';
    case 'FAILED':
      return '失败';
    default:
      return '跳过';
  }
}

function scoreColor(score: number): string {
  return score >= 90 ? 'green' : score >= 70 ? 'orange' : 'red';
}

export function StageTimeline({ taskId, runs, pollRunId, refetchInterval, paragraphMode }: Props) {
  // AC-14 — resolve the task's style group + pinned version once (cached by
  // react-query; the detail page already holds this query) so every
  // DiagnoseStyleButton in the timeline can render the baseline-version
  // picker. styleId absent (task has no style) ⇒ the picker is hidden and
  // the worker falls back to the task pin.
  const taskDetail = useTaskDetail(taskId);
  const styleId = taskDetail.data?.style_id ?? undefined;
  const pinnedStyleVersionId = taskDetail.data?.style_version_id ?? undefined;

  if (runs.length === 0) {
    return (
      <Empty
        description={
          <Text type="secondary">尚无阶段进度。任务运行时会逐步显示草稿、各轮反思与重写。</Text>
        }
      />
    );
  }
  // Descending: latest run (most recent rework) on top, first run at the
  // bottom — so the in-flight rework progress is the first thing seen.
  const orderedRuns = [...runs].reverse();
  return (
    <div>
      {orderedRuns.map((run) => (
        <RunStagesBlock
          key={run.id}
          taskId={taskId}
          run={run}
          paragraphMode={paragraphMode}
          styleId={styleId}
          pinnedStyleVersionId={pinnedStyleVersionId}
          refetchInterval={run.id === pollRunId ? refetchInterval : false}
        />
      ))}
    </div>
  );
}

/** Self-evolving style — manual「诊断写作风格」trigger shown on a REJECTED
 *  REVIEWED stage. Opens a Modal whose field block is the SHARED
 *  ``DiagnoseStyleFields`` (the same block the rework form in ReviewPanel
 *  uses), so the two entry points — baseline-version picker, paragraph
 *  evidence, per-call LLM provider + thinking-mode — can never drift. POSTs
 *  /article-versions/{id}/diagnose-style. Does NOT rework; the diagnosis
 *  result lands in the style's「进化建议」区.
 *
 *  US5 self-evolving — the shared block exposes a per-call LLM provider
 *  select + thinking-mode radio so the human can route the diagnosis through
 *  a different model than the one used to draft. AC-14 — the baseline-version
 *  picker defaults to the task pin (``pinnedStyleVersionId``); the chosen id
 *  feeds the diagnose LLM's baseline description.
 */
interface DiagnoseFormShape {
  diagnose_style_version_id?: string;
  diagnose_paragraph_ids?: string[];
  diagnose_llm_provider_id?: string;
  diagnose_enable_thinking?: boolean;
}

function DiagnoseStyleButton({
  versionId,
  styleId,
  pinnedStyleVersionId,
}: {
  versionId: string;
  styleId?: string;
  pinnedStyleVersionId?: string;
}) {
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<DiagnoseFormShape>();
  const { message } = AntApp.useApp();
  const diagnose = useDiagnoseStyle(versionId);

  const handleConfirm = async () => {
    let values: DiagnoseFormShape;
    try {
      values = await form.validateFields();
    } catch {
      // AntD has already surfaced field-level errors via the Form.Item
      // children (e.g. the required baseline-version picker); nothing
      // else to do here.
      return;
    }
    try {
      await diagnose.mutateAsync({
        paragraph_ids: values.diagnose_paragraph_ids ?? [],
        provider_id: values.diagnose_llm_provider_id ?? null,
        enable_thinking: values.diagnose_enable_thinking ?? null,
        // AC-14 — chosen baseline (defaults to the task pin via the Form
        // initialValues). The picker is required when styleId is present,
        // so this is non-null in normal flow; null would let the backend
        // fall back to the task pin.
        style_version_id: values.diagnose_style_version_id ?? null,
      });
      void message.success('诊断已触发，结果将出现在写作风格详情页的「进化建议」区');
      setOpen(false);
      form.resetFields();
    } catch (e) {
      void message.error(`触发失败：${e instanceof Error ? e.message : ''}`);
    }
  };

  const handleClose = () => {
    setOpen(false);
    form.resetFields();
  };

  return (
    <>
      <Button size="small" type="dashed" loading={diagnose.isPending} onClick={() => setOpen(true)}>
        诊断写作风格
      </Button>
      <Modal
        open={open}
        title="诊断写作风格"
        onCancel={handleClose}
        onOk={handleConfirm}
        confirmLoading={diagnose.isPending}
        okText="触发诊断"
        width={560}
        destroyOnClose
      >
        <Paragraph type="secondary" style={{ marginBottom: 12 }}>
          勾选有问题的片段（留空 = 传全文）。诊断异步进行、不返工；完成后结果在该写作风格的详情页「进化建议」区。
        </Paragraph>
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            diagnose_enable_thinking: false,
            diagnose_style_version_id: pinnedStyleVersionId,
          }}
        >
          <DiagnoseStyleFields styleId={styleId} versionId={versionId} />
        </Form>
      </Modal>
    </>
  );
}

function RunStagesBlock({
  taskId,
  run,
  refetchInterval,
  paragraphMode,
  styleId,
  pinnedStyleVersionId,
}: {
  taskId: string;
  run: TaskRunSnapshot;
  refetchInterval?: number | false;
  paragraphMode?: boolean;
  styleId?: string;
  pinnedStyleVersionId?: string;
}) {
  const stages = useRunStages(taskId, run.id, { refetchInterval });
  const list = stages.data ?? [];
  // A run that just got created may have no stages yet — render nothing
  // rather than an empty section (avoids a stray "第 N 次运行" header).
  if (stages.isLoading && list.length === 0) {
    return <Skeleton active paragraph={{ rows: 3 }} />;
  }
  if (list.length === 0) {
    return null;
  }
  return (
    <div style={{ marginBottom: 16 }}>
      <div style={{ marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
        <Text strong>第 {run.run_index} 次运行</Text>
        {run.run_index > 1 ? <Tag color="purple">返工</Tag> : null}
      </div>
      <Timeline
        mode="left"
        items={list.map((s) =>
          buildItem(s, Boolean(paragraphMode), styleId, pinnedStyleVersionId),
        )}
      />
    </div>
  );
}

/** Shape of ``result_summary`` across stage types. REFLECT/DRAFT/REWRITE
 *  carry AI fields; REVIEWED (synthetic human-review node from the backend)
 *  carries decision/score/rating_detail/rework_suggestion/comment. */
type StageResultSummary = {
  ai_score?: number;
  needs_optimization?: boolean;
  issues?: string[];
  suggestions?: string[];
  rewrite_summary?: string;
  reflection_summary?: string;
  version_index?: number;
  decision?: 'APPROVE' | 'REQUEST_REWORK';
  score?: number;
  rating_detail?: { factuality?: number; style_match?: number; readability?: number };
  rework_suggestion?: string;
  comment?: string;
  reviewed_at?: string;
};

/** 千分位格式化 token 数 (e.g. 2055 → "2,055"). null/undefined → "0". */
function fmtTokens(n: number | null | undefined): string {
  return (n ?? 0).toLocaleString('en-US');
}

/** Stage 耗时旁的 token Tooltip 明细: 输入 / 输出 / 缓存命中 / 缓存率.
 *  缓存率 = 缓存命中 / 输入 (prompt-cache 命中占比); 输入为 0 (provider
 *  未回传 cached_tokens) 时显示 —. */
function TokenDetail({ s }: { s: StageDto }) {
  const prompt = s.prompt_tokens ?? 0;
  const cached = s.cached_tokens ?? 0;
  const cacheRate = prompt > 0 ? `${((cached / prompt) * 100).toFixed(1)}%` : '—';
  const row = (label: string, value: number | null | undefined) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 16, minWidth: 120 }}>
      <span>{label}</span>
      <span>{fmtTokens(value)}</span>
    </div>
  );
  return (
    <div>
      {row('输入', s.prompt_tokens)}
      {row('输出', s.completion_tokens)}
      {row('缓存命中', s.cached_tokens)}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          gap: 16,
          marginTop: 4,
          paddingTop: 4,
          borderTop: '1px solid rgba(255,255,255,0.15)',
        }}
      >
        <span>缓存率</span>
        <span>{cacheRate}</span>
      </div>
    </div>
  );
}

function buildItem(
  s: StageDto,
  paragraphMode: boolean,
  styleId?: string,
  pinnedStyleVersionId?: string,
) {
  const rs = s.result_summary as StageResultSummary;

  // Synthetic human-review node — dot + header chip driven by the review
  // decision (通过=green / 打回=gold), not the generic stage status.
  if (s.stage_type === 'REVIEWED') {
    const isApprove = rs.decision === 'APPROVE';
    const score = typeof rs.score === 'number' ? rs.score : null;
    const reviewedAt = rs.reviewed_at ?? s.finished_at;
    return {
      label: (
        <Text strong style={{ fontSize: 13 }}>
          {stageLabel(s)}
        </Text>
      ),
      color: isApprove ? 'green' : 'gold',
      children: (
        <div style={{ paddingBottom: 8 }}>
          <div
            style={{
              display: 'flex',
              gap: 8,
              alignItems: 'center',
              marginBottom: 8,
              flexWrap: 'wrap',
            }}
          >
            <Tag color={isApprove ? 'green' : 'gold'}>{isApprove ? '通过' : '打回'}</Tag>
            {score !== null && (
              <Tag color={scoreColor(score)}>人工评分 {score}/100</Tag>
            )}
            {reviewedAt && (
              <Text type="secondary" style={{ fontSize: 12 }}>
                {new Date(reviewedAt).toLocaleString('zh-CN')}
              </Text>
            )}
          </div>
          {!isApprove && s.article_version_id ? (
            <div style={{ marginBottom: 8 }}>
              <DiagnoseStyleButton
                versionId={s.article_version_id}
                styleId={styleId}
                pinnedStyleVersionId={pinnedStyleVersionId}
              />
            </div>
          ) : null}
          <Collapse ghost size="small" items={buildCollapseItems(s, rs, paragraphMode)} />
        </div>
      ),
    };
  }

  const score = typeof rs.ai_score === 'number' ? rs.ai_score : null;
  const dotColor = s.status === 'COMPLETED' ? 'green' : s.status === 'FAILED' ? 'red' : 'blue';

  return {
    label: (
      <Text strong style={{ fontSize: 13 }}>
        {stageLabel(s)}
      </Text>
    ),
    color: dotColor,
    children: (
      <div style={{ paddingBottom: 8 }}>
        <div
          style={{
            display: 'flex',
            gap: 8,
            alignItems: 'center',
            marginBottom: 8,
            flexWrap: 'wrap',
          }}
        >
          <Tag color={STAGE_STATUS_COLOR[s.status]}>{statusText(s.status)}</Tag>
          {score !== null && s.stage_type === 'REFLECT' && (
            <Tag color={scoreColor(score)}>
              AI 自评 {score}/100{rs.needs_optimization === false ? ' · 达标' : ''}
            </Tag>
          )}
          {typeof s.elapsed_ms === 'number' && s.elapsed_ms > 0 && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              耗时 {(s.elapsed_ms / 1000).toFixed(1)}s
            </Text>
          )}
          {typeof s.total_tokens === 'number' && s.total_tokens > 0 && (
            <Tooltip title={<TokenDetail s={s} />} placement="bottom">
              <Text type="secondary" style={{ fontSize: 12 }}>
                合计 {fmtTokens(s.total_tokens)} tokens
              </Text>
            </Tooltip>
          )}
          {s.finished_at && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {new Date(s.finished_at).toLocaleTimeString('zh-CN')}
            </Text>
          )}
        </div>
        <Collapse ghost size="small" items={buildCollapseItems(s, rs, paragraphMode)} />
      </div>
    ),
  };
}

function buildCollapseItems(
  s: StageDto,
  rs: StageResultSummary,
  paragraphMode: boolean,
) {
  const items: Array<{ key: string; label: string; children: React.ReactNode }> = [];

  // Human-review node — 返工建议(打回时) / 审核评分(总分+三维) / 评语.
  // Returned early so the generic CoT / reflection / article-body sections
  // below never apply to a REVIEWED row.
  if (s.stage_type === 'REVIEWED') {
    const isApprove = rs.decision === 'APPROVE';
    const score = typeof rs.score === 'number' ? rs.score : null;
    if (!isApprove && rs.rework_suggestion) {
      items.push({
        key: 'rework_suggestion',
        label: '返工建议',
        children: (
          <Paragraph style={{ fontSize: 13, marginBottom: 0, whiteSpace: 'pre-wrap' }}>
            {rs.rework_suggestion}
          </Paragraph>
        ),
      });
    }
    items.push({
      key: 'score',
      label: '审核评分',
      children: <HumanScoreDetail score={score} rating={rs.rating_detail} />,
    });
    if (rs.comment && rs.comment.trim()) {
      items.push({
        key: 'comment',
        label: '审核评语',
        children: (
          <Paragraph style={{ fontSize: 13, marginBottom: 0, whiteSpace: 'pre-wrap' }}>
            {rs.comment}
          </Paragraph>
        ),
      });
    }
    return items;
  }

  // LLM 思考内容 (CoT) — verbatim, no redaction (single-user project).
  if (s.reasoning_content && s.reasoning_content.trim()) {
    items.push({
      key: 'reasoning',
      label: 'LLM 思考内容',
      children: (
        <Paragraph style={{ fontSize: 13, marginBottom: 0, whiteSpace: 'pre-wrap' }}>
          {s.reasoning_content}
        </Paragraph>
      ),
    });
  }

  // Reflection structured outputs.
  if (s.stage_type === 'REFLECT') {
    items.push({
      key: 'issues',
      label: '主要问题',
      children: listOrNone(rs.issues),
    });
    items.push({
      key: 'suggestions',
      label: '改进建议',
      children: listOrNone(rs.suggestions),
    });
    if (rs.reflection_summary) {
      items.push({
        key: 'summary',
        label: '反省摘要',
        children: (
          <Paragraph style={{ fontSize: 13, marginBottom: 0 }}>{rs.reflection_summary}</Paragraph>
        ),
      });
    }
    if (rs.rewrite_summary) {
      items.push({
        key: 'rewrite',
        label: '重写规划',
        children: (
          <Paragraph style={{ fontSize: 13, marginBottom: 0 }}>{rs.rewrite_summary}</Paragraph>
        ),
      });
    }
  }

  // Article body for draft / rewrite / review. 分段模式 (paragraph_mode) 下
  // stage RUNNING 时 version_id 尚未创建,改按 run_id 累积 PARAGRAPH_STREAMED
  // 逐段渲染;COMPLETED 后回落 useParagraphs(version_id) 对账。
  const isStreaming =
    paragraphMode &&
    (s.stage_type === 'DRAFT' || s.stage_type === 'REWRITE') &&
    s.status === 'RUNNING';
  if (s.article_version_id || isStreaming) {
    items.push({
      key: 'article',
      label:
        typeof rs.version_index === 'number' ? `文章正文（版本 ${rs.version_index}）` : '文章正文',
      children: (
        <StageArticlePreview
          versionId={s.article_version_id ?? undefined}
          runId={s.run_id}
          isStreaming={isStreaming}
        />
      ),
    });
  }

  if (items.length === 0) {
    items.push({ key: 'none', label: '（暂无详情）', children: <Text type="secondary">—</Text> });
  }
  return items;
}

/** REVIEWED node score block — total score (Statistic) + three-dimension
 *  breakdown (事实性 / 风格匹配 / 可读性) side by side. Mirrors the
 *  LatestHumanReviewCard presentation in ReviewPanel. */
function HumanScoreDetail({
  score,
  rating,
}: {
  score: number | null;
  rating?: { factuality?: number; style_match?: number; readability?: number };
}) {
  const dims: Array<[string, number | undefined]> = [
    ['事实性', rating?.factuality],
    ['风格匹配', rating?.style_match],
    ['可读性', rating?.readability],
  ];
  const hasDims = dims.some(([, v]) => typeof v === 'number');
  if (score === null && !hasDims) {
    return (
      <Text type="secondary" style={{ fontSize: 12 }}>
        —
      </Text>
    );
  }
  return (
    <Space size={20} wrap align="center">
      {score !== null && (
        <Statistic
          value={score}
          suffix="/ 100"
          valueStyle={{
            fontSize: 20,
            color: score >= 90 ? '#52c41a' : score >= 70 ? '#faad14' : '#ff4d4f',
          }}
        />
      )}
      {hasDims && (
        <Space size={16} wrap>
          {dims.map(([label, v]) => (
            <Space
              key={label}
              size={2}
              direction="vertical"
              align="center"
              style={{ lineHeight: 1.2 }}
            >
              <Text type="secondary" style={{ fontSize: 12 }}>
                {label}
              </Text>
              <Text strong style={{ fontSize: 14 }}>
                {typeof v === 'number' ? v : '—'}
              </Text>
            </Space>
          ))}
        </Space>
      )}
    </Space>
  );
}

function listOrNone(list: string[] | undefined): React.ReactNode {
  if (!list || list.length === 0) {
    return (
      <Text type="secondary" style={{ fontSize: 12 }}>
        （无）
      </Text>
    );
  }
  return (
    <ul style={{ paddingLeft: 18, margin: 0 }}>
      {list.map((s, i) => (
        <li key={i} style={{ fontSize: 13, lineHeight: 1.7 }}>
          {s}
        </li>
      ))}
    </ul>
  );
}

/** Lightweight article preview for the stage timeline. Renders paragraph
 *  bodies as plain text (pre-wrap) instead of Cherry Markdown — Cherry uses
 *  a global mermaid/highlight engine that cannot render multiple instances
 *  on one page (a later-mounted instance blanks earlier ones, which is why
 *  draft/rewrite-1 showed empty while the last version rendered). The
 *  timeline may show several versions at once, so we avoid Cherry here; the
 *  full formatted article is still available in the main article reader
 *  card on the detail page (single Cherry instance — works fine). */
function StageArticlePreview({
  versionId,
  runId,
  isStreaming,
}: {
  versionId?: string;
  runId?: string;
  isStreaming: boolean;
}) {
  const paragraphs = useStreamingParagraphs(runId, versionId, isStreaming);
  // 分段生成中、尚未收到首段 → 生成中骨架;收到段落后逐段浮现。
  if (isStreaming && (paragraphs.data?.length ?? 0) === 0) {
    return <Skeleton active paragraph={{ rows: 4 }} />;
  }
  if (paragraphs.isLoading) {
    return <Skeleton active paragraph={{ rows: 4 }} />;
  }
  const list = paragraphs.data ?? [];
  if (list.length === 0) {
    return (
      <Text type="secondary" style={{ fontSize: 12 }}>
        （该版本暂无正文段落）
      </Text>
    );
  }
  return (
    <div style={{ fontSize: 13, lineHeight: 1.8 }}>
      {list.map((p) => (
        <div key={p.paragraph_id} style={{ marginBottom: 12, whiteSpace: 'pre-wrap' }}>
          {p.content_md}
        </div>
      ))}
    </div>
  );
}
