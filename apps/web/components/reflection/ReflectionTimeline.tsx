'use client';

/**
 * ReflectionTimeline — US5 / T125.
 *
 * Renders the AI self-evaluation history for the latest article version.
 * Each round is one entry on an antd Timeline; expanding the entry
 * reveals the round's issues / suggestions / rewrite_summary /
 * reflection_summary fields plus the ``ai_score`` Progress bar.
 *
 * All text fields are piped through ``extractReflection`` (lib/llm/
 * reflection.ts) which forwards to ``redactReflectionPayload`` — the
 * FR-013 defence-in-depth backstop that strips any CoT / tool-chain
 * raw text that might have leaked past the backend's redaction filter.
 * In practice the backend already filters; the bridge is here so a
 * stale row from an older build (before redaction was wired in) still
 * renders cleanly.
 */
import { Collapse, Empty, Progress, Skeleton, Tag, Timeline, Typography } from 'antd';
import { useMemo } from 'react';

import { useReflectionRounds } from '../../lib/api/hooks';
import { extractReflection } from '../../lib/llm/reflection';
import type { ReflectionRoundDto } from '../../types';

const { Paragraph, Text } = Typography;

export interface ReflectionTimelineProps {
  versionId: string;
}

export function ReflectionTimeline({ versionId }: ReflectionTimelineProps) {
  const rounds = useReflectionRounds(versionId);

  const safeRounds = useMemo(
    () => (rounds.data ?? []).map((r) => ({ raw: r, redacted: extractReflection(r) })),
    [rounds.data],
  );

  if (rounds.isLoading) {
    return <Skeleton active paragraph={{ rows: 4 }} />;
  }
  if (safeRounds.length === 0) {
    return <Empty description="尚无反省轮次" />;
  }

  return (
    <Timeline
      mode="left"
      items={safeRounds.map(({ raw, redacted }) => buildItem(raw, redacted))}
    />
  );
}

function buildItem(
  raw: ReflectionRoundDto,
  safe: ReturnType<typeof extractReflection>,
) {
  const score = typeof safe.ai_score === 'number' ? safe.ai_score : raw.ai_score ?? 0;
  const scoreColor = score >= 90 ? '#52c41a' : score >= 70 ? '#faad14' : '#ff4d4f';
  return {
    label: (
      <Text strong style={{ fontSize: 13 }}>
        第 {(raw.round_index ?? 0) + 1} 轮
      </Text>
    ),
    color: score >= 90 ? 'green' : score >= 70 ? 'orange' : 'red',
    children: (
      <div style={{ paddingBottom: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 8 }}>
          <Tag color={score >= 90 ? 'green' : score >= 70 ? 'orange' : 'red'}>
            AI 自评 {score}/100
          </Tag>
          <Progress
            percent={score}
            size="small"
            strokeColor={scoreColor}
            showInfo={false}
            style={{ width: 120, marginBottom: 0 }}
          />
        </div>
        <Collapse
          ghost
          size="small"
          items={[
            {
              key: 'issues',
              label: '主要问题',
              children:
                safe.issues && safe.issues.length > 0 ? (
                  <ul style={{ paddingLeft: 18, margin: 0 }}>
                    {safe.issues.map((s, i) => (
                      <li key={i} style={{ fontSize: 13, lineHeight: 1.7 }}>
                        {s}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    （无）
                  </Text>
                ),
            },
            {
              key: 'suggestions',
              label: '改进建议',
              children:
                safe.suggestions && safe.suggestions.length > 0 ? (
                  <ul style={{ paddingLeft: 18, margin: 0 }}>
                    {safe.suggestions.map((s, i) => (
                      <li key={i} style={{ fontSize: 13, lineHeight: 1.7 }}>
                        {s}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    （无）
                  </Text>
                ),
            },
            {
              key: 'summary',
              label: '反省摘要',
              children: (
                <Paragraph style={{ fontSize: 13, marginBottom: 0 }}>
                  {safe.reflection_summary || (
                    <Text type="secondary">（未提供摘要）</Text>
                  )}
                </Paragraph>
              ),
            },
            {
              key: 'rewrite',
              label: '重写规划',
              children: (
                <Paragraph style={{ fontSize: 13, marginBottom: 0 }}>
                  {safe.rewrite_summary || (
                    <Text type="secondary">（无重写规划）</Text>
                  )}
                </Paragraph>
              ),
            },
          ]}
        />
      </div>
    ),
  };
}
