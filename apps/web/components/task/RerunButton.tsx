'use client';

import { ReloadOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Tooltip } from 'antd';

import { useRetryTask } from '../../lib/api/hooks';
import { RETRYABLE_STATUSES } from '../../lib/theme/status';
import type { TaskStatus } from '../../types';

interface Props {
  task: { id: string; status: TaskStatus };
  /** Render variant; ``block`` stretches to fill its container. */
  block?: boolean;
}

/** Re-run button for FAILED / CANCELLED tasks.
 *
 * Posts ``POST /v1/tasks/{id}/retry`` which spins up a fresh TaskRun
 * (run_index = previous + 1) and re-queues the worker. Params (topic,
 * style, LLM provider, materials, reflection rounds) are intentionally
 * preserved — for anything else the user should create a new task.
 *
 * Disabled when the task is not in ``RETRYABLE_STATUSES``. COMPLETED
 * tasks hide the button (a finished task already produced the artefact
 * the user wanted; the CreateTask flow is the right next step). Uses a
 * Popconfirm rather than the destructive-confirm modal because retry is
 * reversible — the user can cancel the new run mid-flight, and nothing
 * destructive happens to the historical record.
 */
export function RerunButton({ task, block }: Props) {
  const retry = useRetryTask(task.id);
  const canRetry = RETRYABLE_STATUSES.has(task.status);

  if (!canRetry) {
    // No tooltip noise for the common (non-retryable) case — the button
    // just isn't there. The detail view shows CancelTaskButton + status
    // badge alongside, so the user has other affordances.
    return null;
  }

  return (
    <Popconfirm
      title="重新跑这个任务？"
      description="会基于原参数再开一轮新运行(原版本/反思历史保留)。"
      okText="重新跑"
      cancelText="取消"
      onConfirm={() => retry.mutate()}
      disabled={retry.isPending}
    >
      <Tooltip title="沿用原参数重新运行">
        <Button
          block={block}
          icon={<ReloadOutlined />}
          loading={retry.isPending}
          type="primary"
        >
          重新跑
        </Button>
      </Tooltip>
    </Popconfirm>
  );
}