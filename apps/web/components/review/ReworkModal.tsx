'use client';

/**
 * T149 / US7 / FR-017: rework confirmation modal.
 *
 * Extracted from ReviewPanel so the review form and the rework click are
 * decoupled. The reviewer hits "Request rework" → this modal asks for:
 *   - Suggested reflection rounds (1..5)
 *   - Free-form rework suggestion (≥5 chars)
 * On submit:
 *   - POST /article-versions/{id}/rework → new TaskRun with run_index+1
 *   - Old run is preserved (history stays queryable, T150)
 *
 * The modal intentionally blocks until both fields are filled — this is
 * a destructive-ish action that costs another full reflection cycle.
 */

import { App as AntApp, Button, Form, Input, InputNumber, Modal, Radio, Space, Typography } from 'antd';
import { useState } from 'react';

import { useRequestRework } from '../../lib/api/hooks';

const { Text, Paragraph } = Typography;

interface FormShape {
  rework_suggestion: string;
  requested_reflection_rounds: number;
  /** inherit = 沿用任务设置 (不传);once = 强制一次性;react = 强制分段。 */
  paragraph_mode: 'inherit' | 'once' | 'react';
}

export interface ReworkModalProps {
  versionId: string;
  /** Provided so the parent can disable / hide the trigger when the
   *  task is not in WAITING_REVIEW. */
  taskStatus: string;
  /** Optional convenience trigger button (defaults to a plain button). */
  trigger?: React.ReactNode;
}

export function ReworkModal({ versionId, taskStatus, trigger }: ReworkModalProps) {
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<FormShape>();
  const requestRework = useRequestRework(versionId);
  const { message } = AntApp.useApp();

  const disabled = taskStatus !== 'WAITING_REVIEW';

  const onSubmit = async (values: FormShape) => {
    const body: {
      requested_reflection_rounds: number;
      rework_suggestion: string;
      paragraph_mode?: boolean;
    } = {
      requested_reflection_rounds: values.requested_reflection_rounds,
      rework_suggestion: values.rework_suggestion,
    };
    // inherit = 沿用任务当前设置 (不传 → 后端不覆盖);once/react 显式切换。
    if (values.paragraph_mode === 'once') body.paragraph_mode = false;
    else if (values.paragraph_mode === 'react') body.paragraph_mode = true;
    await requestRework.mutateAsync(body, {
      onSuccess: () => {
        void message.success('已发起返工，进入新一轮反思 / 重写');
        setOpen(false);
        form.resetFields();
      },
      onError: (err) => {
        void message.error(`返工失败：${err.message}`);
      },
    });
  };

  return (
    <>
      {trigger ?? (
        <Button danger disabled={disabled} onClick={() => setOpen(true)}>
          申请返工
        </Button>
      )}
      <Modal
        open={open}
        onCancel={() => setOpen(false)}
        title="申请返工"
        confirmLoading={requestRework.isPending}
        onOk={() => form.submit()}
        okText="确认返工"
        cancelText="取消"
        okButtonProps={{ danger: true }}
      >
        <Paragraph type="secondary">
          返工会基于当前文章版本创建一个新的运行（<code>run_index + 1</code>），
          旧运行与历史不会被覆盖，可在「运行历史」中查看（FR-017）。
        </Paragraph>
        <Form<FormShape>
          form={form}
          layout="vertical"
          initialValues={{ requested_reflection_rounds: 3, paragraph_mode: 'inherit' }}
          onFinish={onSubmit}
        >
          <Form.Item
            name="requested_reflection_rounds"
            label="本轮反思轮数"
            rules={[{ required: true, type: 'number', min: 1, max: 5, message: '请输入 1..5 之间的整数' }]}
            extra="最高 5 轮；轮数越多成本越高，请按需设置。"
          >
            <InputNumber min={1} max={5} style={{ width: 120 }} />
          </Form.Item>

          <Form.Item
            name="paragraph_mode"
            label="输出方式"
            tooltip="默认沿用任务设置;可选择本次返工切换为一次性或分段。"
          >
            <Radio.Group>
              <Radio value="inherit">沿用任务设置</Radio>
              <Radio value="once">一次性整篇</Radio>
              <Radio value="react">分段生成</Radio>
            </Radio.Group>
          </Form.Item>

          <Form.Item
            name="rework_suggestion"
            label="返工建议"
            rules={[
              { required: true, message: '请填写返工建议' },
              { min: 5, message: '请补充至少 5 个字的具体建议' },
              { max: 2000, message: '返工建议不超过 2000 字' },
            ]}
            extra="例如：「第二段事实需要补充材料支持，建议添加相关素材内容。」"
          >
            <Input.TextArea rows={4} placeholder="请描述具体需要改进的部分，AI 会基于此进行下一轮反思。" />
          </Form.Item>
        </Form>

        <Space style={{ marginTop: 8 }}>
          <Text type="warning" style={{ fontSize: 12 }}>
            注意：返工会消耗新的 Token 与运行时间。
          </Text>
        </Space>
      </Modal>
    </>
  );
}

export default ReworkModal;