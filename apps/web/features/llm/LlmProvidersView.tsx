'use client';

import {
  Alert,
  App as AntApp,
  Button,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Select,
  Skeleton,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd';
import { useEffect, useState } from 'react';

import {
  useCreateProvider,
  useDeleteProvider,
  useLlmPresets,
  useLlmProviders,
  useTestProvider,
  useUpdateProvider,
} from '../../lib/api/hooks';
import { useUiStore } from '../../stores';
import type {
  CreateLlmProviderInput,
  LlmPresetKey,
  LlmProviderDto,
  UpdateLlmProviderInput,
} from '../../types';
import { ApiKeyInput } from '../../components/llm/ApiKeyInput';

const { Title, Text } = Typography;

const PRESET_LABELS: Record<LlmPresetKey, string> = {
  MINIMAX: 'minmax',
  GLM: 'GLM (智谱)',
  CUSTOM: '自定义 (OpenAI 兼容)',
};

const presetLabel = (v?: LlmPresetKey | null): string => (v ? PRESET_LABELS[v] ?? v : '—');

interface FormShape {
  display_name: string;
  preset_key: LlmPresetKey;
  base_url: string;
  api_key: string;
  model_name: string;
  temperature: number;
  max_tokens: number;
  timeout_seconds: number;
  allow_private_network: boolean;
}

type DrawerMode = 'create' | 'edit' | null;

export function LlmProvidersView() {
  const list = useLlmProviders();
  const presets = useLlmPresets();
  const create = useCreateProvider();
  const update = useUpdateProvider();
  const remove = useDeleteProvider();
  const test = useTestProvider();
  const [mode, setMode] = useState<DrawerMode>(null);
  const [editing, setEditing] = useState<LlmProviderDto | null>(null);
  const [detail, setDetail] = useState<LlmProviderDto | null>(null);
  const [form] = Form.useForm<FormShape>();
  const { message } = AntApp.useApp();
  const confirm = useUiStore((s) => s.confirmDestructive);

  // Prefill the form when entering edit mode; reset on close.
  useEffect(() => {
    if (mode === 'edit' && editing) {
      form.setFieldsValue({
        display_name: editing.display_name,
        preset_key: (editing.preset_key ?? 'CUSTOM') as LlmPresetKey,
        base_url: editing.base_url,
        api_key: '',
        model_name: editing.model_name,
        temperature: editing.temperature,
        max_tokens: editing.max_tokens,
        timeout_seconds: editing.timeout_seconds,
        allow_private_network: editing.allow_private_network,
      });
    } else if (mode === 'create') {
      form.resetFields();
    }
  }, [mode, editing, form]);

  if (list.isLoading || presets.isLoading) return <Skeleton active paragraph={{ rows: 5 }} />;

  const closeDrawer = () => {
    setMode(null);
    setEditing(null);
    form.resetFields();
  };

  const handleFinish = (values: FormShape) => {
    if (mode === 'edit' && editing) {
      const payload: UpdateLlmProviderInput = {
        display_name: values.display_name,
        base_url: values.base_url,
        model_name: values.model_name,
        temperature: values.temperature,
        max_tokens: values.max_tokens,
        timeout_seconds: values.timeout_seconds,
        allow_private_network: values.allow_private_network,
      };
      // Only send api_key when the user typed a replacement — omitting it keeps
      // the existing encrypted key (see UpdateProviderBody on the backend).
      if (values.api_key) payload.api_key = values.api_key;
      update.mutate(
        { id: editing.id, input: payload },
        {
          onSuccess: () => {
            void message.success('已更新');
            closeDrawer();
          },
          onError: (err) => void message.error(`更新失败：${err.message}`),
        },
      );
      return;
    }

    const payload: CreateLlmProviderInput = values;
    create.mutate(payload, {
      onSuccess: () => {
        void message.success('已保存');
        closeDrawer();
      },
      onError: (err) => void message.error(`保存失败：${err.message}`),
    });
  };

  const isEdit = mode === 'edit';

  return (
    <div>
      <Space style={{ marginBottom: 16, justifyContent: 'space-between', width: '100%' }}>
        <Title level={3} style={{ margin: 0 }}>
          LLM 服务商
        </Title>
        <Button type="primary" onClick={() => setMode('create')}>
          + 添加服务商
        </Button>
      </Space>

      <Text type="secondary">
        支持 <Tag color="magenta">minmax</Tag> 与 <Tag color="geekblue">GLM</Tag> 两个预设，并允许自填 URL / API Key / 模型名。
        API Key 通过 AES-GCM 加密入库（FR-026），界面只显示掩码。
      </Text>

      <Table
        rowKey="id"
        style={{ marginTop: 16 }}
        loading={list.isFetching}
        columns={[
          { title: '名称', dataIndex: 'display_name', key: 'display_name' },
          {
            title: '预设',
            dataIndex: 'preset_key',
            key: 'preset_key',
            render: (v: LlmPresetKey | null) => <Tag>{presetLabel(v)}</Tag>,
          },
          { title: '模型', dataIndex: 'model_name', key: 'model_name' },
          {
            title: 'API Key',
            dataIndex: 'api_key_masked',
            key: 'api_key_masked',
            render: (v: string) => <code>{v}</code>,
          },
          {
            title: '最近连通',
            dataIndex: 'last_connected_at',
            key: 'last_connected_at',
            render: (v: string | null) => (v ? new Date(v).toLocaleString('zh-CN') : '—'),
          },
          {
            title: '操作',
            key: 'actions',
            render: (_, record) => (
              <Space size={4}>
                <Button type="link" size="small" onClick={() => setDetail(record)}>
                  查看详情
                </Button>
                <Button
                  type="link"
                  size="small"
                  onClick={async () => {
                    const res = await test.mutateAsync(record.id);
                    void (res.ok ? message.success('连通正常') : message.error(`连通失败：${res.message}`));
                  }}
                >
                  测试连通
                </Button>
                <Button
                  type="link"
                  size="small"
                  onClick={() => {
                    setEditing(record);
                    setMode('edit');
                  }}
                >
                  编辑
                </Button>
                <Button
                  type="link"
                  danger
                  size="small"
                  onClick={() =>
                    confirm(`provider-${record.id}`, `删除服务商：${record.display_name}`, () =>
                      remove.mutate(record.id),
                    )
                  }
                >
                  删除
                </Button>
              </Space>
            ),
          },
        ]}
        dataSource={list.data ?? []}
        pagination={false}
        locale={{ emptyText: <Empty description="尚未配置 LLM 服务商" /> }}
      />

      {/* 查看详情 — read-only */}
      <Drawer
        open={detail !== null}
        onClose={() => setDetail(null)}
        title="服务商详情"
        width={520}
        footer={
          <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
            <Button
              type="primary"
              onClick={() => {
                if (detail) {
                  setEditing(detail);
                  setMode('edit');
                  setDetail(null);
                }
              }}
            >
              编辑
            </Button>
            <Button onClick={() => setDetail(null)}>关闭</Button>
          </Space>
        }
      >
        {detail && (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="显示名称">{detail.display_name}</Descriptions.Item>
            <Descriptions.Item label="预设">
              <Tag>{presetLabel(detail.preset_key)}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="Base URL">
              <code>{detail.base_url}</code>
            </Descriptions.Item>
            <Descriptions.Item label="模型名">{detail.model_name}</Descriptions.Item>
            <Descriptions.Item label="API Key">
              <code>{detail.api_key_masked}</code>
            </Descriptions.Item>
            <Descriptions.Item label="Temperature">{detail.temperature}</Descriptions.Item>
            <Descriptions.Item label="Max Tokens">{detail.max_tokens}</Descriptions.Item>
            <Descriptions.Item label="Timeout (秒)">{detail.timeout_seconds}</Descriptions.Item>
            <Descriptions.Item label="允许访问内网/loopback">
              <Tag color={detail.allow_private_network ? 'orange' : 'default'}>
                {detail.allow_private_network ? '允许' : '禁止'}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="状态">
              <Tag color={detail.is_active ? 'green' : 'default'}>
                {detail.is_active ? '启用' : '停用'}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="最近连通">
              {detail.last_connected_at
                ? new Date(detail.last_connected_at).toLocaleString('zh-CN')
                : '—'}
            </Descriptions.Item>
          </Descriptions>
        )}
      </Drawer>

      {/* 添加 / 编辑 */}
      <Drawer
        open={mode !== null}
        onClose={closeDrawer}
        title={isEdit ? '编辑 LLM 服务商' : '添加 LLM 服务商'}
        width={520}
        footer={
          <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
            <Button onClick={closeDrawer}>取消</Button>
            <Button
              type="primary"
              loading={isEdit ? update.isPending : create.isPending}
              onClick={() => form.submit()}
            >
              保存
            </Button>
          </Space>
        }
      >
        <Form<FormShape>
          form={form}
          layout="vertical"
          initialValues={{
            preset_key: 'MINIMAX',
            temperature: 0.7,
            max_tokens: 2048,
            timeout_seconds: 60,
            allow_private_network: false,
          }}
          onFinish={handleFinish}
        >
          <Form.Item name="display_name" label="显示名称" rules={[{ required: true, max: 120 }]}>
            <Input placeholder="例如：minmax-生产" />
          </Form.Item>

          <Form.Item name="preset_key" label="预设" rules={[{ required: true }]}>
            <Select
              disabled={isEdit}
              options={[
                ...((presets.data ?? []).map((p) => ({
                  value: p.key,
                  label: `${PRESET_LABELS[p.key as LlmPresetKey] ?? p.key} · 默认 ${p.default_model}`,
                }))),
                { value: 'CUSTOM', label: '自定义 (OpenAI 兼容)' },
              ]}
            />
          </Form.Item>
          {isEdit && (
            <Text type="secondary" style={{ display: 'block', marginTop: -12, marginBottom: 16, fontSize: 12 }}>
              预设不可修改。如需更换预设，请新建服务商。
            </Text>
          )}

          <Form.Item
            name="base_url"
            label="Base URL"
            rules={[{ required: true, type: 'url', message: '请输入合法的 http(s) URL' }]}
          >
            <Input placeholder="https://api.openai.com/v1" />
          </Form.Item>

          {/* T141: ApiKeyInput owns the encryption-aware UX (password input
              on create, masked display on edit). */}
          <ApiKeyInput
            name="api_key"
            placeholder="sk-..."
            masked={isEdit ? editing?.api_key_masked : undefined}
          />

          <Form.Item name="model_name" label="模型名" rules={[{ required: true }]}>
            <Input placeholder="minimax-text-01 / glm-4-plus / 自定义" />
          </Form.Item>

          <Form.Item name="temperature" label="Temperature">
            <InputNumber min={0} max={2} step={0.1} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="max_tokens" label="Max Tokens">
            <InputNumber min={8} max={32_768} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="timeout_seconds" label="Timeout (秒)">
            <InputNumber min={1} max={600} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="allow_private_network" label="允许访问内网/loopback" valuePropName="checked">
            <Switch />
          </Form.Item>

          <Alert
            type="warning"
            showIcon
            message="私密网络访问"
            description="开启后允许该服务商访问内网（如本地代理、私有部署）。请仅对受信来源开启。"
          />
        </Form>
      </Drawer>
    </div>
  );
}
