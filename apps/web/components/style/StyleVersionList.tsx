'use client';

import { App as AntApp, Badge, Button, Card, Empty, List, Popconfirm, Skeleton, Space, Tag, Typography } from 'antd';
import { useState } from 'react';

import {
  useDeleteStyleVersion,
  useSetCurrentVersion,
  useStyleVersions,
} from '../../lib/api/hooks';
import type { WritingStyleVersion } from '../../types';
import { StyleVersionDetailModal } from './StyleVersionDetailModal';
import { StyleVersionDiffModal } from './StyleVersionDiffModal';

const { Text } = Typography;

interface Props {
  /** The style GROUP id whose versions we list. */
  styleId: string;
  /** The style's current version pointer — used to render the "current"
   *  badge. Passed from the parent (which already has the detail loaded)
   *  so this component doesn't refetch the whole detail. */
  currentVersionId: string | null;
}

const SOURCE_LABELS: Record<WritingStyleVersion['source'], { label: string; color: string }> = {
  MANUAL: { label: '手动', color: 'blue' },
  AI: { label: 'AI 优化', color: 'purple' },
  EXTRACTED: { label: '提取', color: 'cyan' },
};

/**
 * StyleVersionList (2026-07-29 reversal).
 *
 * Lists a style's versions newest-first. Per-row affordances depend on
 * whether the row is the current one:
 *
 *   - Current version: shows a "当前首选" badge; the 删除 button is
 *     DISABLED (server-side Layer-4 guard would 409 anyway — disabling
 *     client-side avoids a round-trip + gives instant feedback).
 *   - Non-current version: shows 设为首选 + 删除.
 *
 * Delete is a guarded mutation: the server's 5-layer guard returns
 * 404/409 with friendly messages (e.g. "被任务引用,快照不可变"), surfaced
 * here via the catch. We do NOT pre-validate on the client because the
 * task-referencing state is server-authoritative — the version could be
 * pinned by a task created in another tab.
 */
