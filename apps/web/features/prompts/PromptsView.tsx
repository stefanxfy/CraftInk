'use client';

import {
  Alert,
  App as AntApp,
  Button,
  Drawer,
  Empty,
  Form,
  Input,
  Skeleton,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd';
import { useEffect, useMemo, useState } from 'react';

import {
  usePrompt,
  usePrompts,
  useRestorePrompt,
  useUpdatePrompt,
} from '../../lib/api/hooks';
import type {
  PromptRiskLevel,
  PromptSummary,
} from '../../types';

const { Title, Text, Paragraph } = Typography;

const RISK_LABEL: Record<PromptRiskLevel, { text: string; color: string }> = {
  safe: { text: '安全', color: 'green' },
  moderate: { text: '中等', color: 'orange' },
  advanced: { text: '高级', color: 'red' },
};

interface FormShape {
  text: string;
}

export function PromptsView() {
  const list = usePrompts();
  const update = useUpdatePrompt();
  const restore = useRestorePrompt();
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [form] = Form.useForm<FormShape>();
  const [acknowledged, setAcknowledged] = useState(false);
  const { message } = AntApp.useApp();

  const detail = usePrompt(editingKey);

  // Subscribe to the form's `text` field so typing re-renders and the
  // Save button's `dirty` state updates live. antd's imperative
  // `form.isFieldTouched()` / `getFieldValue()` do NOT trigger a
  // re-render — calling them from render leaves the button stuck
  // disabled no matter how much the user types.
  const watchedText = Form.useWatch('text', form) as string | undefined;

  const editingSummary: PromptSummary | undefined = useMemo(
    () => (list.data ?? []).find((p) => p.key === editingKey) ?? undefined,
    [list.data, editingKey],
  );

  // Reset acknowledge gate when drawer opens/closes or row changes.
  useEffect(() => {
    setAcknowledged(false);
    if (detail.data && editingKey) {
      form.setFieldsValue({
        text: detail.data.text,
      });
    }
  }, [detail.data, editingKey, form]);

  const closeDrawer = () => {
    setEditingKey(null);
    setAcknowledged(false);
    form.resetFields();
  };

  if (list.isLoading) return <Skeleton active paragraph={{ rows: 6 }} />;

  const isAdvanced = detail.data?.risk_level === 'advanced';
  // `watchedText` is undefined before the Drawer's Form mounts / on the
  // first render after open; fall back to the loaded detail text so the
  // comparison is stable and the button starts disabled (not changed).
  const currentText = watchedText ?? detail.data?.text ?? '';
  const dirty = detail.data !== undefined && currentText !== detail.data.text;

  const handleFinish = (values: FormShape) => {
    if (!editingKey) return;
    if (isAdvanced && !acknowledged) {
      void message.error('此修改属于高级风险操作,请勾选确认后再保存');
      return;
    }
    update.mutate(
      {
        key: editingKey,
        input: {
          text: values.text,
          acknowledge_risk: acknowledged,
        },
      },
      {
        onSuccess: () => {
          void message.success('已保存,同进程即时生效');
          closeDrawer();
        },
        onError: (err) => {
          // Backend returns structured ValidationError; surface the message.
          void message.error(`保存失败:${err.message}`);
        },
      },
    );
  };

  const handleRestoreDefault = () => {
    if (!editingKey) return;
    restore.mutate(editingKey, {
      onSuccess: (res) => {
        form.setFieldsValue({
          text: res.text,
        });
        setAcknowledged(false);
        void message.success('已恢复默认值');
      },
      onError: (err) => void message.error(`恢复失败:${err.message}`),
    });
  };

  return (
    <div>
      <Title level={3} style={{ margin: 0 }}>
        提示词配置
      </Title>
      <Paragraph type="secondary" style={{ marginTop: 8 }}>
        当前阶段可编辑 6 个物理 key(对应 5 条提示词 + 1 个 JSON Schema
        描述)。保存后同进程立即生效(API / Celery 任务);其它 worker 进程需要重启才能看到新值。
      </Paragraph>

      <Table
        rowKey="key"
        style={{ marginTop: 16 }}
        loading={list.isFetching}
        pagination={false}
        columns={[
          {
            title: 'Key',
            dataIndex: 'key',
            key: 'key',
            render: (v: string) => <code>{v}</code>,
            width: 360,
          },
          {
            title: '描述',
            dataIndex: 'description',
            key: 'description',
          },
          {
            title: '风险',
            dataIndex: 'risk_level',
            key: 'risk_level',
            width: 90,
            render: (v: PromptRiskLevel) => (
              <Tag color={RISK_LABEL[v].color}>{RISK_LABEL[v].text}</Tag>
            ),
          },
          {
            title: '上次更新',
            dataIndex: 'updated_at',
            key: 'updated_at',
            width: 180,
            render: (v: string | null) =>
              v ? new Date(v).toLocaleString('zh-CN') : '—',
          },
          {
            title: '操作',
            key: 'actions',
            width: 110,
            render: (_, record) => (
              <Button type="link" size="small" onClick={() => setEditingKey(record.key)}>
                编辑
              </Button>
            ),
          },
        ]}
        dataSource={list.data ?? []}
        locale={{ emptyText: <Empty description="暂无可配置提示词" /> }}
      />

      <Drawer
        open={editingKey !== null}
        onClose={closeDrawer}
        title={
          editingSummary ? (
            <Space direction="vertical" size={0}>
              <Text strong>{editingSummary.description}</Text>
              <code style={{ fontSize: 12 }}>{editingSummary.key}</code>
            </Space>
          ) : (
            '编辑提示词'
          )
        }
        width={720}
        footer={
          <Space style={{ width: '100%', justifyContent: 'space-between' }}>
            <Button
              onClick={handleRestoreDefault}
              disabled={!detail.data}
              loading={restore.isPending}
            >
              恢复默认
            </Button>
            <Space>
              <Button onClick={closeDrawer}>取消</Button>
              <Button
                type="primary"
                loading={update.isPending}
                disabled={!dirty || (isAdvanced && !acknowledged)}
                onClick={() => form.submit()}
              >
                保存
              </Button>
            </Space>
          </Space>
        }
      >
        {detail.isLoading ? (
          <Skeleton active paragraph={{ rows: 6 }} />
        ) : (
          detail.data && (
            <Form<FormShape>
              form={form}
              layout="vertical"
              onFinish={handleFinish}
              // Keep uncontrolled until the effect above hydrates; prevents
              // antd warning about controlled→uncontrolled transitions on first
              // open.
              initialValues={{
                text: detail.data.text,
              }}
            >
              {isAdvanced && (
                <Alert
                  type="warning"
                  showIcon
                  style={{ marginBottom: 16 }}
                  message="高级风险修改"
                  description={
                    <Space direction="vertical" size={4} style={{ width: '100%' }}>
                      <Text>
                        此条目会改变 LLM 看到的 JSON Schema 描述,可能影响写作/反思/改写管线的输出契约。请确认你了解编辑后果。
                      </Text>
                      <label
                        style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}
                      >
                        <input
                          type="checkbox"
                          checked={acknowledged}
                          onChange={(e) => setAcknowledged(e.target.checked)}
                        />
                        <Text>我已了解此修改会影响 LLM 工具定义</Text>
                      </label>
                    </Space>
                  }
                />
              )}

              <Form.Item
                name="text"
                label="提示词文本"
                rules={[{ required: true, message: '提示词不能为空' }]}
              >
                <Input.TextArea
                  rows={18}
                  autoSize={{ minRows: 12, maxRows: 28 }}
                  spellCheck={false}
                />
              </Form.Item>

              <details style={{ marginTop: 8 }}>
                <summary style={{ cursor: 'pointer', color: '#666' }}>
                  查看默认值(只读)
                </summary>
                <pre
                  style={{
                    marginTop: 8,
                    padding: 12,
                    background: '#f7f5f0',
                    border: '1px solid #e8e2d5',
                    borderRadius: 4,
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                    fontSize: 12,
                  }}
                >
                  {detail.data.default}
                </pre>
              </details>
            </Form>
          )
        )}
      </Drawer>
    </div>
  );
}
