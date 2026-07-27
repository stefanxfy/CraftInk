'use client';

import {
  Alert,
  Badge,
  Button,
  Card,
  Empty,
  Modal,
  Popconfirm,
  Skeleton,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useMemo, useState } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';

import { ImportDrawer } from '../../components/knowledge/ImportDrawer';
import { SearchBar } from '../../components/knowledge/SearchBar';
import { ApiError } from '../../lib/api/client';
import {
  useArchiveMaterial,
  useCreateDirectory,
  useDirectories,
  useMaterials,
  useMoveMaterial,
  useRetryMaterial,
} from '../../lib/api/hooks';
import type { MaterialDto, MaterialSearchFilters, MaterialStatus } from '../../types';
import { useUiStore } from '../../stores/ui';

const { Title, Text } = Typography;

const STATUS_LABEL: Record<MaterialStatus, { label: string; tone: 'processing' | 'success' | 'error' | 'default' }> = {
  IMPORTING: { label: '导入中', tone: 'processing' },
  READY: { label: '就绪', tone: 'success' },
  FAILED: { label: '失败', tone: 'error' },
  ARCHIVED: { label: '已归档', tone: 'default' },
};

const TYPE_LABEL: Record<string, string> = {
  MARKDOWN: 'Markdown',
  WEB: 'Web',
  PROJECT: '项目',
};

interface DirectoryEntry {
  id: string;
  name: string;
  parent_id?: string | null;
  path: string;
}

