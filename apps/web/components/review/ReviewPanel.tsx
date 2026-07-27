'use client';

import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Radio,
  Select,
  Skeleton,
  Space,
  Statistic,
  Tag,
  Typography,
} from 'antd';
import { useMemo } from 'react';

import {
  useLlmProviders,
  useReflectionRounds,
  useRequestRework,
  useSubmitReview,
  useVersionReviews,
} from '../../lib/api/hooks';
import type { VersionReviewDto } from '../../lib/api/hooks';
import { extractReflection } from '../../lib/llm/reflection';

const { Title, Text, Paragraph } = Typography;

interface ReviewFormShape {
  score: number;
  factuality: number;
  style_match: number;
  readability: number;
  decision: 'APPROVE' | 'REQUEST_REWORK';
  rework_suggestion?: string;
  requested_reflection_rounds?: number;
  llm_provider_config_id?: string;
}

interface Props {
  versionId: string;
  taskStatus: string;
  /** 本次任务的最大反思轮数 — 返工时作为反思轮数控件的默认值。 */
  maxReflectionRounds: number;
  /** 本次任务的 LLM 服务商 id — 返工时作为模型下拉的默认值。 */
  llmProviderConfigId: string | null;
}

export function ReviewPanel({
  versionId,
  taskStatus,
  maxReflectionRounds,
  llmProviderConfigId,
}: Props) {
  const { message } = AntApp.useApp();
  const submitReview = useSubmitReview(versionId);
  const requestRework = useRequestRework(versionId);
  const rounds = useReflectionRounds(versionId);
  const providers = useLlmProviders();
  // 当前待审核版本(versionId)的人工评价 —— version 级,非 task 级。多次返工后
  // 新版本尚未审核时返回空 → LatestHumanReviewCard 不渲染,避免把上一轮版本的
  // 旧评价误显示成本轮。data[0] 为最新(后端按 created_at desc)。
  const reviews = useVersionReviews(versionId);
  const latestReview = (reviews.data ?? [])[0] ?? null;
  const [form] = Form.useForm<ReviewFormShape>();
  const decision = Form.useWatch('decision', form);
  // Drive the rework-only fields off the *live* form value, not submitted state.
  // The old `useState` + `setScore`-in-onSubmit pattern meant the rework fields
  // only appeared AFTER the first (failing) submit, forcing a second click.
  const watchedScore = Form.useWatch('score', form);

  // Latest reflection round = highest round_index. The backend orders by
  // round_index ASC so the last element is the most recent. Pipes through
  // extractReflection for FR-013 defence-in-depth.
  const latestRound = useMemo(() => {
    const list = rounds.data ?? [];
    if (list.length === 0) return null;
    return list.reduce((acc, r) => (r.round_index >= acc.round_index ? r : acc), list[0]);
  }, [rounds.data]);

  const latestSafe = useMemo(
    () => (latestRound ? extractReflection(latestRound) : null),
    [latestRound],
  );
  // eslint-disable-next-line no-console
  console.log('[ReviewPanel]', {
    versionId,
    taskStatus,
    roundsLoading: rounds.isLoading,
    roundsLen: (rounds.data ?? []).length,
    latestRound,
    latestSafe,
  });

  if (taskStatus !== 'WAITING_REVIEW') {
    // Hide the entire panel when the task hasn't reached review-ready state
    // AND there's no AI self-score to surface — otherwise we'd render two
    // stacked alerts ("尚无 AI 自评轮次" + "不支持提交新审核") that both
    // tell the user "wait for the task to finish". The left column's live
    // stage timeline + the top-right "最新版本" card already convey status.
    // We only keep the panel when there's a useful score card to display.
    if (!rounds.isLoading && !latestRound) {
      return null;
    }
    return (
      <Card
        size="small"
        title={
          <Title level={5} style={{ margin: 0 }}>
            审核
          </Title>
        }
      >
        <AiSelfScoreCard
          isLoading={rounds.isLoading}
          score={latestSafe?.ai_score ?? latestRound?.ai_score ?? null}
          summary={latestSafe?.reflection_summary ?? ''}
        />
        <LatestHumanReviewCard review={latestReview} />
      </Card>
    );
  }

  const onSubmit = async (values: ReviewFormShape) => {
    const score = values.score;
    if (score >= 90) {
      await submitReview.mutateAsync({
        score,
        rating_detail: {
          factuality: values.factuality,
          style_match: values.style_match,
          readability: values.readability,
        },
        decision: 'APPROVE',
      });
      void message.success('审核通过，文章已完成');
      return;
    }
    if (!values.rework_suggestion) {
      void message.warning('请补充返工建议');
      return;
    }
    await submitReview.mutateAsync({
      score,
      rating_detail: {
        factuality: values.factuality,
        style_match: values.style_match,
        readability: values.readability,
      },
      decision: 'REQUEST_REWORK',
      rework_suggestion: values.rework_suggestion,
      requested_reflection_rounds: values.requested_reflection_rounds ?? maxReflectionRounds,
    });
    await requestRework.mutateAsync({
      requested_reflection_rounds: values.requested_reflection_rounds ?? maxReflectionRounds,
      rework_suggestion: values.rework_suggestion,
      llm_provider_config_id: values.llm_provider_config_id,
    });
    void message.success('已发起返工，进入新一轮反思/重写');
  };

  return (
    <Card
      size="small"
      title={
        <Title level={5} style={{ margin: 0 }}>
          审核与返工
        </Title>
      }
    >
      <AiSelfScoreCard
        isLoading={rounds.isLoading}
        score={latestSafe?.ai_score ?? latestRound?.ai_score ?? null}
        summary={latestSafe?.reflection_summary ?? ''}
      />
      <LatestHumanReviewCard review={latestReview} />

      <Paragraph type="secondary" style={{ marginTop: -8, marginBottom: 16 }}>
        分数区间 <Tag color="green">90-100 通过</Tag> <Tag color="gold">60-89 需返工</Tag>{' '}
        <Tag color="red">0-59 强制返工</Tag>
      </Paragraph>

      <Form<ReviewFormShape>
        form={form}
        layout="vertical"
        initialValues={{
          factuality: 80,
          style_match: 80,
          readability: 80,
          decision: 'APPROVE',
          requested_reflection_rounds: maxReflectionRounds,
          llm_provider_config_id: llmProviderConfigId ?? undefined,
        }}
        onFinish={onSubmit}
      >
        <Form.Item
          name="score"
          label="总分 (0-100)"
          rules={[{ required: true, type: 'number', min: 0, max: 100 }]}
        >
          <InputNumber min={0} max={100} style={{ width: 120 }} />
        </Form.Item>

        <Space size={16} wrap>
          <Form.Item
            name="factuality"
            label="事实性"
            rules={[{ required: true, type: 'number', min: 0, max: 100 }]}
          >
            <InputNumber min={0} max={100} style={{ width: 100 }} />
          </Form.Item>
          <Form.Item
            name="style_match"
            label="风格匹配"
            rules={[{ required: true, type: 'number', min: 0, max: 100 }]}
          >
            <InputNumber min={0} max={100} style={{ width: 100 }} />
          </Form.Item>
          <Form.Item
            name="readability"
            label="可读性"
            rules={[{ required: true, type: 'number', min: 0, max: 100 }]}
          >
            <InputNumber min={0} max={100} style={{ width: 100 }} />
          </Form.Item>
        </Space>

        <Form.Item name="decision" label="决定">
          <Radio.Group
            onChange={(e) => form.setFieldValue('decision', e.target.value)}
            options={[
              { value: 'APPROVE', label: <Tag color="green">通过</Tag> },
              { value: 'REQUEST_REWORK', label: <Tag color="gold">返工</Tag> },
            ]}
          />
        </Form.Item>

        {typeof watchedScore === 'number' && watchedScore < 90 ? (
          <>
            <Form.Item
              name="rework_suggestion"
              label="返工建议"
              rules={[{ required: true, min: 5, message: '请补充至少 5 个字的具体建议' }]}
            >
              <Input.TextArea
                rows={3}
                placeholder="例：第二段缺少事实标注，建议补充相关材料内容。"
              />
            </Form.Item>
            <Form.Item
              name="requested_reflection_rounds"
              label="建议反思轮数"
              rules={[{ required: true, type: 'number', min: 1, max: 5 }]}
            >
              <InputNumber min={1} max={5} style={{ width: 120 }} />
            </Form.Item>
            <Form.Item
              name="llm_provider_config_id"
              label="使用模型"
              tooltip="返工重写使用的 LLM 服务商，默认沿用本次任务的模型"
            >
              <Select
                placeholder="选择 LLM 服务商"
                loading={providers.isLoading}
                options={(providers.data ?? []).map((p) => ({
                  value: p.id,
                  label: `${p.display_name}（${p.model_name}）`,
                }))}
              />
            </Form.Item>
          </>
        ) : null}

        {decision === 'REQUEST_REWORK' &&
        (typeof watchedScore !== 'number' || watchedScore >= 90) ? (
          <Text type="secondary">提示：返工时建议同时填写「总分」低于 90，否则请先填写分数。</Text>
        ) : null}

        <Space>
          <Button
            type="primary"
            htmlType="submit"
            loading={submitReview.isPending || requestRework.isPending}
          >
            提交决定
          </Button>
        </Space>
      </Form>
    </Card>
  );
}

