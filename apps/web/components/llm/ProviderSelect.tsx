'use client';

/**
 * T142 / US6 / FR-022a / FR-023: LLM provider selector with connectivity status.
 *
 * Used by the "create task" form and any other place that needs the user
 * to pick a provider. Surfaces:
 *
 *   - Provider display name + model name
 *   - Whether the saved key has ever pinged successfully (last_connected_at)
 *   - Quick "Test now" inline link that hits POST /:id/test
 *
 * Replaces the bare <Select> previously inlined in ``CreateTaskForm``.
 */

import { App as AntApp, Button, Form, Select, Space, Tag, Tooltip } from 'antd';
import { useState } from 'react';

import { useLlmProviders, useTestProvider } from '../../lib/api/hooks';
import type { LlmProviderDto } from '../../types';

export interface ProviderSelectProps {
  /** Form field name (defaults to ``llm_provider_config_id``). */
  name?: string;
  /** Form label. */
  label?: string;
  /** Required validator (set false to skip). */
  required?: boolean;
  /** Disabled while the parent form is submitting. */
  disabled?: boolean;
}

function _formatRelative(iso: string | null | undefined): string {
  if (!iso) return '从未连通';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '从未连通';
  const deltaSec = Math.round((Date.now() - t) / 1000);
  if (deltaSec < 60) return '刚刚连通';
  if (deltaSec < 3600) return `${Math.round(deltaSec / 60)} 分钟前连通`;
  if (deltaSec < 86_400) return `${Math.round(deltaSec / 3600)} 小时前连通`;
  return `${Math.round(deltaSec / 86_400)} 天前连通`;
}

export function ProviderSelect({
  name = 'llm_provider_config_id',
  label = 'LLM 服务商',
  required = true,
  disabled,
}: ProviderSelectProps) {
  const providers = useLlmProviders();
  const test = useTestProvider();
  const { message } = AntApp.useApp();
  const form = Form.useFormInstance();
  const fieldValue = Form.useWatch(name);
  const [testingId, setTestingId] = useState<string | null>(null);

  const list = providers.data ?? [];

  // Defensive binding: do NOT rely on AntD `Form.Item` cloneElement-injection
  // (which only fires for a single React-element child). We control the Select
  // ourselves via `Form.useFormInstance()` + `useWatch` and write through
  // `form.setFieldsValue` so the parent form state is updated synchronously,
  // regardless of how AntD decides to wire its internal `mergedControl`.
  const handleChange = (value: string) => {
    form.setFieldsValue({ [name]: value });
    void form.validateFields([name]).catch(() => {
      // intentionally swallowed: validation rejection is communicated via the
      // Form.Item error UI, no toast needed.
    });
  };

  return (
    <Form.Item
      name={name}
      label={label}
      rules={required ? [{ required: true, message: '请选择 LLM 服务商' }] : []}
      extra="选中的服务商会在该任务运行时使用。点击「测试」可立即验证连通性。"
    >
      <Select
        showSearch
        optionFilterProp="label"
        optionLabelProp="label"
        value={fieldValue}
        onChange={handleChange}
        placeholder={list.length === 0 ? '请先到 设置 → LLM 服务商 创建' : '选择一个服务商'}
        disabled={disabled || list.length === 0 || providers.isLoading}
        loading={providers.isLoading}
        notFoundContent={
          <span>
            尚未配置 LLM 服务商,
            <Button type="link" size="small" style={{ padding: 0 }} href="/settings/llm">
              去创建 →
            </Button>
          </span>
        }
        options={list.map((p) => ({
          value: p.id,
          label: `${p.display_name} · ${p.model_name}`,
          provider: p,
        }))}
        optionRender={(option) => {
          const p = option.data.provider as LlmProviderDto;
          const isConnected = !!p.last_connected_at;
          const isTesting = testingId === p.id && test.isPending;
          return (
            <Space size={6} style={{ width: '100%', justifyContent: 'space-between' }}>
              <Space size={4}>
                <span>{option.label}</span>
                {isConnected ? (
                  <Tooltip title={_formatRelative(p.last_connected_at)}>
                    <Tag color="success" style={{ marginInlineStart: 0 }}>
                      连通
                    </Tag>
                  </Tooltip>
                ) : (
                  <Tag color="warning" style={{ marginInlineStart: 0 }}>
                    未验证
                  </Tag>
                )}
              </Space>
              <Button
                type="link"
                size="small"
                loading={isTesting}
                onClick={async (e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setTestingId(p.id);
                  try {
                    const res = await test.mutateAsync(p.id);
                    if (res.ok) void message.success('连通正常');
                    else void message.error(`连通失败:${res.message ?? '未知'}`);
                  } finally {
                    setTestingId(null);
                  }
                }}
              >
                测试
              </Button>
            </Space>
          );
        }}
      />
    </Form.Item>
  );
}

export default ProviderSelect;