'use client';

import {
  App as AntApp,
  Button,
  Card,
  Descriptions,
  Empty,
  Form,
  Input,
  Skeleton,
  Space,
  Typography,
} from 'antd';
import { useState } from 'react';
import { useRouter } from 'next/navigation';

import { useStyleDetail, useUpdateStyle } from '../../lib/api/hooks';
import { OptimizeStyleModal } from '../../components/style/OptimizeStyleModal';
import { StyleVersionList } from '../../components/style/StyleVersionList';

const { Title } = Typography;
const { TextArea } = Input;

interface Props {
  styleId: string;
}

/**
 * StyleDetailView (2026-07-29 reversal).
 *
 * Two editable surfaces:
 *
 *   1. Group metadata (name) — PATCH /v1/styles/{id} with ``name`` only.
 *      The old single "description" field is GONE from the group; the
 *      description lives on versions now. Editing the description is
 *      done via the "AI 优化" modal (creates a new version) or by
 *      appending a MANUAL version through the version-list.
 *
 *   2. Version history — the StyleVersionList shows every version with
 *      set-current / delete affordances. The current version's
 *      description is shown read-only above the name field so the user
 *      sees "what's in effect right now" without scrolling.
 *
 * The "AI 优化" button opens OptimizeStyleModal (two-step: input →
 * preview → confirm-creates-version). It passes the current version's
 * description as context.
 */
export function StyleDetailView({ styleId }: Props) {
  const router = useRouter();
  const { message } = AntApp.useApp();
  const detail = useStyleDetail(styleId);
  const updateStyle = useUpdateStyle(styleId);

  const [optimizeOpen, setOptimizeOpen] = useState(false);

  // The edit form only carries the GROUP name now. Description edits
  // go through the optimize modal / version-list (which create version
  // rows, not mutate the group).
  const [editForm] = Form.useForm<{ name: string }>();

  if (detail.isLoading) return <Skeleton active paragraph={{ rows: 8 }} />;
  if (detail.isError || !detail.data) {
    return (
      <Empty description={`无法加载风格 ${styleId}`}>
        <Button onClick={() => router.push('/styles')}>返回列表</Button>
      </Empty>
    );
  }

  const style = detail.data;
  const currentVersion = style.current_version ?? null;

  const handleSave = async (values: { name: string }) => {
    try {
      await updateStyle.mutateAsync({ name: values.name });
      void message.success('名称已保存');
    } catch (err) {
      void message.error(`保存失败：${err instanceof Error ? err.message : ''}`);
    }
  };

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Button onClick={() => router.push('/styles')}>← 返回列表</Button>
        <Title level={3} style={{ margin: 0 }}>
          {style.name}
        </Title>
      </Space>

      <Card style={{ marginBottom: 16 }}>
        <Descriptions size="small" column={2} style={{ marginBottom: 16 }}>
          <Descriptions.Item label="风格 ID">{style.id}</Descriptions.Item>
          <Descriptions.Item label="创建时间">
            {new Date(style.created_at).toLocaleString()}
          </Descriptions.Item>
          <Descriptions.Item label="更新时间">
            {new Date(style.updated_at).toLocaleString()}
          </Descriptions.Item>
          <Descriptions.Item label="当前生效版本">
            {currentVersion
              ? `${currentVersion.version_label || '未命名版本'} (${currentVersion.source})`
              : '——（无当前版本，请创建一个版本）'}
          </Descriptions.Item>
        </Descriptions>

        {/* Read-only view of the description currently in effect. The
            only way to CHANGE it is to create a new version (AI 优化
            modal or append via the list), so this is intentionally
            non-editable — no accidental in-place mutation. */}
        {currentVersion ? (
          <div style={{ marginBottom: 16 }}>
            <Typography.Text type="secondary">当前风格描述</Typography.Text>
            <Typography.Paragraph
              style={{
                whiteSpace: 'pre-wrap',
                background: 'rgba(0,0,0,0.02)',
                padding: 12,
                borderRadius: 6,
                marginTop: 8,
                marginBottom: 0,
                maxHeight: 240,
                overflow: 'auto',
              }}
            >
              {currentVersion.description}
            </Typography.Paragraph>
          </div>
        ) : null}

        <Form
          form={editForm}
          layout="vertical"
          initialValues={{ name: style.name }}
          onFinish={handleSave}
        >
          <Form.Item
            name="name"
            label="风格名称"
            rules={[{ required: true, min: 1, max: 120 }]}
            extra="修改名称会同步到该风格的所有版本（名称属于风格本身，不属于某个版本）。"
          >
            <Input />
          </Form.Item>
          <Form.Item>
            {/* AI 优化是创作动作,通常点得更多(每次调整风格都走它),
                设为主按钮;保存名称是低频 metadata 改动,降为 default。 */}
            <Space>
              <Button onClick={() => setOptimizeOpen(true)} type="primary">
                AI 优化
              </Button>
              <Button htmlType="submit" loading={updateStyle.isPending}>
                保存名称
              </Button>
            </Space>
          </Form.Item>
        </Form>
      </Card>

      <StyleVersionList styleId={styleId} currentVersionId={style.current_version_id} />

      <OptimizeStyleModal
        open={optimizeOpen}
        onClose={() => setOptimizeOpen(false)}
        styleId={styleId}
        styleName={style.name}
        currentDescription={currentVersion?.description}
      />
    </div>
  );
}