/** US5 / T127 — read-only AI self-score block at the top of ReviewPanel.
 *  Keeps the rest of the review form untouched; just gives the reviewer
 *  immediate context (latest AI score + reflection summary). */
function AiSelfScoreCard({
  isLoading,
  score,
  summary,
}: {
  isLoading: boolean;
  score: number | null;
  summary: string;
}) {
  if (isLoading) return <Skeleton active paragraph={{ rows: 2 }} />;
  if (score === null) {
    return (
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="尚无 AI 自评轮次"
        description="AI 反思完成一轮后,这里会显示最新自评分与摘要。"
      />
    );
  }
  return (
    <Card
      size="small"
      type="inner"
      title={
        <Text strong style={{ fontSize: 13 }}>
          AI 自评（最近一轮）
        </Text>
      }
      style={{ marginBottom: 12, background: '#fafafa' }}
    >
      <Statistic
        value={score}
        suffix="/ 100"
        valueStyle={{
          fontSize: 28,
          color: score >= 90 ? '#52c41a' : score >= 70 ? '#faad14' : '#ff4d4f',
        }}
      />
      {summary ? (
        <Paragraph type="secondary" style={{ fontSize: 12, marginTop: 8, marginBottom: 0 }}>
          {summary}
        </Paragraph>
      ) : null}
    </Card>
  );
}

