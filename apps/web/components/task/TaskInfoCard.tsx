'use client';

import { Descriptions, Skeleton, Space, Tag, Typography } from 'antd';

import { useLlmProviders, useMaterials, useStyles } from '../../lib/api/hooks';
import type { TaskDetail } from '../../types';

const { Text, Paragraph } = Typography;

interface Props {
  task: TaskDetail;
}

/** 右栏「任务信息」卡片 — 展示本次任务选择的配置。名称（风格/服务商/素材）
 *  由前端用现有列表 hook 按 id 匹配，后端 detail 只返回 id，不额外查询。 */
export function TaskInfoCard({ task }: Props) {
  const styles = useStyles();
  const providers = useLlmProviders();
  const materials = useMaterials();

  // Skeleton only on the very first load (before any list resolves); once any
  // list is cached we render what we have and let the rest stream in.
  const anyLoaded = styles.data || providers.data || materials.data;
  if ((styles.isLoading || providers.isLoading || materials.isLoading) && !anyLoaded) {
    return <Skeleton active paragraph={{ rows: 4 }} />;
  }

  const style = task.style_id ? (styles.data ?? []).find((s) => s.id === task.style_id) : undefined;
  const provider = task.llm_provider_config_id
    ? (providers.data ?? []).find((p) => p.id === task.llm_provider_config_id)
    : undefined;
  const selectedMaterials = (materials.data ?? []).filter((m) =>
    task.selected_material_ids.includes(m.id),
  );

  return (
    <Descriptions column={1} size="small" colon={false}>
      <Descriptions.Item label="写作风格">
        {style?.name ?? <Text type="secondary">—</Text>}
      </Descriptions.Item>
      <Descriptions.Item label="创作指引">
        {task.writing_guidance ? (
          <Paragraph
            ellipsis={{ rows: 2, tooltip: task.writing_guidance }}
            style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}
          >
            {task.writing_guidance}
          </Paragraph>
        ) : (
          <Text type="secondary">无</Text>
        )}
      </Descriptions.Item>
      <Descriptions.Item label="LLM 服务商">
        {provider ? (
          <Space size={6}>
            <span>{provider.display_name}</span>
            <Text type="secondary">{provider.model_name}</Text>
          </Space>
        ) : (
          <Text type="secondary">—</Text>
        )}
      </Descriptions.Item>
      <Descriptions.Item label="最大反思轮数">{task.max_reflection_rounds}</Descriptions.Item>
      <Descriptions.Item label="开启联网搜索">
        {task.web_search_enabled ? '是' : '否'}
      </Descriptions.Item>
      <Descriptions.Item label="引用素材">
        {selectedMaterials.length > 0 ? (
          <Space size={[4, 4]} wrap>
            {selectedMaterials.map((m) => (
              <Tag key={m.id}>{m.name}</Tag>
            ))}
          </Space>
        ) : (
          <Text type="secondary">无</Text>
        )}
      </Descriptions.Item>
    </Descriptions>
  );
}
