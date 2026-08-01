'use client';

/**
 * Self-evolving style — the "进化建议" review queue (P5).
 *
 * Lists PENDING StyleEvolutionProposals for a style. Each card shows the
 * diagnosis report + a side-by-side diff (candidate vs current description,
 * reusing diffLines/DiffColumn from StyleVersionDiffModal) and the three
 * verdict buttons: 采纳 (flip candidate→current), 编辑后采纳 (edit then
 * accept), 驳回 (delete candidate + reason→memory).
 *
 * The section hides itself when there are no PENDING proposals. NON_STYLE /
 * PARSE_FAILED proposals show the report but no candidate/diff (no version to
 * adopt); only STYLE proposals expose 采纳 / 编辑后采纳.
 */
import { App as AntApp, Button, Card, Input, Modal, Skeleton, Space, Tag, Typography } from 'antd';
import { useState } from 'react';

import {
  useAcceptEditedProposal,
  useAcceptProposal,
  useRejectProposal,
  useStyleProposals,
  useStyleVersions,
} from '../../lib/api/hooks';
import type { EvolutionProposal, EvolutionProposalRootCause } from '../../types';
import { diffLines, DiffColumn } from './StyleVersionDiffModal';

const { Text, Paragraph } = Typography;

const ROOT_CAUSE_META: Record<EvolutionProposalRootCause, { label: string; color: string }> = {
  STYLE: { label: '风格问题', color: 'volcano' },
  NON_STYLE: { label: '非风格问题', color: 'default' },
  PARSE_FAILED: { label: '解析失败', color: 'magenta' },
};

interface Props {
  styleId: string;
  /** Current version's description — the diff baseline. */
  currentDescription?: string;
}

export function StyleEvolutionProposals({ styleId, currentDescription }: Props) {
  const { message } = AntApp.useApp();
  const proposals = useStyleProposals(styleId, { status: 'PENDING' });
  const versions = useStyleVersions(styleId);
  const accept = useAcceptProposal(styleId);
  const acceptEdited = useAcceptEditedProposal(styleId);
  const reject = useRejectProposal(styleId);

  const [editing, setEditing] = useState<{ proposal: EvolutionProposal; text: string } | null>(null);
  const [rejecting, setRejecting] = useState<EvolutionProposal | null>(null);
  const [rejectReason, setRejectReason] = useState('');

  if (proposals.isLoading) return <Skeleton active paragraph={{ rows: 3 }} />;
  if (proposals.isError) return <Text type="danger">加载进化建议失败</Text>;

  const pending = proposals.data?.data ?? [];
  if (pending.length === 0) return null; // no open proposals → hide the section

  const candidateDescription = (p: EvolutionProposal): string | undefined => {
    if (!p.proposed_version_id) return undefined;
    return (versions.data ?? []).find((v) => v.id === p.proposed_version_id)?.description;
  };

  const handleAccept = async (p: EvolutionProposal) => {
    try {
      await accept.mutateAsync(p.id);
      void message.success('已采纳，候选已设为当前生效版本');
    } catch (e) {
      void message.error(`采纳失败：${e instanceof Error ? e.message : ''}`);
    }
  };
  const handleAcceptEdited = async () => {
    if (!editing) return;
    try {
      await acceptEdited.mutateAsync({
        proposalId: editing.proposal.id,
        description: editing.text,
      });
      void message.success('已采纳（编辑后）');
      setEditing(null);
    } catch (e) {
      void message.error(`采纳失败：${e instanceof Error ? e.message : ''}`);
    }
  };
  const handleReject = async () => {
    if (!rejecting || !rejectReason.trim()) return;
    try {
      await reject.mutateAsync({ proposalId: rejecting.id, reason: rejectReason });
      void message.success('已驳回，理由已记入进化记忆');
      setRejecting(null);
      setRejectReason('');
    } catch (e) {
      void message.error(`驳回失败：${e instanceof Error ? e.message : ''}`);
    }
  };

  return (
    <Card title="进化建议（待裁决）" style={{ marginBottom: 16 }}>
      <Paragraph type="secondary" style={{ marginBottom: 16 }}>
        返工时系统诊断出的写作风格缺陷与优化候选。认可即进化生效（影响未来所有用此风格的文章）；
        驳回则记入进化记忆，不再重复建议。
      </Paragraph>
      <Space direction="vertical" style={{ width: '100%' }}>
        {pending.map((p) => {
          const rc = ROOT_CAUSE_META[p.root_cause] ?? { label: p.root_cause, color: 'default' };
          const cand = candidateDescription(p);
          return (
            <Card key={p.id} size="small" type="inner">
              <Space style={{ marginBottom: 8 }}>
                <Tag color={rc.color}>{rc.label}</Tag>
                <Text type="secondary">诊断于 {new Date(p.created_at).toLocaleString()}</Text>
              </Space>
              <Paragraph style={{ whiteSpace: 'pre-wrap', marginBottom: 12 }}>
                {p.diagnosis_report}
              </Paragraph>
              {p.root_cause === 'STYLE' && cand !== undefined ? (
                <div style={{ marginBottom: 12 }}>
                  {(() => {
                    const d = diffLines(currentDescription ?? '', cand);
                    return (
                      <Space direction="vertical" style={{ width: '100%' }}>
                        <DiffColumn title="当前描述" rows={d.a} />
                        <DiffColumn title="优化候选" rows={d.b} />
                      </Space>
                    );
                  })()}
                </div>
              ) : null}
              <Space>
                {p.root_cause === 'STYLE' ? (
                  <>
                    <Button type="primary" loading={accept.isPending} onClick={() => handleAccept(p)}>
                      采纳
                    </Button>
                    <Button
                      loading={acceptEdited.isPending}
                      onClick={() => setEditing({ proposal: p, text: cand ?? '' })}
                    >
                      编辑后采纳
                    </Button>
                  </>
                ) : null}
                <Button danger onClick={() => { setRejecting(p); setRejectReason(''); }}>
                  驳回
                </Button>
              </Space>
            </Card>
          );
        })}
      </Space>

      <Modal
        open={editing !== null}
        title="编辑后采纳"
        onCancel={() => setEditing(null)}
        confirmLoading={acceptEdited.isPending}
        onOk={handleAcceptEdited}
        okText="采纳"
        width={720}
      >
        <Input.TextArea
          rows={10}
          value={editing?.text ?? ''}
          onChange={(e) => setEditing((prev) => (prev ? { ...prev, text: e.target.value } : prev))}
        />
      </Modal>
      <Modal
        open={rejecting !== null}
        title="驳回理由（必填，记入进化记忆）"
        onCancel={() => setRejecting(null)}
        confirmLoading={reject.isPending}
        onOk={handleReject}
        okText="驳回"
        okButtonProps={{ danger: true }}
      >
        <Input.TextArea
          rows={4}
          value={rejectReason}
          onChange={(e) => setRejectReason(e.target.value)}
          placeholder="例如：本次是事实/素材问题，与风格无关。"
        />
      </Modal>
    </Card>
  );
}

export default StyleEvolutionProposals;
