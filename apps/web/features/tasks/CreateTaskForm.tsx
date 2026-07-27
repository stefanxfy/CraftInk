'use client';

import { Button, Card, Form, Input, InputNumber, Radio, Select, Skeleton, Space, Switch, Typography } from 'antd';
import { App as AntApp } from 'antd';
import { useRouter } from 'next/navigation';
import { useMemo } from 'react';

import {
  useCreateTask,
  useLlmProviders,
  useMaterials,
  useStyles,
  useTasks,
} from '../../lib/api/hooks';
import { ProviderSelect } from '../../components/llm/ProviderSelect';

const { Title, Text } = Typography;

/** FR-019 / SC-004: at least 5 tasks run in parallel. We soft-enforce 5 as
 *  the create-time cap — beyond it the submit button disables so the queue
 *  doesn't bury the user under noise. The backend does not hard-reject yet. */
const CONCURRENCY_CAP = 5;

interface FormShape {
  topic: string;
  style_id: string;
  llm_provider_config_id: string;
  max_reflection_rounds: number;
  web_search_enabled: boolean;
  use_knowledge_base: boolean;
  /** true = 分段生成 (ReAct 逐段流式);false = 一次性整篇 (默认)。 */
  paragraph_mode: boolean;
  /** 创作指引(可选用户提示词)。 */
  writing_guidance?: string;
  selected_material_ids: string[];
}