/** 当前版本的人工评价。
 *  - 通过(APPROVE):只显分数
 *  - 打回(REQUEST_REWORK):分数 + 打回建议
 *  数据来自 useVersionReviews(versionId) 首条(version 级,非 task 级)。
 *  当前版本尚未审核时 review 为 null → 整张卡不渲染;多次返工后新版本
 *  便不会再误显示上一轮版本的旧评价。 */
function LatestHumanReviewCard({
  review,
}: {
  review: VersionReviewDto | null;
}) {
  if (!review) return null;
  const isApprove = review.decision === 'APPROVE';
  const score = review.score;
  return (
    <Card
      size="small"
      type="inner"
      title={
        <Text strong style={{ fontSize: 13 }}>
          人工评价（当前版本）
        </Text>
      }
      style={{ marginBottom: 12, background: '#fafafa' }}
    >
      <Space size={12} align="center">
        <Tag color={isApprove ? 'green' : 'gold'}>{isApprove ? '通过' : '打回'}</Tag>
        <Statistic
          value={score}
          suffix="/ 100"
          valueStyle={{
            fontSize: 20,
            color: score >= 90 ? '#52c41a' : score >= 70 ? '#faad14' : '#ff4d4f',
          }}
        />
      </Space>
      {!isApprove && review.rework_suggestion ? (
        <Paragraph type="secondary" style={{ fontSize: 12, marginTop: 8, marginBottom: 0 }}>
          打回建议：{review.rework_suggestion}
        </Paragraph>
      ) : null}
    </Card>
  );
}
