'use client';

import { App as AntApp, Alert, Button, Checkbox, Form, Input, Modal, Radio, Select, Space, Steps, Typography } from 'antd';
import { useState } from 'react';

import { useCreateStyleVersion, useLlmProviders, useOptimizeStyle } from '../../lib/api/hooks';

const { Text, Paragraph } = Typography;
const { TextArea } = Input;

type Step = 0 | 1;

interface StepOneForm {
  user_input_text: string;
  llmProviderId?: string;
  enableThinking?: boolean;
  max_tokens?: number;
}

interface Props {
  open: boolean;
  onClose: () => void;
  /** The style GROUP id whose current version we optimize against. */
  styleId: string;
  /** The style's name (for the prompt header / step subtitle). */
  styleName: string;
  /** The description currently in effect — shown read-only above the
   *  input so the user has context for what they're asking to change.
   *  Optional because the detail might be loading. */
  currentDescription?: string;
}

/**
 * OptimizeStyleModal (2026-07-29 reversal — AI Optimize on the style
 * detail page).
 *
 * Two-step flow (mirrors the extract-style contract — no dual-write):
 *
 *   Step 1 (input):    user supplies a hint + optional LLM provider +
 *                      thinking toggle. POST /styles/{id}/optimize
 *                      (pure LLM, no persist) → returns
 *                      ``suggested_description``.
 *
 *   Step 2 (preview):  the candidate is shown in an EDITABLE TextArea
 *                      (the user can tweak the LLM output before
 *                      committing). A "set as current" checkbox
 *                      (default ON) + optional version_label input.
 *                      Confirm → POST /styles/{id}/versions with
 *                      source='AI' and the (possibly edited)
 *                      description. Cancel → nothing persisted.
 *
 * The two-step split is load-bearing: the optimize endpoint writes
 * nothing, so a user who dislikes the candidate just closes the modal —
 * no orphaned version rows to clean up. This is the structural fix for
 * the dual-write duplicate bug class.
 */