export function CreateTaskForm() {
  const router = useRouter();
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<FormShape>();
  const stylesQuery = useStyles({ limit: 200 });
  const providers = useLlmProviders();
  // Knowledge base picker — limit to READY materials; loading lazily so the
  // form stays responsive even when the materials table is large.
  const materialsQuery = useMaterials({ status: 'READY', limit: 200 });
  const materialOptions = useMemo(
    () =>
      (materialsQuery.data ?? []).map((m) => ({
        value: m.id,
        label: `${m.name} · ${m.material_type}`,
        chunk_count: m.chunk_count ?? 0,
      })),
    [materialsQuery.data],
  );
  const createTask = useCreateTask({
    onSuccess: (result) => {
      void message.success('任务已创建，进入排队…');
      router.push(`/tasks/${result.id}`);
    },
    onError: (err) => {
      void message.error(`创建失败：${err.message}`);
    },
  });

  // Parallel-running counter for the concurrency guard. Polled via the same
  // `useTasks` hook so React Query refetch keeps it fresh while the form is open.
  const runningQuery = useTasks({ status: 'RUNNING', page: 1, page_size: 1 });
  const runningCount = runningQuery.data?.meta?.total ?? 0;
  const atCapacity = runningCount >= CONCURRENCY_CAP;

  if (stylesQuery.isLoading || providers.isLoading) return <Skeleton active paragraph={{ rows: 4 }} />;

  const styleOptions = (stylesQuery.data ?? []).map((s) => ({ value: s.id, label: s.name }));

  return (
    <div>
      <Title level={3}>新建任务</Title>
      <Text type="secondary">一句话描述你想要的文章主题、风骨、知识偏好。</Text>

      <Card style={{ marginTop: 16, maxWidth: 720 }}>
        <Form<FormShape>
          form={form}
          layout="vertical"
          initialValues={{
            max_reflection_rounds: 2,
            web_search_enabled: false,
            use_knowledge_base: true,
            selected_material_ids: [],
            paragraph_mode: false,
          }}
          onFinish={(values) => {
            createTask.mutate({
              topic: values.topic,
              max_reflection_rounds: values.max_reflection_rounds,
              web_search_enabled: values.web_search_enabled,
              use_knowledge_base: values.use_knowledge_base,
              selected_material_ids: values.selected_material_ids ?? [],
              style_id: values.style_id,
              llm_provider_config_id: values.llm_provider_config_id,
              paragraph_mode: values.paragraph_mode,
              writing_guidance: values.writing_guidance,
            });
          }}
        >
          <Form.Item
            name="topic"
            label="主题"
            rules={[{ required: true, min: 1, max: 200, message: '请输入 1~200 字的主题' }]}
          >
            <Input.TextArea rows={3} placeholder="例如：写一篇关于 GraphRAG 在企业知识管理中的实战文章" />
          </Form.Item>

          <Form.Item name="style_id" label="选择写作风格" rules={[{ required: true }]}>
            <Select
              placeholder={styleOptions.length === 0 ? '请先到 风格 页创建风格' : '选择一个写作风格'}
              showSearch
              optionFilterProp="label"
              optionLabelProp="label"
              options={styleOptions}
              notFoundContent={
                <span>
                  暂无写作风格，
                  <Button type="link" size="small" style={{ padding: 0 }} onClick={() => router.push('/styles')}>
                    去创建 →
                  </Button>
                </span>
              }
            />
          </Form.Item>

          <Form.Item
            name="writing_guidance"
            label="创作指引"
            extra="任务补充提示词，会自动追加到系统提示词中"
          >
            <Input.TextArea
              rows={3}
              maxLength={200}
              showCount
              placeholder="（选填）给 AI 的额外创作指引，例如开头要有悬念、多用短句"
            />
          </Form.Item>

          {/* T142: ProviderSelect owns the connectivity status chip + inline
              "Test" button. The form field name stays ``llm_provider_config_id``. */}
          <ProviderSelect name="llm_provider_config_id" label="LLM 服务商" required />

          <Form.Item
            name="max_reflection_rounds"
            label="最大反思轮数"
            rules={[{ required: true, type: 'number', min: 1, max: 5 }]}
          >
            <InputNumber min={1} max={5} style={{ width: 120 }} />
          </Form.Item>

          <Form.Item name="web_search_enabled" label="开启联网检索" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Form.Item name="use_knowledge_base" label="启用知识库" valuePropName="checked">
            <Switch defaultChecked />
          </Form.Item>

          <Form.Item
            name="paragraph_mode"
            label="输出方式"
            tooltip="分段生成时 draft/rewrite 逐段生成并实时推送到前端,适合长文;一次性整篇更快但需等整篇生成完。"
          >
            <Radio.Group>
              <Radio value={false}>一次性整篇</Radio>
              <Radio value={true}>分段生成</Radio>
            </Radio.Group>
          </Form.Item>

          <Form.Item
            name="selected_material_ids"
            label="引用素材"
            tooltip="选择任务运行时可引用的素材 (最多 20 个)。需先在「知识库」中导入并完成 chunking。"
          >
            <Select
              mode="multiple"
              allowClear
              placeholder="从知识库选择（默认无）"
              showSearch
              optionFilterProp="label"
              maxTagCount={5}
              disabled={materialOptions.length === 0}
              notFoundContent={
                materialOptions.length === 0 ? (
                  <span>
                    知识库中还没有就绪素材，
                    <Button
                      type="link"
                      size="small"
                      style={{ padding: 0 }}
                      onClick={() => router.push('/knowledge')}
                    >
                      去导入 →
                    </Button>
                  </span>
                ) : (
                  <span>无匹配</span>
                )
              }
              options={materialOptions.map((o) => ({
                value: o.value,
                label: o.label,
                chunk_count: o.chunk_count,
              }))}
              optionRender={(option) => (
                <Space size={4}>
                  <span>{option.label}</span>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {option.data.chunk_count} chunks
                  </Text>
                </Space>
              )}
            />
          </Form.Item>

          <Space>
            <Button
              type="primary"
              htmlType="submit"
              loading={createTask.isPending}
              disabled={atCapacity}
            >
              创建并加入队列
            </Button>
            <Button onClick={() => router.push('/tasks')}>取消</Button>
            <Button type="link" onClick={() => router.push('/styles')}>
              管理写作风格 →
            </Button>
            <Button type="link" onClick={() => router.push('/settings/llm')}>
              管理 LLM 服务商 →
            </Button>
          </Space>
          <div style={{ marginTop: 8 }}>
            <Text type={atCapacity ? 'danger' : 'secondary'} style={{ fontSize: 12 }}>
              并发上限：{runningCount}/{CONCURRENCY_CAP}
              {atCapacity ? '（已达上限，请等待运行中的任务完成后再创建）' : ''}
            </Text>
          </div>
        </Form>
      </Card>
    </div>
  );
}
