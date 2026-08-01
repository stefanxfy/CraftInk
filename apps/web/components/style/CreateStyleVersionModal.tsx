'use client';

import { App as AntApp, Alert, Button, Checkbox, Form, Input, Modal, Space, Typography } from 'antd';
import { useEffect, useState } from 'react';

import { useCreateStyleVersion } from '../../lib/api/hooks';

const { Text } = Typography;
const { TextArea } = Input;

interface Props {
  open: boolean;
  onClose: () => void;
  /** The style GROUP id under which the new version is created. */
  styleId: string;
  /** The style's name (for the modal title). */
  styleName: string;
  /** The current preferred version's description — pre-filled as the
   *  editing base so the user iterates on the style in effect rather
   *  than starting from a blank slate. Undefined when the style has no
   *  current version. */
  baseDescription?: string;
}

/**
 * CreateStyleVersionModal — 手动新建版本(2026-07-30).
 *
 * 与 OptimizeStyleModal 的区别:本组件是**单步纯人工**——不调 LLM,用户
 * 直接在 TextArea 里撰写/编辑文风,提交即落 source='MANUAL' 版本。复用
 * 同一个版本写入口(useCreateStyleVersion → POST /styles/{id}/versions
 * → CreateVersionHandler),后端零改动。
 *
 * 「以当前首选版本为基地」:打开时把当前首选版本的 description 预填进
 * TextArea,方便在生效文风上修改;无当前版本时预填空,提示从零撰写。
 *
 * 默认勾选「同时设为首选」(与 AI 优化一致)——基于当前版本改完通常想
 * 立即生效;用户可取消以仅存为历史版本。
 *
 * 用受控 state 而非 Form 是为了能在打开瞬间预填基地描述(useEffect 监听
 * open),Form.Item 只借用其 label 布局——与 OptimizeStyleModal Step2 同款。
 */
export function CreateStyleVersionModal({
  open,
  onClose,
  styleId,
  styleName,
  baseDescription,
}: Props) {
  const { message } = AntApp.useApp();
  const createVersion = useCreateStyleVersion(styleId);

  // 受控表单状态。
  const [description, setDescription] = useState('');
  const [versionLabel, setVersionLabel] = useState('');
  const [setAsCurrent, setSetAsCurrent] = useState(true);

  // 预填基地:Modal 打开时同步当前首选版本描述 + 复位 label/勾选。
  // 打开期间 baseDescription 不会变(详情页 current_version 不变),所以
  // 实际只在打开瞬间触发一次,不会覆盖用户正在编辑的内容。
  useEffect(() => {
    if (open) {
      setDescription(baseDescription ?? '');
      setVersionLabel('');
      setSetAsCurrent(true);
    }
  }, [open, baseDescription]);

  // 当前版本描述非空时才算「有基地」——空描述(无版本或版本描述为空)
  // 走「从零撰写」提示。
  const hasBase = Boolean(baseDescription && baseDescription.trim());

  const handleConfirm = async () => {
    if (!description.trim()) {
      void message.warning('描述不能为空');
      return;
    }
    if (versionLabel.length > 40) {
      void message.warning('版本标签最长 40 字');
      return;
    }
    try {
      await createVersion.mutateAsync({
        description: description.trim(),
        source: 'MANUAL',
        version_label: versionLabel.trim() || undefined,
        set_as_current: setAsCurrent,
      });
      void message.success(
        setAsCurrent ? '已创建新版本并设为首选' : '已创建新版本（未切换首选）',
      );
      onClose();
    } catch (err) {
      void message.error(`保存失败：${err instanceof Error ? err.message : '未知错误'}`);
    }
  };

  const committing = createVersion.isPending;

  return (
    <Modal
      title={`新建版本 · ${styleName}`}
      open={open}
      onCancel={onClose}
      width={760}
      destroyOnHidden
      footer={[
        <Button key="cancel" onClick={onClose} disabled={committing}>
          取消
        </Button>,
        <Button key="confirm" type="primary" loading={committing} onClick={handleConfirm}>
          确认创建
        </Button>,
      ]}
    >
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <Alert
          type="info"
          showIcon
          message={
            hasBase ? '以当前首选版本为基地，可在其基础上修改' : '当前无首选版本，可直接从零撰写'
          }
          description="确认创建会写入一个新版本（source=手动）。"
        />
        <Form.Item label="风格描述" required>
          <TextArea
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={10}
            style={{ whiteSpace: 'pre-wrap' }}
            placeholder="撰写该版本的写作风格描述，例如：语气克制、句式偏短、多用具体名词……"
          />
        </Form.Item>
        <Form.Item
          label="版本标签（可选）"
          tooltip="给这个版本起个名字，便于在版本列表里识别，例如 手动修订 v2"
        >
          <Input
            value={versionLabel}
            onChange={(e) => setVersionLabel(e.target.value)}
            maxLength={40}
            placeholder="例如：手动修订 v1 / 更克制"
          />
        </Form.Item>
        <Form.Item>
          <Checkbox checked={setAsCurrent} onChange={(e) => setSetAsCurrent(e.target.checked)}>
            同时设为首选版本
          </Checkbox>
          <Text type="secondary" style={{ display: 'block', marginTop: 4, fontSize: 12 }}>
            勾选后，新创建的版本会成为该风格的当前生效版本；不勾选则只保留为历史版本。
          </Text>
        </Form.Item>
      </Space>
    </Modal>
  );
}
