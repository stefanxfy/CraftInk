'use client';

import { Button, Empty, Input, Popover, Space, Tag, Tree, Typography } from 'antd';
import type { TreeDataNode } from 'antd';
import { useMemo, useState } from 'react';

import { useDirectories, useMaterials } from '../../lib/api/hooks';
import type { DirectoryDto, MaterialDto } from '../../types';

const { Text } = Typography;

const UNASSIGNED_KEY = 'directory:__unassigned__';
const DIR_PREFIX = 'directory:';
const MATERIAL_PREFIX = 'material:';
const READY_STATUS = 'READY';

/** Build the material-node suffix used as the Tree key. Exported so the
 *  consumer's submit handler can recover the id from `value[]` round-trip. */
export const materialKey = (id: string) => `${MATERIAL_PREFIX}${id}`;
const directoryKey = (id: string) => `${DIR_PREFIX}${id}`;

interface Props {
  /** Selected material ids (controlled). */
  value: string[];
  onChange: (ids: string[]) => void;
  placeholder?: string;
  disabled?: boolean;
}

/** Build the tree: top-level = directory nodes (with full `path` as label,
 *  not checkable), leaves = READY materials (checkable). Materials without a
 *  `directory_id` are gathered under a virtual "未分类" root. Directories
 *  with no READY children are omitted entirely so the tree stays useful. */
function buildTreeData(
  directories: DirectoryDto[],
  materials: MaterialDto[],
): TreeDataNode[] {
  const ready = materials.filter((m) => m.status === READY_STATUS);

  const materialsByDir = new Map<string, MaterialDto[]>();
  const unassigned: MaterialDto[] = [];
  for (const m of ready) {
    if (m.directory_id) {
      const list = materialsByDir.get(m.directory_id) ?? [];
      list.push(m);
      materialsByDir.set(m.directory_id, list);
    } else {
      unassigned.push(m);
    }
  }

  const sortedDirs = [...directories].sort((a, b) => a.path.localeCompare(b.path));

  const dirNodes: TreeDataNode[] = [];
  for (const d of sortedDirs) {
    const mats = materialsByDir.get(d.id);
    if (!mats || mats.length === 0) continue;
    dirNodes.push({
      key: directoryKey(d.id),
      title: d.path || d.name,
      selectable: false,
      checkable: false,
      children: mats
        .slice()
        .sort((a, b) => a.name.localeCompare(b.name))
        .map<TreeDataNode>((m) => ({
          key: materialKey(m.id),
          title: m.name,
          selectable: false,
          checkable: true,
          isLeaf: true,
        })),
    });
  }

  if (unassigned.length > 0) {
    dirNodes.push({
      key: UNASSIGNED_KEY,
      title: '未分类',
      selectable: false,
      checkable: false,
      children: unassigned
        .slice()
        .sort((a, b) => a.name.localeCompare(b.name))
        .map<TreeDataNode>((m) => ({
          key: materialKey(m.id),
          title: m.name,
          selectable: false,
          checkable: true,
          isLeaf: true,
        })),
    });
  }

  return dirNodes;
}

/** Recursively prune tree nodes whose subtree doesn't match the search term.
 *  Returns an empty array when no node matches. */
function filterTree(nodes: TreeDataNode[], q: string): TreeDataNode[] {
  const out: TreeDataNode[] = [];
  for (const n of nodes) {
    const titleStr = String(n.title ?? '');
    const selfMatch = titleStr.toLowerCase().includes(q);
    const filteredChildren = n.children ? filterTree(n.children, q) : [];
    if (selfMatch || filteredChildren.length > 0) {
      out.push({ ...n, children: filteredChildren });
    }
  }
  return out;
}

/**
 * KnowledgeArticlePicker (US2 / FR-004).
 *
 * Dropdown-shaped multi-select picker for knowledge-base materials, shown
 * when the user creates a style in "extract from samples" mode. Opens a
 * Popover containing a directory → article Tree (checkable). Only READY
 * materials are selectable; non-READY statuses are filtered out entirely.
 *
 * The picked ids are passed back via `onChange`; the consumer is responsible
 * for assembling `sample_articles: [{title, content_md}]` for the `/extract`
 * endpoint (the picker does not store or fetch content).
 */
