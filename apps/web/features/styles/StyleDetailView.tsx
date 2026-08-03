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
import { useRouter } from 'next/navigation';
import { useState } from 'react';

import { CreateStyleVersionModal } from '../../components/style/CreateStyleVersionModal';
import { OptimizeStyleModal } from '../../components/style/OptimizeStyleModal';
import { StyleEvolutionHistory } from '../../components/style/StyleEvolutionHistory';
import { StyleVersionList } from '../../components/style/StyleVersionList';
import { useStyleDetail, useUpdateStyle } from '../../lib/api/hooks';

const { Title } = Typography;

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
  const [createOpen, setCreateOpen] = useState(false);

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
      {/* Header:左侧返回+标题,右侧版本操作区(新建版本 / AI 优化)。
          两个创作入口集中到右上角,卡片内只留低频的「保存名称」。 */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: 16,
          gap: 12,
          flexWrap: 'wrap',
        }}
      >
        <Space>
          <Button onClick={() => router.push('/styles')}>← 返回列表</Button>
          <Title level={3} style={{ margin: 0 }}>
            {style.name}
          </Title>
        </Space>
        <Space>
          {/* 手动新建版本:以当前首选版本为基地预填,人手撰写文风(source=MANUAL)。 */}
          <Button onClick={() => setCreateOpen(true)}>新建版本</Button>
          {/* AI 优化是创作动作(每次调风格都走它),设为主按钮。 */}
          <Button type="primary" onClick={() => setOptimizeOpen(true)}>
            AI 优化
          </Button>
        </Space>
      </div>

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
            {/* 创作入口(新建版本 / AI 优化)已上移到 header 右上角;
                卡片内只留低频的「保存名称」metadata 改动。 */}
            <Button htmlType="submit" loading={updateStyle.isPending}>
              保存名称
            </Button>
          </Form.Item>
        </Form>
      </Card>

      {/* The "进化建议（待裁决）" review queue moved to the article-task
          detail page's right column (below ReviewPanel) so verdicts sit
          next to the source rework they came from. History stays here
          because it's style-scoped, not task-scoped. */}
      <StyleEvolutionHistory styleId={styleId} />

      <StyleVersionList styleId={styleId} currentVersionId={style.current_version_id} />

      <CreateStyleVersionModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        styleId={styleId}
        styleName={style.name}
        baseDescription={currentVersion?.description}
      />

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
