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

import { ApiKeyInput } from '../../components/llm/ApiKeyInput';
import {
  useCreateWebSearchProvider,
  useDeleteWebSearchProvider,
  useTestWebSearchProvider,
  useUpdateWebSearchProvider,
  useWebSearchPresets,
  useWebSearchProviders,
} from '../../lib/api/hooks';
import { useUiStore } from '../../stores';
import type {
  CreateWebSearchProviderInput,
  UpdateWebSearchProviderInput,
  WebSearchPresetKey,
  WebSearchProviderDto,
} from '../../types';

const { Title, Text } = Typography;

const PRESET_LABELS: Record<WebSearchPresetKey, string> = {
  BOCHA: '博查 Bocha',
  TAVILY: 'Tavily',
};

const presetLabel = (v?: WebSearchPresetKey | null): string => (v ? PRESET_LABELS[v] ?? v : '—');

const FRESHNESS_OPTS = ['noLimit', 'oneDay', 'oneWeek', 'oneMonth', 'oneYear'];

interface FormShape {
  display_name: string;
  preset_key: WebSearchPresetKey;
  base_url?: string;
  api_key: string;
  count_default: number;
  timeout_seconds: number;
  freshness: string | null;
  priority: number;
  is_active: boolean;
}

type DrawerMode = 'create' | 'edit' | null;

