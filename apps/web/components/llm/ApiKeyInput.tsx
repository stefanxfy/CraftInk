'use client';

/**
 * T141 / US6 / FR-026: API Key input with display-mask.
 *
 * After save, the backend returns the key as `api_key_masked`
 * (e.g. ``sk-***sdf``) — this component renders that in a read-only Tag
 * so users can confirm which key is on file without retyping. On the
 * create / edit drawer we still accept the password input for the new
 * plaintext key; we never display the saved plaintext.
 */

import { Button, Form, Input, Space, Tag, Tooltip, Typography } from 'antd';
import { useState } from 'react';

const { Text } = Typography;

export interface ApiKeyInputProps {
  /** Existing masked key from the server. When provided, we render a
   *  read-only Tag and only show the input on demand. */
  masked?: string;
  /** Form field name when used inside `<Form.Item>`. */
  name?: string;
  /** Custom placeholder for the password input. */
  placeholder?: string;
  /** Disable the input (e.g. when the surrounding form is read-only). */
  disabled?: boolean;
}

export function ApiKeyInput({
  masked,
  name = 'api_key',
  placeholder = 'sk-...',
  disabled,
}: ApiKeyInputProps) {
  const [editing, setEditing] = useState<boolean>(!masked);

  if (masked && !editing) {
    return (
      <Form.Item label="API Key">
        <Space>
          <Tooltip title="已保存的密钥不会在前端明文显示。点击「替换」可录入新密钥。">
            <Tag color="default" style={{ fontFamily: 'monospace' }}>
              {masked}
            </Tag>
          </Tooltip>
          <Button
            type="link"
            size="small"
            style={{ padding: 0, fontSize: 12 }}
            aria-label="替换 API Key"
            onClick={() => setEditing(true)}
          >
            替换
          </Button>
        </Space>
        <div style={{ marginTop: 4 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            提交新值会重新加密并覆盖旧值。
          </Text>
        </div>
      </Form.Item>
    );
  }

  return (
    <Form.Item
      name={name}
      label={masked ? '替换 API Key' : 'API Key'}
      rules={[
        { required: !masked, message: '请输入 API Key' },
        { min: 8, message: '至少 8 个字符' },
        { max: 512, message: '不超过 512 个字符' },
      ]}
      extra={
        masked
          ? '新值会覆盖旧值,旧密钥立即失效。'
          : '保存在后端时按 FR-026 用 AES-GCM 加密,前端不会留明文。'
      }
    >
      <Input.Password
        placeholder={placeholder}
        autoComplete="off"
        disabled={disabled}
        onBlur={() => {
          // If user typed nothing and we're in "replace" mode, snap back to masked view.
          // AntD's Form keeps the value; we only toggle the local UI state here.
        }}
      />
    </Form.Item>
  );
}

export default ApiKeyInput;