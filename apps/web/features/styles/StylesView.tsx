'use client';

import {
  App as AntApp,
  Button,
  Card,
  Empty,
  Input,
  Segmented,
  Skeleton,
  Space,
  Tooltip,
  Typography,
} from 'antd';
import { useRouter } from 'next/navigation';
import { useState } from 'react';

import { ExtractStyleModal } from '../../components/style/ExtractStyleModal';
import {
  useDeleteStyle,
  useStyles,
  type StyleListFilter,
} from '../../lib/api/hooks';
import { useUiStore } from '../../stores';

const { Title, Text, Paragraph } = Typography;

type SortKey = 'updated_at' | 'created_at' | 'name';

/**
 * StylesView (US2 / FR-003).
 *
 * List page with keyword search, sort toggle, create (manual or LLM extract),
 * and delete. Cards are clickable to navigate to the detail page.
 */
export function StylesView() {
  const router = useRouter();
  const { message } = AntApp.useApp();
  const confirm = useUiStore((s) => s.confirmDestructive);
  const [keyword, setKeyword] = useState('');
  const [sortBy, setSortBy] = useState<SortKey>('updated_at');
  const [createOpen, setCreateOpen] = useState(false);

  const filter: StyleListFilter = {
    keyword: keyword.trim() || undefined,
    sort_by: sortBy,
    order: sortBy === 'name' ? 'asc' : 'desc',
    limit: 100,
  };
  const styles = useStyles(filter);
  const deleteStyle = useDeleteStyle();

  const handleDelete = (id: string, name: string) => {
    confirm(`style-delete-${id}`, `删除写作风格「${name}」？该操作不可撤销。`, async () => {
      try {
        await deleteStyle.mutateAsync(id);
        void message.success('已删除');
      } catch (err) {
        const msg = err instanceof Error ? err.message : '未知错误';
        void message.error(`删除失败：${msg}`);
      }
    });
  };

  return (
    <div>
      <Space style={{ width: '100%', justifyContent: 'space-between' }} align="start">
        <div>
          <Title level={3} style={{ marginBottom: 4 }}>
            写作风格
          </Title>
          <Text type="secondary">修改文风后，对所有引用它的任务立即生效。</Text>
        </div>
        <Button type="primary" onClick={() => setCreateOpen(true)}>
          + 新建文风
        </Button>
      </Space>

      <Card style={{ marginTop: 16 }}>
        <Space style={{ marginBottom: 16, width: '100%' }} direction="vertical">
          <Input.Search
            placeholder="按名称或描述搜索"
            allowClear
            enterButton
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            style={{ maxWidth: 480 }}
          />
          <Segmented
            value={sortBy}
            onChange={(val) => setSortBy(val as SortKey)}
            options={[
              { label: '最近更新', value: 'updated_at' },
              { label: '创建时间', value: 'created_at' },
              { label: '名称', value: 'name' },
            ]}
          />
        </Space>

        {styles.isLoading ? (
          <Skeleton active paragraph={{ rows: 5 }} />
        ) : (styles.data ?? []).length === 0 ? (
          <Empty description="暂无写作风格，点击右上角新建">
            <Button type="primary" onClick={() => setCreateOpen(true)}>
              新建文风
            </Button>
          </Empty>
        ) : (
          <Space direction="vertical" style={{ width: '100%' }} size={12}>
            {(styles.data ?? []).map((s) => (
              <Card
                key={s.id}
                hoverable
                onClick={() => router.push(`/styles/${s.id}`)}
                styles={{ body: { padding: 16 } }}
              >
                <Space
                  style={{ width: '100%', justifyContent: 'space-between', alignItems: 'flex-start' }}
                >
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <Space align="center">
                      <Text strong style={{ fontSize: 16 }}>
                        {s.name}
                      </Text>
                    </Space>
                    <Paragraph
                      type="secondary"
                      ellipsis={{ rows: 2 }}
                      style={{ marginTop: 4, marginBottom: 0, whiteSpace: 'pre-wrap' }}
                    >
                      {/* 2026-07-29 reversal: description moved off the group
                          row onto StyleVersion. List rows no longer carry it;
                          Step 14 will surface a version badge / count here.
                          Placeholder keeps the layout until then. */}
                      {'——'}
                    </Paragraph>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      更新于 {new Date(s.updated_at).toLocaleString()}
                    </Text>
                  </div>
                  <Tooltip title="删除">
                    <Button
                      type="text"
                      danger
                      loading={deleteStyle.isPending}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleDelete(s.id, s.name);
                      }}
                    >
                      删除
                    </Button>
                  </Tooltip>
                </Space>
              </Card>
            ))}
          </Space>
        )}
      </Card>

      <ExtractStyleModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(id) => router.push(`/styles/${id}`)}
      />
    </div>
  );
}