export function KnowledgeView() {
  const router = useRouter();
  const confirmDestructive = useUiStore((s) => s.confirmDestructive);
  const [importOpen, setImportOpen] = useState(false);
  const [filters, setFilters] = useState<MaterialSearchFilters>({});
  const [createDirOpen, setCreateDirOpen] = useState(false);

  const directoriesQuery = useDirectories();
  const directories: DirectoryEntry[] = useMemo(
    () => directoriesQuery.data ?? [],
    [directoriesQuery.data],
  );

  const materialsQuery = useMaterials(filters);
  const materials: MaterialDto[] = materialsQuery.data ?? [];

  const archive = useArchiveMaterial();
  const retry = useRetryMaterial();
  const move = useMoveMaterial();
  const createDirectory = useCreateDirectory();

  async function handleArchive(m: MaterialDto) {
    try {
      await archive.mutateAsync(m.id);
      message.success(`已归档: ${m.name}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : String(err));
    }
  }

  async function handleRetry(m: MaterialDto) {
    try {
      await retry.mutateAsync(m.id);
      message.success(`已重新提交: ${m.name}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : String(err));
    }
  }

  async function handleMove(m: MaterialDto, directoryId: string) {
    try {
      await move.mutateAsync({ materialId: m.id, directoryId });
      message.success(`已移动: ${m.name}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : String(err));
    }
  }

  const columns: ColumnsType<MaterialDto> = [
    {
      title: '名称',
      dataIndex: 'name',
      render: (name: string, row) => (
        <Link href={`/knowledge/${row.id}`} style={{ color: '#1F1B16' }}>
          {name}
        </Link>
      ),
      width: 240,
    },
    {
      title: '类型',
      dataIndex: 'material_type',
      width: 90,
      render: (t: string) => <Tag color="default">{TYPE_LABEL[t] ?? t}</Tag>,
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (status: MaterialStatus) => {
        const meta = STATUS_LABEL[status] ?? { label: status, tone: 'default' as const };
        return <Badge status={meta.tone} text={meta.label} />;
      },
    },
    {
      title: '标签',
      dataIndex: 'tags',
      render: (tags: string[]) => (
        <Space size={4} wrap>
          {tags.length === 0 && <Text type="secondary">—</Text>}
          {tags.map((t) => (
            <Tag key={t} color="orange">
              {t}
            </Tag>
          ))}
        </Space>
      ),
    },
    {
      title: 'Chunks',
      dataIndex: 'chunk_count',
      width: 80,
      render: (n?: number) => n ?? 0,
    },
    {
      title: '重试',
      dataIndex: 'retry_count',
      width: 70,
    },
    {
      title: '更新于',
      dataIndex: 'updated_at',
      width: 170,
      render: (s: string) => new Date(s).toLocaleString(),
    },
    {
      title: '操作',
      key: 'actions',
      width: 220,
      render: (_v, m) => (
        <Space size={4}>
          <Tooltip title="查看详情">
            <Button size="small" type="link" onClick={() => router.push(`/knowledge/${m.id}`)}>
              详情
            </Button>
          </Tooltip>
          {m.status === 'FAILED' && (
            <Button size="small" type="link" onClick={() => handleRetry(m)} loading={retry.isPending}>
              重试
            </Button>
          )}
          {m.status !== 'ARCHIVED' && (
            <Button
              size="small"
              type="link"
              danger
              onClick={() =>
                confirmDestructive(m.id, `归档素材「${m.name}」?`, () => handleArchive(m))
              }
            >
              归档
            </Button>
          )}
          {directories.length > 0 && (
            <MoveInline material={m} directories={directories} onMove={(dirId) => handleMove(m, dirId)} />
          )}
        </Space>
      ),
    },
  ];

  return (
    <div>
      <Title level={3} style={{ marginBottom: 4 }}>
        知识库
      </Title>
      <Text type="secondary">Markdown / Web / 项目 ZIP 统一管理;支持目录、标签、按关键词检索。</Text>

      <Card style={{ marginTop: 16 }}>
        <Space style={{ width: '100%', marginBottom: 12 }} direction="vertical" size={8}>
          <SearchBar directories={directories} value={filters} onChange={setFilters} />
          <Space style={{ width: '100%', justifyContent: 'space-between' }}>
            <Space>
              <Button type="primary" onClick={() => setImportOpen(true)}>
                导入素材
              </Button>
              <Button onClick={() => setCreateDirOpen(true)}>新建目录</Button>
            </Space>
            <Button onClick={() => materialsQuery.refetch()} loading={materialsQuery.isFetching}>
              刷新
            </Button>
          </Space>
        </Space>

        {materialsQuery.error && (
          <Alert
            type="error"
            showIcon
            message="加载失败"
            description={
              materialsQuery.error instanceof ApiError
                ? `${materialsQuery.error.code}: ${materialsQuery.error.message}`
                : String(materialsQuery.error)
            }
            style={{ marginBottom: 12 }}
          />
        )}

        {materialsQuery.isLoading ? (
          <Skeleton active paragraph={{ rows: 6 }} />
        ) : materials.length === 0 ? (
          <Empty description="还没有素材。点击「导入素材」开始。" />
        ) : (
          <Table<MaterialDto>
            rowKey="id"
            dataSource={materials}
            columns={columns}
            pagination={{ pageSize: 20, showSizeChanger: false }}
          />
        )}
      </Card>

      <ImportDrawer
        open={importOpen}
        onClose={() => setImportOpen(false)}
        directories={directories}
      />
      <CreateDirectoryModal
        open={createDirOpen}
        onClose={() => setCreateDirOpen(false)}
        directories={directories}
        onSubmit={async (values) => {
          try {
            await createDirectory.mutateAsync(values);
            message.success('目录已创建');
            setCreateDirOpen(false);
          } catch (err) {
            message.error(err instanceof ApiError ? err.message : String(err));
          }
        }}
        loading={createDirectory.isPending}
      />
    </div>
  );
}

interface CreateDirectoryModalProps {
  open: boolean;
  onClose: () => void;
  directories: DirectoryEntry[];
  loading: boolean;
  onSubmit: (values: { name: string; parent_id?: string | null }) => Promise<void>;
}

function CreateDirectoryModal({ open, onClose, directories, loading, onSubmit }: CreateDirectoryModalProps) {
  const [name, setName] = useState('');
  const [parentId, setParentId] = useState<string | undefined>(undefined);

  function reset() {
    setName('');
    setParentId(undefined);
  }

  return (
    <Modal
      title="新建目录"
      open={open}
      onCancel={() => {
        reset();
        onClose();
      }}
      onOk={async () => {
        if (!name.trim()) {
          message.warning('请填写目录名');
          return;
        }
        await onSubmit({ name: name.trim(), parent_id: parentId ?? null });
        reset();
      }}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Space direction="vertical" style={{ width: '100%' }}>
        <label>名称</label>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="如：技术笔记"
          style={{ width: '100%', padding: '4px 11px', border: '1px solid #d9d9d9', borderRadius: 6 }}
        />
        <label>父目录</label>
        <select
          value={parentId ?? ''}
          onChange={(e) => setParentId(e.target.value || undefined)}
          style={{ width: '100%', padding: '4px 11px', border: '1px solid #d9d9d9', borderRadius: 6 }}
        >
          <option value="">（根目录）</option>
          {directories.map((d) => (
            <option key={d.id} value={d.id}>
              {d.path || d.name}
            </option>
          ))}
        </select>
      </Space>
    </Modal>
  );
}

interface MoveInlineProps {
  material: MaterialDto;
  directories: DirectoryEntry[];
  onMove: (directoryId: string) => void;
}

function MoveInline({ material, directories, onMove }: MoveInlineProps) {
  const otherDirs = directories.filter((d) => d.id !== material.directory_id);
  if (otherDirs.length === 0) return null;
  return (
    <Popconfirm
      title="移动到目录"
      description={
        <select
          id={`move-target-${material.id}`}
          defaultValue={otherDirs[0].id}
          style={{ width: '100%', padding: '4px 8px', border: '1px solid #d9d9d9', borderRadius: 4 }}
        >
          {otherDirs.map((d) => (
            <option key={d.id} value={d.id}>
              {d.path || d.name}
            </option>
          ))}
        </select>
      }
      onConfirm={() => {
        const el = document.getElementById(`move-target-${material.id}`) as HTMLSelectElement | null;
        if (el) onMove(el.value);
      }}
      okText="移动"
      cancelText="取消"
    >
      <Button size="small" type="link">
        移动
      </Button>
    </Popconfirm>
  );
}
