'use client';

import { Button } from 'antd';

import { useCancelTask } from '../../lib/api/hooks';
import { ACTIVE_STATUSES } from '../../lib/theme/status';
import { useUiStore } from '../../stores';
import type { TaskStatus } from '../../types';

interface Props {
  task: { id: string; status: TaskStatus };
  /** Optional reason forwarded to POST /tasks/{id}/cancel. */
  reason?: string;
  /** Render variant; ``block`` stretches to fill its container. */
  block?: boolean;
}

/** Cancel button wired to the destructive-confirm modal + useCancelTask (T103).
 *
 * Disabled when the task is not in an active state (FR-021 — cancelling a
 * terminal task is a no-op the backend already rejects with ALREADY_TERMINAL).
 * Replaces the inline cancel button that lived in TaskDetailView.
 */
export function CancelTaskButton({ task, reason, block }: Props) {
  const confirm = useUiStore((s) => s.confirmDestructive);
  const cancel = useCancelTask(task.id);
  const canCancel = ACTIVE_STATUSES.has(task.status);

  return (
    <Button
      danger
      block={block}
      disabled={!canCancel}
      loading={cancel.isPending}
      onClick={() =>
        confirm(
          `task-${task.id}`,
          '取消任务（无法恢复，task 会进入 CANCELLED 状态）',
          () => cancel.mutate(reason),
        )
      }
    >
      取消任务
    </Button>
  );
}
