'use client';

/**
 * Self-evolving style — the "进化履历" history panel (P5).
 *
 * Shows a style's DECIDED proposals (ACCEPTED / ACCEPTED_EDITED / REJECTED) so
 * the human can review what the style has learned. The rejected directions
 * here are the ones future diagnoses won't re-suggest (the memory contract).
 * Hides itself when there is no history yet.
 */
import { Card, Skeleton, Space, Tag, Typography } from 'antd';

import { useStyleProposals } from '../../lib/api/hooks';
import type {
  EvolutionProposalRootCause,
  EvolutionProposalStatus,
} from '../../types';

const { Text, Paragraph } = Typography;

const STATUS_META: Record<EvolutionProposalStatus, { label: string; color: string }> = {
  PENDING: { label: '待裁决', color: 'gold' },
  ACCEPTED: { label: '已采纳', color: 'green' },
  ACCEPTED_EDITED: { label: '已采纳(编辑)', color: 'cyan' },
  REJECTED: { label: '已驳回', color: 'red' },
};

const ROOT_CAUSE_META: Record<EvolutionProposalRootCause, { label: string; color: string }> = {
  STYLE: { label: '风格问题', color: 'volcano' },
  NON_STYLE: { label: '非风格问题', color: 'default' },
  PARSE_FAILED: { label: '解析失败', color: 'magenta' },
};

interface Props {
  styleId: string;
}

export function StyleEvolutionHistory({ styleId }: Props) {
  // One fetch of everything (MVP volume is small); filter history client-side.
  const proposals = useStyleProposals(styleId, { limit: 100 });
  if (proposals.isLoading) return <Skeleton active paragraph={{ rows: 3 }} />;
  if (proposals.isError) return null;

  const history = (proposals.data?.data ?? []).filter((p) => p.status !== 'PENDING');
  if (history.length === 0) return null;

  return (
    <Card title="进化履历" style={{ marginBottom: 16 }}>
      <Paragraph type="secondary" style={{ marginBottom: 16 }}>
        该风格的历次进化裁决记录。已被驳回的方向不会被未来的诊断重复建议。
      </Paragraph>
      <Space direction="vertical" style={{ width: '100%' }}>
        {history.map((p) => {
          const st = STATUS_META[p.status] ?? { label: p.status, color: 'default' };
          const rc = ROOT_CAUSE_META[p.root_cause] ?? { label: p.root_cause, color: 'default' };
          return (
            <Card key={p.id} size="small" type="inner">
              <Space style={{ marginBottom: 8 }}>
                <Tag color={st.color}>{st.label}</Tag>
                <Tag color={rc.color}>{rc.label}</Tag>
                <Text type="secondary">{new Date(p.created_at).toLocaleString()}</Text>
              </Space>
              <Paragraph style={{ whiteSpace: 'pre-wrap', marginBottom: 8 }}>
                {p.diagnosis_report}
              </Paragraph>
              {p.decision_note ? (
                <Text type="secondary" style={{ fontSize: 12 }}>
                  人工意见：{p.decision_note}
                </Text>
              ) : null}
            </Card>
          );
        })}
      </Space>
    </Card>
  );
}

export default StyleEvolutionHistory;
