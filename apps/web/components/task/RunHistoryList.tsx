'use client';

/**
 * T150 / US7 / FR-017 / FR-021: run history timeline.
 *
 * Lists all ``TaskRun``s for the task, ordered oldest-first. Surfaces:
 *   - run_index + status (with a status badge)
 *   - started_at / finished_at (relative time)
 *   - elapsed_ms (so the reviewer can see which round ate the budget)
 *
 * Designed to live in the LEFT COLUMN of the task detail page, right
 * below the live-run panel. Replaces the inline "no history" placeholder
 * so the reviewer can always tell how many rework rounds have happened.
 */

import { useQuery } from '@tanstack/react-query';
import { Badge, Card, Empty, List, Skeleton, Space, Tag, Tooltip, Typography } from 'antd';

import { apiGet } from '../../lib/api/client';

const { Title, Text } = Typography;

interface RunDto {
  id: string;
  run_index: number;
  status: string;
  started_at: string | null;
  finished_at: string | null;
}

const STATUS_COLOR: Record<string, string> = {
  QUEUED: 'blue',
  RUNNING: 'gold',
  REFLECTING: 'gold',
  WAITING_REVIEW: 'cyan',
  COMPLETED: 'green',
  FAILED: 'red',
  CANCELLED: 'default',
};

function fmtRel(iso: string | null): string {
  if (!iso) return '—';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '—';
  return new Date(iso).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function elapsedMs(start: string | null, end: string | null): number | null {
  if (!start || !end) return null;
  const s = new Date(start).getTime();
  const e = new Date(end).getTime();
  if (Number.isNaN(s) || Number.isNaN(e)) return null;
  return Math.max(0, e - s);
}

export interface RunHistoryListProps {
  taskId: string;
}

export function RunHistoryList({ taskId }: RunHistoryListProps) {
  const runs = useQuery({
    queryKey: ['run-history', taskId],
    queryFn: async () => {
      const data = await apiGet<RunDto[]>(`/tasks/${taskId}/runs`);
      return data ?? [];
    },
    enabled: !!taskId,
    refetchInterval: 5_000,
  });

  if (runs.isLoading) {
    return (
      <Card size="small" title={<Title level={5} style={{ margin: 0 }}>运行历史</Title>}>
        <Skeleton active paragraph={{ rows: 3 }} />
      </Card>
    );
  }

  const list = runs.data ?? [];
  const latest = list.length > 0 ? list[list.length - 1] : null;

  return (
    <Card
      size="small"
      title={
        <Space size={8}>
          <Title level={5} style={{ margin: 0 }}>运行历史</Title>
          <Badge count={list.length} showZero color="#1677ff" />
        </Space>
      }
    >
      {list.length === 0 ? (
        <Empty description="尚无运行记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />
      ) : (
        <List
          size="small"
          dataSource={list}
          renderItem={(r) => {
            const elapsed = elapsedMs(r.started_at, r.finished_at);
            const isLatest = latest?.id === r.id;
            return (
              <List.Item
                style={{
                  padding: '8px 0',
                  background: isLatest ? 'rgba(22,119,255,0.04)' : undefined,
                }}
              >
                <Space direction="vertical" size={2} style={{ width: '100%' }}>
                  <Space size={6}>
                    <Tag color={STATUS_COLOR[r.status] ?? 'default'}>{r.status}</Tag>
                    <Text strong>#{r.run_index}</Text>
                    {isLatest ? <Tag color="processing">最新</Tag> : null}
                  </Space>
                  <Space size={6} wrap>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      开始 {fmtRel(r.started_at)}
                    </Text>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      结束 {fmtRel(r.finished_at)}
                    </Text>
                    {elapsed !== null ? (
                      <Tooltip title="本次运行总耗时（ms）">
                        <Text style={{ fontSize: 12 }}>
                          耗时 {(elapsed / 1000).toFixed(1)}s
                        </Text>
                      </Tooltip>
                    ) : null}
                  </Space>
                </Space>
              </List.Item>
            );
          }}
        />
      )}
    </Card>
  );
}

export default RunHistoryList;