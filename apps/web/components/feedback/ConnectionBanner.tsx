'use client';

import { Alert } from 'antd';

import { useUiStore } from '../../stores';

/** WebSocket connection-state banner (T105 / FR-027 / SC-005 "30s 恢复").
 *
 * Renders nothing when the connection is healthy or idle. Only surfaces when
 * the user is actually impacted: connecting, retrying, or failed.
 *
 *   IDLE / OPEN / CLOSED  → hidden
 *   CONNECTING           → info: "正在连接实时通道…"
 *   RECONNECTING         → warning: "正在重新连接…（第 N/5 次）"
 *   FAILED               → error: "已断开，请刷新页面"
 */
export function ConnectionBanner() {
  const conn = useUiStore((s) => s.connection);

  if (!conn || conn.state === 'IDLE' || conn.state === 'OPEN' || conn.state === 'CLOSED') {
    return null;
  }

  if (conn.state === 'CONNECTING') {
    return <Alert type="info" banner showIcon message="正在连接实时通道…" />;
  }

  if (conn.state === 'RECONNECTING') {
    const attempt = Math.min(conn.attempts, 5);
    return (
      <Alert
        type="warning"
        banner
        showIcon
        message={`实时通道断开，正在重新连接…（第 ${attempt}/5 次）`}
      />
    );
  }

  // FAILED
  return (
    <Alert
      type="error"
      banner
      showIcon
      message="实时通道已断开，请刷新页面以恢复"
      description={conn.lastError ? `原因：${conn.lastError}` : undefined}
    />
  );
}