export function WebSearchProvidersView() {
  const list = useWebSearchProviders();
  const presets = useWebSearchPresets();
  const create = useCreateWebSearchProvider();
  const update = useUpdateWebSearchProvider();
  const remove = useDeleteWebSearchProvider();
  const test = useTestWebSearchProvider();
  const [mode, setMode] = useState<DrawerMode>(null);
  const [editing, setEditing] = useState<WebSearchProviderDto | null>(null);
  const [detail, setDetail] = useState<WebSearchProviderDto | null>(null);
  const [form] = Form.useForm<FormShape>();
  const { message } = AntApp.useApp();
  const confirm = useUiStore((s) => s.confirmDestructive);

  useEffect(() => {
    if (mode === 'edit' && editing) {
      form.setFieldsValue({
        display_name: editing.display_name,
        preset_key: (editing.preset_key ?? 'BOCHA') as WebSearchPresetKey,
        base_url: editing.base_url,
        api_key: '',
        count_default: editing.count_default,
        timeout_seconds: editing.timeout_seconds,
        freshness: editing.freshness ?? null,
        priority: editing.priority,
        is_active: editing.is_active,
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
      const payload: UpdateWebSearchProviderInput = {
        display_name: values.display_name,
        base_url: values.base_url || undefined,
        count_default: values.count_default,
        timeout_seconds: values.timeout_seconds,
        freshness: values.freshness || null,
        priority: values.priority,
        is_active: values.is_active,
      };
      // Only send api_key when the user typed a replacement — omitting keeps
      // the existing encrypted key.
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
    const payload: CreateWebSearchProviderInput = {
      ...values,
      base_url: values.base_url || undefined,
      freshness: values.freshness || null,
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
          联网搜索服务商
        </Title>
        <Button type="primary" onClick={() => setMode('create')}>
          + 添加服务商
        </Button>
      </Space>

      <Text type="secondary">
        支持 <Tag color="magenta">博查 Bocha</Tag> 与 <Tag color="geekblue">Tavily</Tag>。按「优先级」升序故障转移(0 =
        默认/最高,失败切到下一个启用项)。API Key 通过 AES-GCM 加密入库,界面只显示掩码。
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
            render: (v: WebSearchPresetKey | null) => <Tag>{presetLabel(v)}</Tag>,
          },
          {
            title: '优先级',
            dataIndex: 'priority',
            key: 'priority',
            render: (v: number) => (
              <Tag color={v === 0 ? 'green' : 'default'}>{v === 0 ? `${v} · 默认` : v}</Tag>
            ),
          },
          {
            title: '启用',
            dataIndex: 'is_active',
            key: 'is_active',
            render: (v: boolean) => <Tag color={v ? 'green' : 'default'}>{v ? '启用' : '停用'}</Tag>,
          },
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
                    confirm(`ws-${record.id}`, `删除服务商：${record.display_name}`, () =>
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
        locale={{ emptyText: <Empty description="尚未配置联网搜索服务商" /> }}
      />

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
              <code>{detail.base_url || '（用预设默认）'}</code>
            </Descriptions.Item>
            <Descriptions.Item label="结果数 / 超时">
              {detail.count_default} / {detail.timeout_seconds}s
            </Descriptions.Item>
            <Descriptions.Item label="时间范围(freshness)">{detail.freshness ?? '—'}</Descriptions.Item>
            <Descriptions.Item label="优先级">
              <Tag color={detail.priority === 0 ? 'green' : 'default'}>
                {detail.priority === 0 ? `${detail.priority} · 默认` : detail.priority}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="启用">
              <Tag color={detail.is_active ? 'green' : 'default'}>
                {detail.is_active ? '启用' : '停用'}
              </Tag>
            </Descriptions.Item>
            <Descriptions.Item label="API Key">
              <code>{detail.api_key_masked}</code>
            </Descriptions.Item>
            <Descriptions.Item label="最近连通">
              {detail.last_connected_at ? new Date(detail.last_connected_at).toLocaleString('zh-CN') : '—'}
            </Descriptions.Item>
          </Descriptions>
        )}
      </Drawer>

      <Drawer
        open={mode !== null}
        onClose={closeDrawer}
        title={isEdit ? '编辑联网搜索服务商' : '添加联网搜索服务商'}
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
            preset_key: 'BOCHA',
            count_default: 8,
            timeout_seconds: 30,
            freshness: null,
            priority: 0,
            is_active: true,
          }}
          onFinish={handleFinish}
        >
          <Form.Item name="display_name" label="显示名称" rules={[{ required: true, max: 120 }]}>
            <Input placeholder="例如：Bocha-生产" />
          </Form.Item>

          <Form.Item name="preset_key" label="预设" rules={[{ required: true }]}>
            <Select
              disabled={isEdit}
              options={(presets.data ?? []).map((p) => ({
                value: p.key,
                label: `${p.display_name} · ${p.base_url}`,
              }))}
            />
          </Form.Item>
          {isEdit && (
            <Text
              type="secondary"
              style={{ display: 'block', marginTop: -12, marginBottom: 16, fontSize: 12 }}
            >
              预设不可修改。如需更换预设,请新建服务商。
            </Text>
          )}

          <Form.Item
            name="base_url"
            label="Base URL（留空用预设默认）"
            rules={[{ type: 'url', message: '请输入合法的 http(s) URL' }]}
            extra="留空则使用所选预设的官方 URL；填入则覆盖（如代理 / 镜像，或官方换了地址）。"
          >
            <Input placeholder="留空 = 用预设默认" />
          </Form.Item>

          <ApiKeyInput name="api_key" placeholder="sk-..." masked={isEdit ? editing?.api_key_masked : undefined} />

          <Form.Item name="count_default" label="结果数(1-20)">
            <InputNumber min={1} max={20} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="timeout_seconds" label="超时(秒, 1-120)">
            <InputNumber min={1} max={120} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item
            name="freshness"
            label="时间范围(仅 Bocha)"
            tooltip="noLimit/oneDay/oneWeek/oneMonth/oneYear;Tavily 忽略"
          >
            <Select allowClear options={FRESHNESS_OPTS.map((v) => ({ value: v, label: v }))} />
          </Form.Item>
          <Form.Item
            name="priority"
            label="优先级(0 = 默认/最高,故障转移顺序)"
            tooltip="数字越小越先尝试;失败按升序切到下一个启用项"
          >
            <InputNumber min={0} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="is_active" label="启用(参与故障转移)" valuePropName="checked">
            <Switch />
          </Form.Item>

          <Alert
            type="info"
            showIcon
            message="故障转移"
            description="任务开启联网检索时,按优先级升序尝试启用的服务商;默认(0)不可用会自动切到下一个。"
          />
        </Form>
      </Drawer>
    </div>
  );
}