export function KnowledgeArticlePicker({
  value,
  onChange,
  placeholder = '从知识库选择参考文章',
  disabled = false,
}: Props) {
  const [search, setSearch] = useState('');
  const [open, setOpen] = useState(false);

  const directoriesQuery = useDirectories();
  const materialsQuery = useMaterials();

  const directories = useMemo(
    () => directoriesQuery.data ?? [],
    [directoriesQuery.data],
  );
  const materials = useMemo(
    () => materialsQuery.data ?? [],
    [materialsQuery.data],
  );

  const treeData = useMemo(
    () => buildTreeData(directories, materials),
    [directories, materials],
  );

  const filteredTreeData = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return treeData;
    return filterTree(treeData, q);
  }, [treeData, search]);

  const checkedKeys = useMemo(
    () => value.map(materialKey),
    [value],
  );

  const handleCheck = (keys: React.Key[] | { checked: React.Key[]; halfChecked: React.Key[] }) => {
    // AntD Tree onCheck signature differs by `checkStrictly`; the non-strict
    // form returns an array, the strict form returns `{ checked, halfChecked }.
    const checked = Array.isArray(keys) ? keys : keys.checked;
    const ids = (checked as string[])
      .filter((k) => typeof k === 'string' && k.startsWith(MATERIAL_PREFIX))
      .map((k) => k.slice(MATERIAL_PREFIX.length));
    onChange(ids);
  };

  const selectedMaterials = useMemo(
    () =>
      materials
        .filter((m) => value.includes(m.id) && m.status === READY_STATUS)
        .sort((a, b) => a.name.localeCompare(b.name)),
    [materials, value],
  );

  const headerLabel =
    selectedMaterials.length === 0
      ? '尚未选择'
      : `已选 ${selectedMaterials.length} 篇`;

  const popoverContent = (
    <div style={{ width: 400, display: 'flex', flexDirection: 'column' }}>
      <Space
        style={{
          width: '100%',
          justifyContent: 'space-between',
          marginBottom: 8,
        }}
      >
        <Text type="secondary" style={{ fontSize: 12 }}>
          {headerLabel}
        </Text>
        {selectedMaterials.length > 0 && (
          <Button
            type="link"
            size="small"
            onClick={() => onChange([])}
            style={{ padding: 0, fontSize: 12 }}
          >
            清空
          </Button>
        )}
      </Space>
      <Input
        placeholder="按名称筛选"
        allowClear
        value={search}
        onChange={(e) => setSearch(e.target.value)}
        style={{ marginBottom: 8 }}
      />
      <div
        style={{
          maxHeight: 360,
          overflowY: 'auto',
          border: '1px solid #f0f0f0',
          borderRadius: 4,
          padding: '4px 0',
        }}
      >
        {materialsQuery.isLoading || directoriesQuery.isLoading ? (
          <Empty
            description="加载中"
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            style={{ margin: '12px 0' }}
          />
        ) : filteredTreeData.length === 0 ? (
          <Empty
            description={
              search.trim()
                ? '没有匹配的文章'
                : '知识库中没有 READY 状态的素材'
            }
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            style={{ margin: '12px 0' }}
          />
        ) : (
          <Tree
            treeData={filteredTreeData}
            checkable
            defaultExpandAll
            checkedKeys={checkedKeys}
            onCheck={handleCheck}
            blockNode
          />
        )}
      </div>
      <Text type="secondary" style={{ fontSize: 12, marginTop: 8 }}>
        仅展示 status=READY 的素材；其它状态暂不支持提取。
      </Text>
    </div>
  );

  return (
    <Popover
      open={open && !disabled}
      onOpenChange={(next) => {
        if (!disabled) setOpen(next);
      }}
      trigger="click"
      placement="bottomLeft"
      content={popoverContent}
      destroyTooltipOnHide
    >
      <div
        role="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-disabled={disabled}
        tabIndex={disabled ? -1 : 0}
        onKeyDown={(e) => {
          if (disabled) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            setOpen((o) => !o);
          }
        }}
        style={{
          minHeight: 32,
          padding: '4px 11px',
          border: '1px solid #d9d9d9',
          borderRadius: 6,
          cursor: disabled ? 'not-allowed' : 'pointer',
          background: disabled ? '#f5f5f5' : '#fff',
          display: 'flex',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 4,
        }}
      >
        {selectedMaterials.length === 0 ? (
          <Text type="secondary">{placeholder}</Text>
        ) : (
          <>
            {selectedMaterials.slice(0, 3).map((m) => (
              <Tag
                key={m.id}
                color="orange"
                closable={false}
                style={{ margin: 0 }}
              >
                {m.name}
              </Tag>
            ))}
            {selectedMaterials.length > 3 && (
              <Text type="secondary" style={{ fontSize: 12 }}>
                +{selectedMaterials.length - 3} 篇
              </Text>
            )}
          </>
        )}
      </div>
    </Popover>
  );
}