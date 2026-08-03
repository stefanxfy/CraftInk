'use client';

import {
  App as AntApp,
  Button,
  Drawer,
  Empty,
  Form,
  Input,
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
  useCreateImageStyle,
  useDeleteImageStyle,
  useImageStyles,
  useUpdateImageStyle,
} from '../../lib/api/hooks';
import { useUiStore } from '../../stores';
import type {
  CreateImageStyleInput,
  ImageStyleDto,
  ImageStylePurpose,
  UpdateImageStyleInput,
} from '../../types';

const { Title, Text } = Typography;

const PURPOSE_OPTIONS: { value: ImageStylePurpose; label: string; color: string }[] = [
  { value: 'COVER', label: '封面图', color: 'blue' },
  { value: 'BODY', label: '正文图', color: 'green' },
  { value: 'GENERAL', label: '通用', color: 'default' },
];

const purposeColor = (p: ImageStylePurpose): string =>
  PURPOSE_OPTIONS.find((o) => o.value === p)?.color ?? 'default';

const purposeLabel = (p: ImageStylePurpose): string =>
  PURPOSE_OPTIONS.find((o) => o.value === p)?.label ?? p;

const ASPECT_RATIOS = ['1:1', '16:9', '4:3', '3:2', '2:3', '3:4', '9:16', '21:9'];

interface FormShape {
  name: string;
  purpose: ImageStylePurpose;
  prompt: string;
  aspect_ratio?: string;
  is_active: boolean;
}

type DrawerMode = 'create' | 'edit' | null;

export function ImageStylesView() {
  const list = useImageStyles();
  const create = useCreateImageStyle();
  const update = useUpdateImageStyle();
  const remove = useDeleteImageStyle();
  const [mode, setMode] = useState<DrawerMode>(null);
  const [editing, setEditing] = useState<ImageStyleDto | null>(null);
  const [form] = Form.useForm<FormShape>();
  const { message } = AntApp.useApp();
  const confirm = useUiStore((s) => s.confirmDestructive);

  useEffect(() => {
    if (mode === 'edit' && editing) {
      form.setFieldsValue({
        name: editing.name,
        purpose: editing.purpose,
        prompt: editing.prompt,
        aspect_ratio: editing.aspect_ratio ?? undefined,
        is_active: editing.is_active,
      });
    } else if (mode === 'create') {
      form.resetFields();
    }
  }, [mode, editing, form]);

  if (list.isLoading) return <Skeleton active paragraph={{ rows: 5 }} />;

  const closeDrawer = () => {
    setMode(null);
    setEditing(null);
    form.resetFields();
  };

  const handleFinish = (values: FormShape) => {
    const aspectRatio = values.aspect_ratio?.trim() || null;
    if (mode === 'edit' && editing) {
      const payload: UpdateImageStyleInput = {
        name: values.name.trim(),
        purpose: values.purpose,
        prompt: values.prompt.trim(),
        aspect_ratio: aspectRatio,
        is_active: values.is_active,
      };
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
    const payload: CreateImageStyleInput = {
      name: values.name.trim(),
      purpose: values.purpose,
      prompt: values.prompt.trim(),
      aspect_ratio: aspectRatio,
      is_active: values.is_active,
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
          文生图风格
        </Title>
        <Button type="primary" onClick={() => setMode('create')}>
          + 添加风格
        </Button>
      </Space>

      <Text type="secondary">
        配置文生图提示词模板(<Tag color="blue">封面图</Tag>
        <Tag color="green">正文图</Tag>
        <Tag>通用</Tag>)。完整 prompt,生成时复用。后续可接入「AI 扩写 + 文生图」。
      </Text>

      <Table
        rowKey="id"
        style={{ marginTop: 16 }}
        loading={list.isFetching}
        columns={[
          { title: '风格名', dataIndex: 'name', key: 'name' },
          {
            title: '用途',
            dataIndex: 'purpose',
            key: 'purpose',
            render: (v: ImageStylePurpose) => <Tag color={purposeColor(v)}>{purposeLabel(v)}</Tag>,
          },
          {
            title: '尺寸',
            dataIndex: 'aspect_ratio',
            key: 'aspect_ratio',
            render: (v?: string | null) => (v ? <Tag>{v}</Tag> : '—'),
          },
          {
            title: '提示词',
            dataIndex: 'prompt',
            key: 'prompt',
            ellipsis: true,
            render: (v: string) => (
              <Text type="secondary" ellipsis={{ tooltip: v }}>
                {v}
              </Text>
            ),
          },
          {
            title: '状态',
            dataIndex: 'is_active',
            key: 'is_active',
            render: (v: boolean) => (
              <Tag color={v ? 'green' : 'default'}>{v ? '启用' : '停用'}</Tag>
            ),
          },
          {
            title: '操作',
            key: 'actions',
            render: (_, record) => (
              <Space size={4}>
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
                    confirm(`style-${record.id}`, `删除风格：${record.name}`, () =>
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
        locale={{ emptyText: <Empty description="尚未配置文生图风格" /> }}
      />

      <Drawer
        open={mode !== null}
        onClose={closeDrawer}
        title={isEdit ? '编辑风格' : '添加风格'}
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
          initialValues={{ purpose: 'GENERAL', is_active: true }}
          onFinish={handleFinish}
        >
          <Form.Item name="name" label="风格名" rules={[{ required: true, max: 120 }]}>
            <Input placeholder="例如：电影感封面" />
          </Form.Item>
          <Form.Item name="purpose" label="用途" rules={[{ required: true }]}>
            <Select options={PURPOSE_OPTIONS.map((o) => ({ value: o.value, label: o.label }))} />
          </Form.Item>
          <Form.Item name="prompt" label="提示词" rules={[{ required: true }]}>
            <Input.TextArea
              rows={14}
              placeholder="完整提示词,如:电影感封面图,暖色调,黄金时刻光线,胶片质感"
            />
          </Form.Item>
          <Form.Item name="aspect_ratio" label="尺寸(可选)">
            <Select
              allowClear
              placeholder="留空则生成时定"
              options={ASPECT_RATIOS.map((a) => ({ value: a, label: a }))}
            />
          </Form.Item>
          <Form.Item name="is_active" label="启用" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Drawer>
    </div>
  );
}
