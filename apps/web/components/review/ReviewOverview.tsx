'use client';

/**
 * T148 / US7 / FR-020: pre-review overview panel.
 *
 * Surfaces the observability snapshot for the current task:
 *   - Reflection rounds + AI self-eval timeline (linked to ReflectionTimeline)
 *   - Token usage / elapsed_ms totals (FR-024 / SC-009)
 *   - Latest human review score + decision (so the reviewer knows what
 *     they've already written; FR-021)
 *
 * Mounted alongside <ReviewPanel> on the task detail page. Returns
 * `null` (not loading) when there's no data so the parent layout is
 * not pushed around while the query is in flight.
 */

import {
  Card,
  Col,
  Empty,
  Progress,
  Row,
  Skeleton,
  Space,
  Statistic,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { useMemo } from 'react';

import { useObservability } from '../../lib/api/hooks';

const { Title, Text } = Typography;

function fmtNumber(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—';
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

function fmtElapsed(ms: number | null | undefined): string {
  if (!ms) return '—';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m < 60) return `${m}m${rem ? `${rem}s` : ''}`;
  const h = Math.floor(m / 60);
  return `${h}h${m % 60 ? `${m % 60}m` : ''}`;
}

function scoreColor(score: number | null | undefined): string {
  if (score === null || score === undefined) return '#999';
  if (score >= 90) return '#52c41a';
  if (score >= 70) return '#faad14';
  return '#ff4d4f';
}

export interface ReviewOverviewProps {
  taskId: string;
}

export function ReviewOverview({ taskId }: ReviewOverviewProps) {
  const snap = useObservability(taskId);

  const usageRatio = useMemo(() => {
    const u = snap.data?.usage;
    if (!u || u.total_tokens === 0) return 0;
    return u.completion_tokens / u.total_tokens;
  }, [snap.data]);

  if (snap.isLoading) {
    return (
      <Card size="small" title={<Title level={5} style={{ margin: 0 }}>运行概览</Title>}>
        <Skeleton active paragraph={{ rows: 4 }} />
      </Card>
    );
  }

  if (!snap.data) {
    return (
      <Card size="small" title={<Title level={5} style={{ margin: 0 }}>运行概览</Title>}>
        <Empty description="暂无观测数据" image={Empty.PRESENTED_IMAGE_SIMPLE} />
      </Card>
    );
  }

  const s = snap.data;

  return (
    <Card
      size="small"
      title={
        <Space size={8}>
          <Title level={5} style={{ margin: 0 }}>运行概览</Title>
          <Tag>{s.task_status}</Tag>
        </Space>
      }
      extra={<Text type="secondary" style={{ fontSize: 12 }}>数据来源：服务端聚合 / 单次拉取</Text>}
    >
      <Row gutter={[12, 12]}>
        <Col xs={12} sm={8} md={6}>
          <Statistic
            title="反省轮数"
            value={s.total_reflection_rounds}
            suffix={` / ${s.runs.length || '—'}`}
            valueStyle={{ fontSize: 20 }}
          />
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Tooltip title="最新一轮的 AI 自评；≥90 即认为达到反思停止条件">
            <Statistic
              title="AI 自评（最近轮）"
              value={s.latest_ai_score ?? '—'}
              suffix={s.latest_ai_score === null ? '' : '/ 100'}
              valueStyle={{ color: scoreColor(s.latest_ai_score), fontSize: 20 }}
            />
          </Tooltip>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Tooltip title="最近一次人工评分；用于 SC-009 复核与重测一致性">
            <Statistic
              title="人工评分（最近）"
              value={s.latest_review_score ?? '—'}
              suffix={s.latest_review_score === null ? '' : '/ 100'}
              valueStyle={{ color: scoreColor(s.latest_review_score), fontSize: 20 }}
            />
          </Tooltip>
        </Col>
        <Col xs={12} sm={8} md={6}>
          <Statistic
            title="最近决定"
            value={s.latest_decision ?? '—'}
            valueStyle={{ fontSize: 16 }}
          />
        </Col>

        <Col xs={24} sm={12}>
          <Statistic title="总 Token" value={fmtNumber(s.usage.total_tokens)} />
          <Progress
            percent={Math.round(usageRatio * 100)}
            format={() => `${fmtNumber(s.usage.completion_tokens)} 完成 / ${fmtNumber(s.usage.prompt_tokens)} 提示`}
            strokeColor="#1677ff"
            size="small"
            style={{ marginTop: 4 }}
          />
        </Col>
        <Col xs={12} sm={6}>
          <Statistic title="总耗时" value={fmtElapsed(s.usage.elapsed_ms)} />
        </Col>
        <Col xs={12} sm={6}>
          <Statistic
            title="有指标的运行"
            value={s.runs_with_metrics}
            suffix={` / ${s.total_runs}`}
          />
        </Col>
      </Row>
    </Card>
  );
}

export default ReviewOverview;