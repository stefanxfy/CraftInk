'use client';

import { App as AntApp, Button, Form, Input, Modal, Radio, Select, Typography } from 'antd';
import { useState } from 'react';

import { useCreateStyle, useExtractStyle, useLlmProviders } from '../../lib/api/hooks';
import { KnowledgeArticlePicker } from '../knowledge/KnowledgeArticlePicker';

const { Text } = Typography;
const { TextArea } = Input;

interface FormShape {
  name: string;
  mode: 'manual' | 'extract';
  description: string;
  user_hint: string;
  sampleMaterialIds: string[];
  llmProviderId?: string;
  enableThinking?: boolean;
}

interface Props {
  open: boolean;
  onClose: () => void;
  /** Called with the newly-created style id so the caller can navigate. */
  onCreated?: (styleId: string) => void;
}

/**
 * CreateStyleModal (US2 / FR-004).
 *
 * Two modes:
 *   - manual:  name + description → POST /v1/styles (initial MANUAL version).
 *   - extract: name + materials (multi-select from knowledge base) +
 *              user_hint → POST /v1/styles/extract with `material_ids`. The
 *              backend resolves each id to its chunks (concatenated by
 *              ordinal) and feeds the result to the LLM. The returned
 *              description is then persisted via POST /v1/styles with
 *              source=EXTRACTED.
 *
 * The contract body shape for extract is
 * `{ name, material_ids: [uuid], user_hint }` — the frontend never sees the
 * resolved article text, keeping the request body small.
 */
