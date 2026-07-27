'use client';

import { Tag } from 'antd';

import { STATUS_COLOR, STATUS_LABEL } from '../../lib/theme/status';
import type { TaskStatus } from '../../types';

interface Props {
  status: TaskStatus;
  size?: 'default' | 'small';
}

/** Canonical status chip (T102). Replaces the per-view ``STATUS_LABEL`` /
 * ``STATUS_COLOR`` maps that had drifted between TasksView and
 * TaskDetailView. */
export function StatusBadge({ status, size = 'default' }: Props) {
  return (
    <Tag
      color={STATUS_COLOR[status] ?? 'default'}
      style={size === 'small' ? { marginInlineEnd: 0, fontSize: 12 } : undefined}
    >
      {STATUS_LABEL[status] ?? status}
    </Tag>
  );
}

export { STATUS_COLOR, STATUS_LABEL };
