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
  LlmModality,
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

const MODALITY_OPTIONS: { value: LlmModality; label: string; color: string }[] = [
  { value: 'TEXT', label: '文本', color: 'blue' },
  { value: 'IMAGE', label: '图像', color: 'green' },
  { value: 'VIDEO', label: '视频', color: 'orange' },
  { value: 'AUDIO', label: '语音', color: 'purple' },
];

const modalityColor = (m: LlmModality): string =>
  MODALITY_OPTIONS.find((o) => o.value === m)?.color ?? 'default';

const modalityLabel = (m: LlmModality): string =>
  MODALITY_OPTIONS.find((o) => o.value === m)?.label ?? m;

const ASPECT_RATIOS = ['1:1', '16:9', '4:3', '3:2', '2:3', '3:4', '9:16', '21:9'];

// Flat form shape — TEXT/IMAGE settings fields live at the top level and are
// gathered into `settings` by modality in handleFinish.
interface FormShape {
  display_name: string;
  preset_key: LlmPresetKey;
  modality: LlmModality;
  base_url: string;
  api_key: string;
  model_name: string;
  models: string[];
  // TEXT settings
  temperature?: number;
  max_tokens?: number;
  thinking_enabled?: boolean;
  timeout_seconds?: number;
  // IMAGE settings
  aspect_ratio?: string;
  response_format?: string;
  n?: number;
  allow_private_network: boolean;
}

type DrawerMode = 'create' | 'edit' | null;