export function StyleVersionList({ styleId, currentVersionId }: Props) {
  const { message } = AntApp.useApp();
  const versionsQuery = useStyleVersions(styleId);
  const setCurrent = useSetCurrentVersion(styleId);
  const deleteVersion = useDeleteStyleVersion(styleId);

  // Track the version a confirm dialog is open for, so we don't stack
  // multiple Popconfirms when the list is long.
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<string | null>(null);
  // 版本对比:点「对比」的那一行作为基准版本;null = diff Modal 关闭。
  const [diffBaseId, setDiffBaseId] = useState<string | null>(null);
  // 详情查看:点「详情」的那一行;null = 详情 Modal 关闭。
  const [detailVersionId, setDetailVersionId] = useState<string | null>(null);

  if (versionsQuery.isLoading) {
    return <Skeleton active paragraph={{ rows: 6 }} />;
  }
  if (versionsQuery.isError) {
    return (
      <Empty description="无法加载版本列表">
        <Button onClick={() => versionsQuery.refetch()}>重试</Button>
      </Empty>
    );
  }

  const versions = versionsQuery.data ?? [];

  if (versions.length === 0) {
    return (
      <Empty description="该风格还没有任何版本" style={{ padding: '24px 0' }} />
    );
  }

  const handleSetCurrent = async (versionId: string) => {
    try {
      await setCurrent.mutateAsync(versionId);
      void message.success('已设为首选版本');
    } catch (err) {
      void message.error(`切换失败：${err instanceof Error ? err.message : '未知错误'}`);
    }
  };

  const handleDelete = async (versionId: string) => {
    setConfirmingDeleteId(null);
    try {
      await deleteVersion.mutateAsync(versionId);
      void message.success('版本已删除');
    } catch (err) {
      void message.error(`删除失败：${err instanceof Error ? err.message : '未知错误'}`);
    }
  };

  return (
    <Card title="版本历史" size="small">
      <List
        dataSource={versions}
        rowKey={(v) => v.id}
        renderItem={(version) => {
          const isCurrent = version.id === currentVersionId;
          const sourceMeta = SOURCE_LABELS[version.source] ?? {
            label: version.source,
            color: 'default',
          };
          return (
            <List.Item
              actions={[
                // 查看完整版本详情(text preview only 2 行;完整正文进 Modal)。
                <Button
                  key="detail"
                  size="small"
                  type="link"
                  onClick={() => setDetailVersionId(version.id)}
                >
                  详情
                </Button>,
                // 版本对比:至少 2 个版本才有意义(只有 1 个版本时禁用)。
                <Button
                  key="diff"
                  size="small"
                  type="link"
                  disabled={versions.length < 2}
                  onClick={() => setDiffBaseId(version.id)}
                >
                  对比
                </Button>,
                isCurrent ? (
                  <Badge key="current" status="processing" text="当前首选" />
                ) : (
                  <Button
                    key="set-current"
                    size="small"
                    type="link"
                    loading={setCurrent.isPending}
                    onClick={() => handleSetCurrent(version.id)}
                  >
                    设为首选
                  </Button>
                ),
                <Popconfirm
                  key="delete"
                  title="删除该版本？"
                  description={
                    isCurrent
                      ? '当前首选版本不能删除，请先切换到其他版本。'
                      : '删除后不可恢复。如果该版本被某个任务引用，将无法删除。'
                  }
                  okText="删除"
                  okButtonProps={{ danger: !isCurrent, disabled: isCurrent }}
                  cancelText="取消"
                  open={confirmingDeleteId === version.id}
                  onOpenChange={(open) =>
                    setConfirmingDeleteId(open ? version.id : null)
                  }
                  onConfirm={() => handleDelete(version.id)}
                  disabled={isCurrent}
                >
                  <Button
                    size="small"
                    type="link"
                    danger
                    disabled={isCurrent}
                    loading={
                      deleteVersion.isPending && confirmingDeleteId === version.id
                    }
                  >
                    删除
                  </Button>
                </Popconfirm>,
              ]}
            >
              <List.Item.Meta
                title={
                  <Space size={8}>
                    <Text strong>
                      {version.version_label || '未命名版本'}
                    </Text>
                    <Tag color={sourceMeta.color}>{sourceMeta.label}</Tag>
                    {isCurrent ? <Tag color="green">首选</Tag> : null}
                  </Space>
                }
                description={
                  <Space direction="vertical" size={4} style={{ width: '100%' }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {new Date(version.created_at).toLocaleString()}
                      {version.created_by ? ` · 创建者 ${version.created_by.slice(0, 8)}` : ''}
                    </Text>
                    {/* 行内只显示 2 行 CSS 截断预览(无 antd 展开折叠按钮——点击
                        行末的「详情」按钮弹 Modal 看完整文本),避免长版本把
                        列表撑得很高。长 description 用 ``white-space: pre-wrap``
                        保留换行,纯 CSS 两行截断。 */}
                    <div
                      style={{
                        marginBottom: 0,
                        whiteSpace: 'pre-wrap',
                        display: '-webkit-box',
                        WebkitLineClamp: 2,
                        WebkitBoxOrient: 'vertical',
                        overflow: 'hidden',
                        wordBreak: 'break-word',
                        fontSize: 13,
                        lineHeight: 1.6,
                        color: '#595959',
                      }}
                    >
                      {version.description || (
                        <Text type="secondary">(无描述)</Text>
                      )}
                    </div>
                  </Space>
                }
              />
            </List.Item>
          );
        }}
      />
      <StyleVersionDiffModal
        open={diffBaseId !== null}
        onClose={() => setDiffBaseId(null)}
        versions={versions}
        baseVersionId={diffBaseId}
      />
      <StyleVersionDetailModal
        open={detailVersionId !== null}
        onClose={() => setDetailVersionId(null)}
        version={
          detailVersionId
            ? (versions.find((v) => v.id === detailVersionId) ?? null)
            : null
        }
        isCurrent={detailVersionId === currentVersionId}
      />
    </Card>
  );
}
