'use client';

/**
 * DiagnoseStyleFields — the shared「诊断并进化写作风格」form block.
 *
 * Renders the four diagnose fields as AntD ``Form.Item``s, so it drops into ANY
 * parent ``<Form>`` and binds to the SAME field names everywhere:
 *   diagnose_style_version_id / diagnose_paragraph_ids /
 *   diagnose_llm_provider_id  / diagnose_enable_thinking
 * Identical names across call sites is what keeps the two entry points — the
 * rework form in ``ReviewPanel`` and the standalone Modal in
 * ``StageTimeline::DiagnoseStyleButton`` — drift-proof (AC-14 + US5
 * self-evolving). The parent Form's ``initialValues`` seeds the baseline
 * version (``diagnose_style_version_id = task pin``), so both call sites get
 * the same default without this component knowing the pin.
 *
 * Props:
 *   styleId  — present ⇒ render the baseline-version picker (required; default
 *              is the task pin seeded by the parent). Absent ⇒ picker hidden;
 *              the backend then falls back to the task pin.
 *   versionId — drives the paragraph evidence list.
 *
 * Paragraph select-all/clear writes through the parent form via
 * ``Form.useFormInstance`` (no local state) so both call sites share one
 * source of truth. The diagnose-on/off ``Checkbox`` itself stays in each
 * caller (ReviewPanel gates the whole block on it; DiagnoseStyleButton's
 * Modal is always-on), so this component is just the field block.
 */
import { Button, Checkbox, Form, Radio, Select, Space, Typography } from 'antd';

import { useLlmProviders, useParagraphs } from '../../lib/api/hooks';
import { StyleVersionPicker } from './StyleVersionPicker';

const { Text } = Typography;

export interface DiagnoseStyleFieldsProps {
  /** The task's writing style group id. Present ⇒ baseline picker shown. */
  styleId?: string;
  /** The article version whose paragraphs are the diagnosis evidence. */
  versionId: string;
}

export function DiagnoseStyleFields({ styleId, versionId }: DiagnoseStyleFieldsProps) {
  const form = Form.useFormInstance();
  const paragraphs = useParagraphs(versionId);
  const providers = useLlmProviders();
  const allIds = (paragraphs.data ?? []).map((p) => p.paragraph_id);

  return (
    <>
      {/* AC-14 — baseline version picker. Value comes from the parent Form's
          initialValues (the task pin); the picker keeps the pin unless it is
          deleted (then falls back to current → newest). The chosen id feeds
          the diagnose LLM's baseline description; never mutates the pin.
          Hidden when the task has no style (the worker then uses the pin). */}
      {styleId ? (
        <Form.Item
          name="diagnose_style_version_id"
          label="诊断基线版本"
          extra="以该版本的写作风格描述作为诊断基线，不会修改任务固定版本。默认为任务创建时锁定的版本。"
          rules={[{ required: true, message: '请选择诊断基线版本' }]}
        >
          <StyleVersionPicker styleId={styleId} />
        </Form.Item>
      ) : null}

      <Form.Item
        name="diagnose_paragraph_ids"
        label="选中有问题的片段（可多选，留空 = 传全文）"
        extra="勾选的段落作为诊断证据；不勾选则传全文。诊断完成后，进化建议会出现在该写作风格的详情页。"
      >
        <Checkbox.Group>
          <Space direction="vertical">
            {paragraphs.isLoading ? <Text type="secondary">加载段落…</Text> : null}
            {(paragraphs.data ?? []).map((p) => (
              <Checkbox key={p.id} value={p.paragraph_id}>
                段落{p.ordinal}：{p.content_md.replace(/[#\n]/g, ' ').slice(0, 40)}
              </Checkbox>
            ))}
          </Space>
        </Checkbox.Group>
      </Form.Item>
      <div style={{ marginTop: -8, marginBottom: 16 }}>
        <Button
          size="small"
          type="link"
          onClick={() => form.setFieldValue('diagnose_paragraph_ids', allIds)}
        >
          全选
        </Button>
        <Button
          size="small"
          type="link"
          onClick={() => form.setFieldValue('diagnose_paragraph_ids', [])}
        >
          清空
        </Button>
      </div>

      <Form.Item
        name="diagnose_llm_provider_id"
        label="诊断 LLM 服务商（可选）"
        tooltip="留空则使用默认服务商（按创建时间最早的 active 配置）。仅作用于风格诊断，不影响本次返工使用的服务商。"
      >
        <Select
          allowClear
          placeholder="使用默认服务商"
          loading={providers.isLoading}
          options={(providers.data ?? [])
            .filter((p) => p.is_active)
            .map((p) => ({
              value: p.id,
              label: `${p.display_name} · ${p.model_name}`,
            }))}
          notFoundContent={
            providers.isLoading
              ? '加载中…'
              : '尚未配置任何启用的服务商，请先在 设置 → LLM 服务商 添加'
          }
        />
      </Form.Item>
      <Form.Item
        noStyle
        shouldUpdate={(prev, cur) =>
          prev.diagnose_llm_provider_id !== cur.diagnose_llm_provider_id
        }
      >
        {({ getFieldValue }) =>
          getFieldValue('diagnose_llm_provider_id') ? (
            <Form.Item
              name="diagnose_enable_thinking"
              label="诊断思考模式"
              tooltip="GLM 系模型特有。关闭=直接出答案（快、省 token，适合证据摘要）；开启=先写思维链再出答案（慢，且思维链会占用 max_tokens 配额）。未选服务商时不生效。"
            >
              <Radio.Group>
                <Radio.Button value={false}>关闭（推荐）</Radio.Button>
                <Radio.Button value={true}>开启</Radio.Button>
              </Radio.Group>
            </Form.Item>
          ) : null
        }
      </Form.Item>
    </>
  );
}

export default DiagnoseStyleFields;