export function ExtractStyleModal({ open, onClose, onCreated }: Props) {
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<FormShape>();
  const [mode, setMode] = useState<'manual' | 'extract'>('manual');

  const createStyle = useCreateStyle();
  const extractStyle = useExtractStyle();
  const providersQuery = useLlmProviders();
  const submitting = createStyle.isPending || extractStyle.isPending;

  const handleFinish = async (values: FormShape) => {
    const effectiveMode = values.mode ?? mode;
    try {
      if (effectiveMode === 'extract') {
        const ids = (values.sampleMaterialIds ?? []).filter((s) => s.length > 0);
        if (ids.length === 0) {
          void message.warning('提取模式至少需要一篇参考文章');
          return;
        }
        // extract returns { suggested_name, description } — no style id
        // in the contract response. The backend endpoint is PURE (no persist);
        // it only runs the LLM and returns the description. We persist the
        // single resulting style here via the manual path so the user lands on
        // a real detail page. (Previously the backend ALSO persisted a throwaway
        // style, causing duplicate records — the dual-write bug, now fixed.)
        const res = await extractStyle.mutateAsync({
          name: values.name,
          material_ids: ids,
          user_hint: values.user_hint ?? '',
          provider_id: values.llmProviderId || undefined,
          // enable_thinking only applies when a provider is explicitly chosen;
          // otherwise the backend uses the model default.
          enable_thinking: values.llmProviderId ? values.enableThinking : undefined,
        });
        const description = res?.description ?? '';
        const created = await createStyle.mutateAsync({
          name: values.name,
          description,
        });
        void message.success('文风提取完成，已创建风格');
        onCreated?.(created?.id ?? '');
      } else {
        const description = values.description ?? '';
        const created = await createStyle.mutateAsync({
          name: values.name,
          description,
        });
        void message.success('文风已创建');
        onCreated?.(created?.id ?? '');
      }
      form.resetFields();
      onClose();
    } catch (err) {
      void message.error(`操作失败：${err instanceof Error ? err.message : '未知错误'}`);
    }
  };

  return (
    <Modal
      title="新建写作风格"
      open={open}
      onCancel={onClose}
      width={720}
      destroyOnHidden
      footer={[
        <Button key="cancel" onClick={onClose}>
          取消
        </Button>,
        <Button key="submit" type="primary" loading={submitting} onClick={() => form.submit()}>
          创建
        </Button>,
      ]}
    >
      <Form<FormShape>
        form={form}
        layout="vertical"
        initialValues={{
          mode: 'manual',
          name: '',
          description: '',
          user_hint: '',
          sampleMaterialIds: [],
          enableThinking: false,
        }}
        onValuesChange={(changed) => {
          if (changed.mode) setMode(changed.mode);
        }}
        onFinish={handleFinish}
      >
        <Form.Item name="mode" label="创建方式">
          <Radio.Group>
            <Radio.Button value="manual">手动填写</Radio.Button>
            <Radio.Button value="extract">从参考文章提取（LLM）</Radio.Button>
          </Radio.Group>
        </Form.Item>

        <Form.Item
          name="name"
          label="风格名称"
          rules={[{ required: true, min: 1, max: 120, message: '请输入 1~120 字的风格名称' }]}
        >
          <Input placeholder="例如：沉稳深度的技术评论" />
        </Form.Item>

        <Form.Item noStyle shouldUpdate={(prev, cur) => prev.mode !== cur.mode}>
          {({ getFieldValue }) => {
            const currentMode = getFieldValue('mode') ?? mode;
            if (currentMode === 'extract') {
              return (
                <>
                  <Form.Item
                    name="user_hint"
                    label="提取提示（可选）"
                    tooltip="告诉 LLM 重点提炼哪些维度，例如 关注叙事节奏与意象密度"
                  >
                    <Input placeholder="关注叙事节奏、意象密度……" />
                  </Form.Item>
                  <Form.Item
                    name="llmProviderId"
                    label="LLM 服务商（可选）"
                    tooltip="留空则使用默认服务商（按创建时间最早的 active 配置）。"
                  >
                    <Select
                      allowClear
                      placeholder="使用默认服务商"
                      loading={providersQuery.isLoading}
                      disabled={providersQuery.isLoading}
                      options={(providersQuery.data ?? [])
                        .filter((p) => p.is_active)
                        .map((p) => ({
                          value: p.id,
                          label: `${p.display_name} · ${p.model_name}`,
                        }))}
                      notFoundContent={
                        providersQuery.isLoading
                          ? '加载中…'
                          : '尚未配置任何启用的服务商,请先在 设置 → LLM 服务商 添加'
                      }
                    />
                  </Form.Item>
                  {/* Thinking toggle — GLM-family only surfaces when a provider
                      is explicitly picked. Default OFF because style extraction
                      is a summarize+JSON task that doesn't benefit from CoT,
                      and reasoning_content burns the max_tokens budget (the
                      original finish_reason=length bug). Hidden when no
                      provider is chosen (model default applies). */}
                  <Form.Item
                    noStyle
                    shouldUpdate={(prev, cur) => prev.llmProviderId !== cur.llmProviderId}
                  >
                    {({ getFieldValue }) =>
                      getFieldValue('llmProviderId') ? (
                        <Form.Item
                          name="enableThinking"
                          label="思考模式"
                          tooltip="GLM 系模型特有。关闭=直接出答案（快、省 token，适合文风提取）；开启=先写思维链再出答案（慢，且思维链会占用 max_tokens 配额）。未选服务商时不生效。"
                        >
                          <Radio.Group>
                            <Radio.Button value={false}>关闭（推荐）</Radio.Button>
                            <Radio.Button value={true}>开启</Radio.Button>
                          </Radio.Group>
                        </Form.Item>
                      ) : null
                    }
                  </Form.Item>
                  <Form.Item
                    name="sampleMaterialIds"
                    label="参考文章"
                    rules={[
                      {
                        validator: (_rule, value: string[] | undefined) => {
                          if (!value || value.length === 0) {
                            return Promise.reject(new Error('请至少选择一篇参考文章'));
                          }
                          return Promise.resolve();
                        },
                      },
                    ]}
                  >
                    <KnowledgeArticlePickerField />
                  </Form.Item>
                  <Text type="secondary">
                    LLM 将基于这些文章提炼语气、节奏、结构与特征，生成写作风格描述。
                    所选素材不会保存到文风,仅用于本次提取。
                  </Text>
                </>
              );
            }
            return (
              <Form.Item
                name="description"
                label="风格描述"
                rules={[{ max: 10_000 }]}
                tooltip="对语气、节奏、结构、意象等维度的自由描述，将直接作为写作风格内容"
              >
                <TextArea
                  rows={6}
                  placeholder="语气：沉稳克制；节奏：长短句交错；结构：总分总；意象：以自然物象比喻技术概念……"
                />
              </Form.Item>
            );
          }}
        </Form.Item>
      </Form>
    </Modal>
  );
}

/** Bridges the controlled picker to AntD Form's `sampleMaterialIds` field.
 *  Doing this inside a child component (rather than at the call site) keeps
 *  the parent Form.Item's `name`/`rules` semantics while letting TS see the
 *  picker as a no-prop child — Form.Item can't inject `value`/`onChange`
 *  through cloneElement in a way TypeScript will accept. */
function KnowledgeArticlePickerField() {
  const form = Form.useFormInstance<FormShape>();
  const value = Form.useWatch('sampleMaterialIds', form);
  return (
    <KnowledgeArticlePicker
      value={value ?? []}
      onChange={(ids) => form.setFieldValue('sampleMaterialIds', ids)}
    />
  );
}