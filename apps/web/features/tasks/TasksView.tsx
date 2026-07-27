'use client';

import { App as AntApp, Button, Empty, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useRouter } from 'next/navigation';
import { useMemo, useState } from 'react';

import { CancelTaskButton } from '../../components/task/CancelTaskButton';
import { RerunButton } from '../../components/task/RerunButton';
import { StatusBadge } from '../../components/task/StatusBadge';
import { TaskFilters, type TaskFilterState } from '../../components/task/TaskFilters';
import { useDeleteTask, useTasks } from '../../lib/api/hooks';
import { ACTIVE_STATUSES } from '../../lib/theme/status';
import { useUiStore } from '../../stores/ui';
import type { TaskSummary } from '../../types';

const { Title, Text } = Typography;

/** Mirror of ``ARTICLE_TASK_DELETABLE_STATUSES`` from the backend domain
 *  (`FAILED` / `CANCELLED`). Kept inline so the column renderer doesn't
 *  need a context bridge — the backend is the source of truth and will
 *  409 if this list ever drifts. */
const DELETABLE_STATUSES = new Set<string>(['FAILED', 'CANCELLED']);

/** Concurrency cap from FR-019 / SC-004 (≥5 tasks in parallel). Surfaced as
 *  a soft hint on the list page; the create form hard-disables past this. */
const CONCURRENCY_CAP = 5;
const PAGE_SIZE = 20;

const DEFAULT_FILTERS: TaskFilterState = {
  status: 'ALL',
  keyword: '',
  sort: 'updated_at',
  order: 'desc',
};

export function TasksView() {
  const router = useRouter();
  const [filters, setFilters] = useState<TaskFilterState>(DEFAULT_FILTERS);
  const [page, setPage] = useState(1);
  const { message } = AntApp.useApp();
  const confirmDestructive = useUiStore((s) => s.confirmDestructive);

  const list = useTasks({
    status: filters.status === 'ALL' ? undefined : filters.status,
    keyword: filters.keyword || undefined,
    sort: filters.sort,
    order: filters.order,
    page,
    page_size: PAGE_SIZE,
  });

  // Parallel-running counter for the concurrency hint. Separate query so the
  // hint stays fresh even when the list is filtered to a non-RUNNING status.
  const running = useTasks({ status: 'RUNNING', page: 1, page_size: 1 });
  const runningCount = running.data?.meta?.total ?? 0;

  const columns: ColumnsType<TaskSummary> = useMemo(
    () => [
      {
        title: '主题',
        dataIndex: 'topic',
        key: 'topic',
        render: (text, record) => (
          <Button type="link" style={{ padding: 0 }} onClick={() => router.push(`/tasks/${record.id}`)}>
            {text}
          </Button>
        ),
      },
      {
        title: '状态',
        dataIndex: 'status',
        key: 'status',
        width: 120,
        render: (_, record) => <StatusBadge status={record.status} size="small" />,
      },
      {
        title: '最后更新',
        dataIndex: 'updated_at',
        key: 'updated_at',
        width: 200,
        render: (value: string) => new Date(value).toLocaleString('zh-CN'),
      },
      {
        title: '操作',
        key: 'actions',
        width: 220,
        // Per-row delete button lives in a side component so each row
        // gets its own useDeleteTask mutation state. The button only
        // surfaces when the task is in a deletable status (FAILED /
        // CANCELLED); the backend enforces the same set so a stale UI
        // can't slip through even if this filter drifts.
        render: (_, record) => <TaskRowActions task={record} message={message} confirmDestructive={confirmDestructive} navigate={router.push} />,
      },
    ],
    [router, message, confirmDestructive],
  );

  // Reset to page 1 whenever the filter shape changes — otherwise a user on
  // page 5 who adds a keyword stays stranded past the new result set.
  const handleFiltersChange = (next: TaskFilterState) => {
    setFilters(next);
    setPage(1);
  };

  const total = list.data?.meta?.total ?? 0;

  return (
    <div>
      <Space style={{ marginBottom: 16, justifyContent: 'space-between', width: '100%' }} size={12}>
        <Space size={12} align="center">
          <Title level={3} style={{ margin: 0 }}>
            任务列表
          </Title>
          <Tag color={runningCount >= CONCURRENCY_CAP ? 'red' : 'default'}>
            并行运行 {runningCount}/{CONCURRENCY_CAP}
          </Tag>
        </Space>
        <Button type="primary" onClick={() => router.push('/tasks/new')}>
          + 新建任务
        </Button>
      </Space>

      <div style={{ marginBottom: 16 }}>
        <TaskFilters value={filters} onChange={handleFiltersChange} />
      </div>

      <Table<TaskSummary>
        rowKey="id"
        loading={list.isLoading || list.isFetching}
        columns={columns}
        dataSource={list.data?.data ?? []}
        pagination={{
          current: page,
          pageSize: PAGE_SIZE,
          total,
          onChange: (next) => setPage(next),
          showTotal: (t) => `共 ${t} 条`,
          // Keep the pager visible even on single pages so the total is
          // discoverable; the old `hideOnSinglePage` hid the count entirely.
          hideOnSinglePage: false,
        }}
        locale={{
          emptyText: list.isLoading ? (
            <Text type="secondary">加载中…</Text>
          ) : (
            <Empty description="暂无任务" />
          ),
        }}
      />
    </div>
  );
}

/** Per-row actions for the task list.
 *
 * Separated from the column definition so each row owns its own
 * `useDeleteTask` mutation state. Active rows expose a `Cancel` button
 * (delegated to the existing `CancelTaskButton`); failed/cancelled rows
 * expose a destructive `Delete` button gated by the store-level
 * confirm modal. The confirmation prompt names the task so the user
 * sees exactly which row they are about to remove (the cascade
 * is irreversible — runs, versions, reviews, paragraphs,
 * reflection rounds, usage metrics, and the task_events stream all
 * vanish with the task).
 */
interface TaskRowActionsProps {
  task: TaskSummary;
  message: ReturnType<typeof AntApp.useApp>['message'];
  confirmDestructive: (id: string, label: string, onConfirm: () => void) => void;
  navigate: (path: string) => void;
}

function TaskRowActions({ task, message, confirmDestructive, navigate }: TaskRowActionsProps) {
  const deleteTask = useDeleteTask(task.id);
  const isDeletable = DELETABLE_STATUSES.has(task.status);

  const handleDelete = () => {
    confirmDestructive(
      `task-delete-${task.id}`,
      `删除任务「${task.topic}」？\n该任务的所有运行、版本、段落与评审将被一并清除，操作不可撤销。`,
      async () => {
        try {
          await deleteTask.mutateAsync();
          void message.success(`任务「${task.topic}」已删除`);
        } catch (err) {
          const msg = err instanceof Error ? err.message : '未知错误';
          void message.error(`删除失败：${msg}`);
        }
      },
    );
  };

  return (
    <Space size={8}>
      <Button type="link" size="small" onClick={() => navigate(`/tasks/${task.id}`)}>
        查看 →
      </Button>
      {/* Rerun is only meaningful for dead-end tasks (FAILED / CANCELLED).
       * The component itself filters via RETRYABLE_STATUSES — we still
       * render the same component here so the list + detail stay in
       * lockstep (no chance of the two pages drifting apart). */}
      <RerunButton task={task} />
      {ACTIVE_STATUSES.has(task.status) ? <CancelTaskButton task={task} /> : null}
      {isDeletable ? (
        <Button
          type="link"
          size="small"
          danger
          loading={deleteTask.isPending}
          onClick={handleDelete}
        >
          删除
        </Button>
      ) : null}
    </Space>
  );
}
