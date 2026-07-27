'use client';

import { Empty, List, Typography } from 'antd';
import { useState } from 'react';

import { EVENT_LABEL } from '../../lib/theme/status';
import { useTaskEvents } from '../../lib/websocket/event_bridge';
import { useUiStore } from '../../stores';
import type { TaskEventEnvelope } from '../../types';

const { Text } = Typography;

interface Props {
  taskId: string;
  /** When provided, only events whose ``run_id`` matches are shown. Events
   *  with ``run_id === null`` (task-level) always pass through. */
  runId?: string;
}

/** Real-time progress feed via WebSocket (T104). This component is the
 * SINGLE subscriber per task detail page — it calls ``useTaskEvents`` which
 * owns the socket lifecycle, reconnect logic, and React Query invalidation.
 * Other components on the page read refreshed state through those queries.
 *
 * Previously the panel took a ``subscribe`` prop wired (incorrectly) to the
 * route param as the WS token; the bridge now pulls the token from the auth
 * store, fixing that bug.
 */
export function TaskLiveRunPanel({ taskId, runId }: Props) {
  const [events, setEvents] = useState<TaskEventEnvelope[]>([]);
  const connState = useUiStore((s) => s.connection.state);

  useTaskEvents(taskId, {
    onEvent: (envelope) => {
      // Filter to the active run unless the event is task-level. Keep the
      // last 50 so the feed stays scrollable under bursts.
      if (runId && envelope.run_id && envelope.run_id !== runId) return;
      setEvents((prev) => [...prev.slice(-49), envelope]);
    },
  });

  const connected = connState === 'OPEN' || connState === 'CONNECTING' || connState === 'RECONNECTING';

  return (
    <div>
      <Text type={connState === 'OPEN' ? 'success' : 'secondary'} style={{ fontSize: 12 }}>
        {connState === 'OPEN'
          ? '● 已连接实时通道'
          : connState === 'RECONNECTING'
            ? `○ 正在重连…（第 ${Math.min(useUiStore.getState().connection.attempts, 5)}/5 次）`
            : connState === 'FAILED'
              ? '✕ 实时通道已断开'
              : connected
                ? '○ 正在连接实时通道…'
                : '○ 未连接'}
      </Text>
      {events.length === 0 ? (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={
            <Text type="secondary">尚无事件。任务运行时这里会持续接收进度 / 草稿 / 反思类事件。</Text>
          }
        />
      ) : (
        <List
          style={{ marginTop: 12 }}
          size="small"
          dataSource={events}
          renderItem={(e) => (
            <List.Item>
              <Text code style={{ marginRight: 8, fontSize: 12 }}>
                #{e.sequence}
              </Text>
              <Text strong style={{ marginRight: 8 }}>
                {EVENT_LABEL[e.type] ?? e.type}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {new Date(e.occurred_at).toLocaleTimeString('zh-CN')}
              </Text>
            </List.Item>
          )}
        />
      )}
    </div>
  );
}
