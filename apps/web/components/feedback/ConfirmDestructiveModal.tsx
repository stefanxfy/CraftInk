'use client';

import { Modal, Typography } from 'antd';
import { useUiStore } from '../../stores';

const { Text } = Typography;

/**
 * Centerpiece destructive-confirmation modal. Driven by `useUiStore.destructivePrompt`
 * — set it via `useUiStore.confirmDestructive(id, label, onConfirm)`. Confirming
 * fires the supplied callback. Works for cancel-task / archive-material /
 * style-version delete / provider delete across the app.
 */
export function ConfirmDestructiveModal() {
  const prompt = useUiStore((s) => s.destructivePrompt);
  const dismiss = useUiStore((s) => s.dismissDestructive);

  return (
    <Modal
      title="请确认此操作"
      open={prompt !== null}
      okText="确认执行"
      okButtonProps={{ danger: true }}
      cancelText="取消"
      onOk={() => {
        prompt?.onConfirm();
        dismiss();
      }}
      onCancel={dismiss}
      destroyOnHidden
    >
      <Text>
        你即将执行不可撤销操作：<Text strong>{prompt?.label ?? ''}</Text>
        <br />
        确认后将无法回滚。建议先保存需要保留的副本。
      </Text>
    </Modal>
  );
}
