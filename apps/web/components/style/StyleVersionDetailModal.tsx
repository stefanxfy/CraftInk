'use client';

/**
 * StyleVersionDetailModal — 单版本详情查看(2026-07-29 增量).
 *
 * 用户反馈:之前版本列表里 description 用 ``<Paragraph ellipsis rows={3}
 * expandable>``,长文点击「展开」后没办法再「折叠」回短预览,占位一长,
 * 列表被撑得很高。改为:列表行只显示 2 行 CSS 截断的预览 + 行动区的
 * 「详情」按钮,点击弹本 Modal 看完整描述与元数据。
 *
 * Modal 内容:
 *   - version_label + 来源 tag + 「当前首选」badge
 *   - 创建时间 / 创建者 / 版本 ID
 *   - 完整 ``description``(``white-space: pre-wrap``,``max-height`` 滚动)
 *
 * 没有写操作——纯查看,所以不接 mutation。父组件已经持有完整版本数组,
 * 这里只接收单个 ``version`` 对象,避免重复请求。
 */
import { Descriptions, Divider, Modal, Tag, Typography } from 'antd';

import type { WritingStyleVersion } from '../../types';

const { Text } = Typography;

interface Props {
  open: boolean;
  onClose: () => void;
  /** 被查看的版本;null 时 Modal 不渲染任何内容(防止 race 闪空)。 */
  version: WritingStyleVersion | null;
  /** 是否为该风格的当前首选版本,用于展示 badge。父组件已权威比对。 */
  isCurrent: boolean;
}

const SOURCE_LABELS: Record<WritingStyleVersion['source'], { label: string; color: string }> = {
  MANUAL: { label: '手动', color: 'blue' },
  AI: { label: 'AI 优化', color: 'purple' },
  EXTRACTED: { label: '提取', color: 'cyan' },
};

export function StyleVersionDetailModal({ open, onClose, version, isCurrent }: Props) {
  return (
    <Modal
      title={version ? `版本详情: ${version.version_label || '未命名版本'}` : '版本详情'}
      open={open}
      onCancel={onClose}
      footer={null}
      width={760}
      destroyOnHidden
    >
      {version ? (
        <>
          <Descriptions size="small" column={1} bordered>
            <Descriptions.Item label="版本标签">
              {version.version_label || (
                <Text type="secondary">未命名版本</Text>
              )}
            </Descriptions.Item>
            <Descriptions.Item label="来源">
              <Tag
                color={(SOURCE_LABELS[version.source] ?? { color: 'default' }).color}
              >
                {(SOURCE_LABELS[version.source] ?? { label: version.source }).label}
              </Tag>
            </Descriptions.Item>
            {isCurrent ? (
              <Descriptions.Item label="状态">
                <Tag color="green">当前首选</Tag>
              </Descriptions.Item>
            ) : null}
            <Descriptions.Item label="创建时间">
              {new Date(version.created_at).toLocaleString()}
            </Descriptions.Item>
            {version.created_by ? (
              <Descriptions.Item label="创建者">
                <Text code style={{ fontSize: 12 }}>
                  {version.created_by}
                </Text>
              </Descriptions.Item>
            ) : null}
            <Descriptions.Item label="版本 ID">
              <Text code style={{ fontSize: 12 }}>
                {version.id}
              </Text>
            </Descriptions.Item>
          </Descriptions>

          <Divider style={{ margin: '16px 0 12px' }}>风格描述</Divider>

          <div
            style={{
              whiteSpace: 'pre-wrap',
              maxHeight: 360,
              overflow: 'auto',
              background: 'rgba(0,0,0,0.02)',
              padding: 12,
              borderRadius: 6,
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              fontSize: 13,
              lineHeight: 1.6,
            }}
          >
            {version.description || (
              <Text type="secondary">(该版本的描述为空)</Text>
            )}
          </div>
        </>
      ) : null}
    </Modal>
  );
}
