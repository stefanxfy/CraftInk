'use client';

import { Descriptions, Skeleton, Space, Tag, Tooltip, Typography } from 'antd';

import { useLlmProviders, useMaterials, useStyles } from '../../lib/api/hooks';
import type { TaskDetail } from '../../types';

const { Text, Paragraph } = Typography;

interface Props {
  task: TaskDetail;
}

/** 右栏「任务信息」卡片 — 展示本次任务选择的配置。
 *
 *  **2026-07-29 reversal (B4 fix).** A task pins a specific style
 *  VERSION, not the style group. The route now returns a rich
 *  ``task.style`` snapshot (group name + the pinned version row the
 *  drafter actually read). We prefer that snapshot — it's authoritative
 *  and doesn't depend on the styles list being loaded. The styles-list
 *  matcher is kept as a FALLBACK for older task rows whose detail
 *  response predates the snapshot, or for the transient case where the
 *  version couldn't be resolved.
 *
 *  The pinned version is shown as a Tag + tooltip so the user can tell
 *  WHICH version was in effect when the task ran — important when the
 *  style has since been re-optimized to a different current version. */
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

  // B4 fix: prefer the rich snapshot (authoritative, no list dependency),
  // fall back to the styles-list matcher on the GROUP id for older rows.
  const styleSnapshot = task.style ?? null;
  const styleName =
    styleSnapshot?.style_name ??
    (task.style_id ? (styles.data ?? []).find((s) => s.id === task.style_id)?.name : undefined);
  const pinnedVersion = styleSnapshot?.style_version ?? null;

  const provider = task.llm_provider_config_id
    ? (providers.data ?? []).find((p) => p.id === task.llm_provider_config_id)
    : undefined;
  const selectedMaterials = (materials.data ?? []).filter((m) =>
    task.selected_material_ids.includes(m.id),
  );

  return (
    <Descriptions column={1} size="small" colon={false}>
      <Descriptions.Item label="写作风格">
        {styleName ? (
          <Space size={6} wrap>
            <span>{styleName}</span>
            {pinnedVersion ? (
              <Tooltip
                title={
                  <div>
                    <div>任务创建时锁定的版本：</div>
                    <div>{pinnedVersion.version_label || '未命名版本'}（{pinnedVersion.source}）</div>
                    <div style={{ opacity: 0.7, marginTop: 4 }}>
                      该版本为快照，不会随后续「设为首选」变化而改变。
                    </div>
                  </div>
                }
              >
                <Tag color={pinnedVersion.source === 'AI' ? 'purple' : pinnedVersion.source === 'EXTRACTED' ? 'cyan' : 'blue'}>
                  {pinnedVersion.version_label || '默认版本'}
                </Tag>
              </Tooltip>
            ) : null}
          </Space>
        ) : (
          <Text type="secondary">—</Text>
        )}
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