export function OptimizeStyleModal({
  open,
  onClose,
  styleId,
  styleName,
  currentDescription,
}: Props) {
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<StepOneForm>();
  const [step, setStep] = useState<Step>(0);

  // The LLM candidate, copied into an editable local state on arrival
  // so the user can tweak before commit. Empty string = not yet generated.
  const [draftDescription, setDraftDescription] = useState('');
  const [versionLabel, setVersionLabel] = useState('');
  const [setAsCurrent, setSetAsCurrent] = useState(true);

  const optimize = useOptimizeStyle(styleId);
  const createVersion = useCreateStyleVersion(styleId);
  const providersQuery = useLlmProviders();

  const reset = () => {
    setStep(0);
    setDraftDescription('');
    setVersionLabel('');
    setSetAsCurrent(true);
    form.resetFields();
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  // ---- Step 1 → 2: call the LLM, copy candidate into editable state ----
  const handleGenerate = async (values: StepOneForm) => {
    try {
      const res = await optimize.mutateAsync({
        user_input_text: values.user_input_text,
        provider_id: values.llmProviderId || undefined,
        // enable_thinking only applies when a provider is explicitly chosen;
        // otherwise the backend uses the model default.
        enable_thinking: values.llmProviderId ? values.enableThinking : undefined,
        max_tokens: values.max_tokens,
      });
      const candidate = res?.suggested_description ?? '';
      if (!candidate.trim()) {
        // The backend already guards empty replies with 422, but defend
        // in depth so a future contract change can't silently land the
        // user on step 2 with a blank TextArea.
        void message.warning('AI 返回为空，请调整提示后重试');
        return;
      }
      setDraftDescription(candidate);
      setStep(1);
    } catch (err) {
      void message.error(`优化失败：${err instanceof Error ? err.message : '未知错误'}`);
    }
  };

  // ---- Step 2 → commit: POST a new AI version ----
  const handleConfirm = async () => {
    if (!draftDescription.trim()) {
      void message.warning('描述不能为空');
      return;
    }
    if (versionLabel.length > 40) {
      void message.warning('版本标签最长 40 字');
      return;
    }
    try {
      await createVersion.mutateAsync({
        description: draftDescription,
        source: 'AI',
        version_label: versionLabel.trim() || undefined,
        set_as_current: setAsCurrent,
      });
      void message.success(
        setAsCurrent ? '已创建新版本并设为首选' : '已创建新版本（未切换首选）',
      );
      handleClose();
    } catch (err) {
      void message.error(`保存失败：${err instanceof Error ? err.message : '未知错误'}`);
    }
  };

  const generating = optimize.isPending;
  const committing = createVersion.isPending;

  return (
    <Modal
      title={`AI 优化文风 · ${styleName}`}
      open={open}
      onCancel={handleClose}
      width={760}
      destroyOnHidden
      footer={
        step === 0
          ? [
              <Button key="cancel" onClick={handleClose}>
                取消
              </Button>,
              <Button
                key="generate"
                type="primary"
                loading={generating}
                onClick={() => form.submit()}
              >
                生成候选
              </Button>,
            ]
          : [
              <Button key="back" onClick={() => setStep(0)} disabled={committing}>
                返回修改提示
              </Button>,
              <Button key="cancel" onClick={handleClose} disabled={committing}>
                取消（不保存）
              </Button>,
              <Button
                key="confirm"
                type="primary"
                loading={committing}
                onClick={handleConfirm}
              >
                确认创建
              </Button>,
            ]
      }
    >
      <Steps
        size="small"
        current={step}
        items={[
          { title: '输入改进方向' },
          { title: '预览与确认' },
        ]}
        style={{ marginBottom: 20 }}
      />

      {step === 0 ? (
        <Form<StepOneForm>
          form={form}
          layout="vertical"
          initialValues={{
            user_input_text: '',
            enableThinking: false,
            max_tokens: 2048,
          }}
          onFinish={handleGenerate}
        >
          {currentDescription ? (
            <Form.Item label="当前风格描述">
              <Paragraph
                type="secondary"
                style={{
                  whiteSpace: 'pre-wrap',
                  background: 'rgba(0,0,0,0.02)',
                  padding: 12,
                  borderRadius: 6,
                  marginBottom: 0,
                  maxHeight: 160,
                  overflow: 'auto',
                }}
              >
                {currentDescription}
              </Paragraph>
            </Form.Item>
          ) : null}
          <Form.Item
            name="user_input_text"
            label="改进方向 / 提示"
            rules={[
              { required: true, min: 1, max: 4000, message: '请输入 1~4000 字的改进提示' },
            ]}
            tooltip="告诉 AI 你希望如何调整当前风格，例如 压缩到 80 字以内、语气更克制、增加禁忌清单"
          >
            <TextArea
              rows={4}
              placeholder="例如：压缩到 80 字以内，句式更短，语气更克制，并补一段「禁忌」清单。"
            />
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
              is explicitly picked. Default OFF because optimize is a
              rewrite task where the CoT budget competes with the output
              length (the same finish_reason=length risk as extract). */}
          <Form.Item
            noStyle
            shouldUpdate={(prev, cur) => prev.llmProviderId !== cur.llmProviderId}
          >
            {({ getFieldValue }) =>
              getFieldValue('llmProviderId') ? (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Form.Item
                    name="enableThinking"
                    label="思考模式"
                    tooltip="GLM 系模型特有。关闭=直接出答案（快、省 token）；开启=先写思维链再出答案（慢，且思维链会占用 max_tokens 配额）。未选服务商时不生效。"
                  >
                    <Radio.Group>
                      <Radio.Button value={false}>关闭（推荐）</Radio.Button>
                      <Radio.Button value={true}>开启</Radio.Button>
                    </Radio.Group>
                  </Form.Item>
                </Space>
              ) : null
            }
          </Form.Item>
        </Form>
      ) : (
        <>
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message="候选已生成，你可以在下方直接编辑后再保存"
            description="确认创建会写入一个新版本（source=AI）。如果取消，本次候选不会保存——没有任何版本被创建。"
          />
          <Form.Item label="优化后的风格描述（可编辑）" required>
            <TextArea
              value={draftDescription}
              onChange={(e) => setDraftDescription(e.target.value)}
              rows={10}
              style={{ whiteSpace: 'pre-wrap' }}
            />
          </Form.Item>
          <Form.Item label="版本标签（可选）" tooltip="给这个版本起个名字，便于在版本列表里识别，例如 tone pass 2">
            <Input
              value={versionLabel}
              onChange={(e) => setVersionLabel(e.target.value)}
              maxLength={40}
              placeholder="例如：AI 优化 v1 / 更克制"
            />
          </Form.Item>
          <Form.Item>
            <Checkbox checked={setAsCurrent} onChange={(e) => setSetAsCurrent(e.target.checked)}>
              同时设为首选版本
            </Checkbox>
            <Text type="secondary" style={{ display: 'block', marginTop: 4, fontSize: 12 }}>
              勾选后，新创建的版本会成为该风格的当前生效版本；不勾选则只保留为历史版本。
            </Text>
          </Form.Item>
        </>
      )}
    </Modal>
  );
}
