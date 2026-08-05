'use client';

import {
  Alert,
  Badge,
  Breadcrumb,
  Button,
  Card,
  Collapse,
  Descriptions,
  Empty,
  Skeleton,
  Space,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useMemo } from 'react';

import { ApiError } from '../../lib/api/client';
import {
  useArchiveMaterial,
  useDeleteMaterial,
  useMaterialChunks,
  useMaterialDetail,
  useRestoreMaterial,
  useRetryMaterial,
} from '../../lib/api/hooks';
import { useUiStore } from '../../stores/ui';

const { Title, Text } = Typography;

interface MaterialDetailViewProps {
  materialId: string;
}

export function MaterialDetailView({ materialId }: MaterialDetailViewProps) {
  const confirmDestructive = useUiStore((s) => s.confirmDestructive);
  const router = useRouter();
  const detailQuery = useMaterialDetail(materialId);
  const chunksQuery = useMaterialChunks(materialId);
  const archive = useArchiveMaterial();
  const restore = useRestoreMaterial();
  const deleteMaterial = useDeleteMaterial();
  const retry = useRetryMaterial();

  const material = detailQuery.data;
  const chunks = useMemo(() => chunksQuery.data ?? [], [chunksQuery.data]);

  if (detailQuery.isLoading) return <Skeleton active paragraph={{ rows: 6 }} />;
  if (detailQuery.error) {
    return (
      <Alert
        type="error"
        showIcon
        message="加载素材失败"
        description={
          detailQuery.error instanceof ApiError
            ? `${detailQuery.error.code}: ${detailQuery.error.message}`
            : String(detailQuery.error)
        }
      />
    );
  }
  if (!material) {
    return <Empty description="素材不存在或已被删除" />;
  }

  const statusTone =
    material.status === 'READY'
      ? 'success'
      : material.status === 'FAILED'
        ? 'error'
        : material.status === 'IMPORTING'
          ? 'processing'
          : 'default';

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={16}>
      <Breadcrumb
        items={[
          { title: <Link href="/knowledge">知识库</Link> },
          { title: material.name },
        ]}
      />

      <Card>
        <Space direction="vertical" size={8} style={{ width: '100%' }}>
          <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
            <Space wrap>
              <Title level={3} style={{ margin: 0 }}>
                {material.name}
              </Title>
              <Tag color="default">{material.material_type}</Tag>
              <Badge
                status={statusTone as 'success' | 'error' | 'processing' | 'default'}
                text={
                  (
                    {
                        IMPORTING: '导入中',
                        READY: '就绪',
                        FAILED: '失败',
                        ARCHIVED: '已归档',
                      } as const
                  )[material.status]
                }
              />
            </Space>
            <Space>
              {material.status === 'FAILED' && (
                <Button
                  loading={retry.isPending}
                  onClick={async () => {
                    try {
                      await retry.mutateAsync(material.id);
                      message.success('已重新提交导入');
                    } catch (err) {
                      message.error(err instanceof ApiError ? err.message : String(err));
                    }
                  }}
                >
                  重试导入
                </Button>
              )}
              {material.status !== 'ARCHIVED' && (
                <Button
                  danger
                  loading={archive.isPending}
                  onClick={() =>
                    confirmDestructive(material.id, `归档素材「${material.name}」?`, async () => {
                      try {
                        await archive.mutateAsync(material.id);
                        message.success('已归档');
                      } catch (err) {
                        message.error(err instanceof ApiError ? err.message : String(err));
                      }
                    })
                  }
                >
                  归档
                </Button>
              )}
              {material.status === 'ARCHIVED' && (
                <>
                  <Button
                    loading={restore.isPending}
                    onClick={async () => {
                      try {
                        await restore.mutateAsync(material.id);
                        message.success('已恢复');
                      } catch (err) {
                        message.error(
                          err instanceof ApiError ? err.message : String(err),
                        );
                      }
                    }}
                  >
                    恢复
                  </Button>
                  <Button
                    danger
                    loading={deleteMaterial.isPending}
                    onClick={() =>
                      confirmDestructive(
                        material.id,
                        `删除素材「${material.name}」?将永久删除素材、分片、向量,操作不可撤销。`,
                        async () => {
                          try {
                            await deleteMaterial.mutateAsync(material.id);
                            message.success('已删除');
                            router.push('/knowledge');
                          } catch (err) {
                            message.error(
                              err instanceof ApiError
                                ? err.message
                                : String(err),
                            );
                          }
                        },
                      )
                    }
                  >
                    删除
                  </Button>
                </>
              )}
            </Space>
          </Space>

          {material.tags.length > 0 && (
            <Space size={4} wrap>
              {material.tags.map((t) => (
                <Tag key={t} color="orange">
                  {t}
                </Tag>
              ))}
            </Space>
          )}

          {material.import_error && (
            <Alert
              type="error"
              showIcon
              message={`导入失败: ${(material.import_error as { code?: string }).code ?? 'UNKNOWN'}`}
              description={(material.import_error as { message?: string }).message ?? ''}
            />
          )}
        </Space>
      </Card>

      <Tabs
        defaultActiveKey="content"
        items={[
          {
            key: 'content',
            label: `内容 (${material.chunk_count ?? 0} chunks)`,
            children:
              chunksQuery.isLoading ? (
                <Skeleton active paragraph={{ rows: 4 }} />
              ) : chunks.length === 0 ? (
                <Empty description={material.status === 'IMPORTING' ? '正在导入...' : '该素材没有可显示的 chunk'} />
              ) : (
                <ChunksList chunks={chunks} />
              ),
          },
          {
            key: 'meta',
            label: '元数据',
            children: (
              <Card>
                <Descriptions column={1} bordered size="small">
                  <Descriptions.Item label="ID">{material.id}</Descriptions.Item>
                  <Descriptions.Item label="类型">{material.material_type}</Descriptions.Item>
                  <Descriptions.Item label="状态">{material.status}</Descriptions.Item>
                  <Descriptions.Item label="目录">
                    {material.directory_id ? (
                      <Text type="secondary">{material.directory_id}</Text>
                    ) : (
                      <Text type="secondary">（根目录）</Text>
                    )}
                  </Descriptions.Item>
                  <Descriptions.Item label="重试次数">{material.retry_count}</Descriptions.Item>
                  <Descriptions.Item label="Chunks">{material.chunk_count ?? 0}</Descriptions.Item>
                  <Descriptions.Item label="来源任务">
                    {material.source_task_id ? (
                      <Link href={`/tasks/${material.source_task_id}`}>{material.source_task_id}</Link>
                    ) : (
                      <Text type="secondary">—</Text>
                    )}
                  </Descriptions.Item>
                  <Descriptions.Item label="创建于">
                    {new Date(material.created_at).toLocaleString()}
                  </Descriptions.Item>
                  <Descriptions.Item label="更新于">
                    {new Date(material.updated_at).toLocaleString()}
                  </Descriptions.Item>
                </Descriptions>
              </Card>
            ),
          },
        ]}
      />
    </Space>
  );
}

interface ChunksListProps {
  chunks: Array<{ id: string; ordinal: number; content_md: string; token_count: number }>;
}

function ChunksList({ chunks }: ChunksListProps) {
  return (
    <Collapse
      accordion={false}
      items={chunks.map((c) => ({
        key: c.id,
        label: (
          <Space>
            <Text strong>#{c.ordinal}</Text>
            <Text type="secondary">{c.token_count} tokens</Text>
          </Space>
        ),
        children: (
          <pre
            style={{
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-word',
              background: 'var(--paper, #F7F5F0)',
              padding: 12,
              borderRadius: 6,
              margin: 0,
              fontFamily: 'inherit',
            }}
          >
            {c.content_md}
          </pre>
        ),
      }))}
    />
  );
}