/** Gather flat TEXT/IMAGE form fields into a settings dict by modality. */
function buildSettings(values: FormShape): Record<string, unknown> {
  const s: Record<string, unknown> = {};
  if (values.modality === 'TEXT') {
    s.temperature = values.temperature ?? 0.7;
    s.max_tokens = values.max_tokens ?? 2048;
    s.thinking_enabled = values.thinking_enabled ?? true;
    s.timeout_seconds = values.timeout_seconds ?? 60;
  } else if (values.modality === 'IMAGE') {
    if (values.aspect_ratio) s.aspect_ratio = values.aspect_ratio;
    s.response_format = values.response_format ?? 'url';
    s.n = values.n ?? 1;
  }
  return s;
}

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

  const formModality = Form.useWatch('modality', form);

  useEffect(() => {
    if (mode === 'edit' && editing) {
      const s = (editing.settings ?? {}) as Record<string, unknown>;
      form.setFieldsValue({
        display_name: editing.display_name,
        preset_key: (editing.preset_key ?? 'CUSTOM') as LlmPresetKey,
        modality: (editing.modality ?? 'TEXT') as LlmModality,
        base_url: editing.base_url,
        api_key: '',
        model_name: editing.model_name,
        models: editing.models ?? [],
        temperature: s.temperature as number | undefined,
        max_tokens: s.max_tokens as number | undefined,
        thinking_enabled: s.thinking_enabled as boolean | undefined,
        timeout_seconds: s.timeout_seconds as number | undefined,
        aspect_ratio: s.aspect_ratio as string | undefined,
        response_format: (s.response_format as string | undefined) ?? 'url',
        n: s.n as number | undefined,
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
    const models = (values.models ?? []).filter((m) => m && m.trim());
    const settings = buildSettings(values);
    const base = {
      base_url: values.base_url,
      model_name: values.model_name.trim(),
      models,
      settings,
      allow_private_network: values.allow_private_network,
    };

    if (mode === 'edit' && editing) {
      const payload: UpdateLlmProviderInput = {
        display_name: values.display_name,
        ...base,
      };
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

    const payload: CreateLlmProviderInput = {
      display_name: values.display_name,
      preset_key: values.preset_key,
      modality: values.modality,
      api_key: values.api_key,
      ...base,
    };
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
        一条配置 = 一个模态(<Tag color="blue">文本</Tag>
        <Tag color="green">图像</Tag>
        <Tag color="orange">视频</Tag>
        <Tag color="purple">语音</Tag>)。同账号多模态建多条配置。API Key 经 AES-GCM 加密入库（FR-026）。
      </Text>

      <Table
        rowKey="id"
        style={{ marginTop: 16 }}
        loading={list.isFetching}
        columns={[
          { title: '名称', dataIndex: 'display_name', key: 'display_name' },
          {
            title: '模态',
            dataIndex: 'modality',
            key: 'modality',
            render: (v: LlmModality) => <Tag color={modalityColor(v)}>{modalityLabel(v)}</Tag>,
          },
          {
            title: '服务商',
            dataIndex: 'preset_key',
            key: 'preset_key',
            render: (v: LlmPresetKey | null) => <Tag>{presetLabel(v)}</Tag>,
          },
          { title: '默认模型', dataIndex: 'model_name', key: 'model_name' },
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
                  详情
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

      {/* 详情 — read-only */}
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
            <Descriptions.Item label="模态">
              <Tag color={modalityColor(detail.modality)}>{modalityLabel(detail.modality)}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="服务商">
              <Tag>{presetLabel(detail.preset_key)}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="Base URL">
              <code>{detail.base_url}</code>
            </Descriptions.Item>
            <Descriptions.Item label="默认模型">
              <code>{detail.model_name}</code>
            </Descriptions.Item>
            <Descriptions.Item label="模型列表">
              {(detail.models ?? []).length ? (
                <Space wrap>
                  {(detail.models ?? []).map((m, i) => (
                    <Tag key={i}>{m}</Tag>
                  ))}
                </Space>
              ) : (
                '—'
              )}
            </Descriptions.Item>
            <Descriptions.Item label="配置 settings">
              <pre style={{ margin: 0, fontSize: 12 }}>
                {JSON.stringify(detail.settings ?? {}, null, 2)}
              </pre>
            </Descriptions.Item>
            <Descriptions.Item label="API Key">
              <code>{detail.api_key_masked}</code>
            </Descriptions.Item>
            <Descriptions.Item label="允许内网">
              <Tag color={detail.allow_private_network ? 'orange' : 'default'}>
                {detail.allow_private_network ? '允许' : '禁止'}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="状态">
              <Tag color={detail.is_active ? 'green' : 'default'}>
                {detail.is_active ? '启用' : '停用'}
              </Tag>
            </Descriptions.Item>
          </Descriptions>
        )}
      </Drawer>

      {/* 添加 / 编辑 */}
      <Drawer
        open={mode !== null}
        onClose={closeDrawer}
        title={isEdit ? '编辑 LLM 服务商' : '添加 LLM 服务商'}
        width={560}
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
            modality: 'TEXT',
            models: [],
            temperature: 0.7,
            max_tokens: 2048,
            thinking_enabled: true,
            timeout_seconds: 60,
            response_format: 'url',
            n: 1,
            allow_private_network: false,
          }}
          onFinish={handleFinish}
        >
          <Form.Item name="display_name" label="显示名称" rules={[{ required: true, max: 120 }]}>
            <Input placeholder="例如：MiniMax 文本 / MiniMax 图像" />
          </Form.Item>

          <Form.Item name="modality" label="模态" rules={[{ required: true }]}>
            <Select
              disabled={isEdit}
              options={MODALITY_OPTIONS.map((o) => ({ value: o.value, label: o.label }))}
            />
          </Form.Item>
          {isEdit && (
            <Text type="secondary" style={{ display: 'block', marginTop: -12, marginBottom: 16, fontSize: 12 }}>
              模态不可修改。如需更换，请新建配置。
            </Text>
          )}

          <Form.Item name="preset_key" label="服务商" rules={[{ required: true }]}>
            <Select
              disabled={isEdit}
              options={[
                ...((presets.data ?? []).map((p) => ({
                  value: p.key,
                  label: PRESET_LABELS[p.key as LlmPresetKey] ?? p.key,
                }))),
                { value: 'CUSTOM', label: '自定义 (OpenAI 兼容)' },
              ]}
            />
          </Form.Item>

          <Form.Item
            name="base_url"
            label="Base URL"
            rules={[{ required: true, type: 'url', message: '请输入合法的 http(s) URL' }]}
          >
            <Input placeholder="https://api.minimaxi.com/v1" />
          </Form.Item>

          <ApiKeyInput name="api_key" placeholder="sk-..." masked={isEdit ? editing?.api_key_masked : undefined} />

          <Form.Item name="model_name" label="默认模型" rules={[{ required: true }]}>
            <Input placeholder={formModality === 'IMAGE' ? 'image-01' : 'glm-4-plus / minimax-text-01'} />
          </Form.Item>

          <Form.Item name="models" label="模型列表（可选，候选模型名）">
            <Select mode="tags" placeholder="输入模型名回车添加（如 image-01）" tokenSeparators={[',', ' ']} />
          </Form.Item>

          {/* settings 按 modality 展开 */}
          {formModality === 'TEXT' && (
            <>
              <Form.Item name="temperature" label="Temperature">
                <InputNumber min={0} max={2} step={0.1} style={{ width: 120 }} />
              </Form.Item>
              <Form.Item name="max_tokens" label="Max Tokens">
                <InputNumber min={8} max={32_768} style={{ width: 120 }} />
              </Form.Item>
              <Form.Item name="timeout_seconds" label="Timeout (秒)">
                <InputNumber min={1} max={600} style={{ width: 120 }} />
              </Form.Item>
              <Form.Item name="thinking_enabled" label="启用 Thinking (CoT)" valuePropName="checked">
                <Switch />
              </Form.Item>
            </>
          )}
          {formModality === 'IMAGE' && (
            <>
              <Form.Item name="aspect_ratio" label="Aspect Ratio (默认)">
                <Select allowClear options={ASPECT_RATIOS.map((a) => ({ value: a, label: a }))} />
              </Form.Item>
              <Form.Item name="response_format" label="Response Format">
                <Select
                  options={[
                    { value: 'url', label: 'url (24h 有效)' },
                    { value: 'base64', label: 'base64' },
                  ]}
                />
              </Form.Item>
              <Form.Item name="n" label="N (单次生成数)">
                <InputNumber min={1} max={9} style={{ width: 120 }} />
              </Form.Item>
            </>
          )}

          <Form.Item name="allow_private_network" label="允许访问内网/loopback" valuePropName="checked">
            <Switch />
          </Form.Item>

          <Alert
            type="warning"
            showIcon
            message="私密网络访问"
            description="开启后允许该配置访问内网（如本地代理、私有部署）。请仅对受信来源开启。"
          />
        </Form>
      </Drawer>
    </div>
  );
}
