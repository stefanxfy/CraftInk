/** Single source of truth for task status presentation (T102 / US4).

Previously ``TasksView`` and ``TaskDetailView`` each kept their own
``STATUS_LABEL`` / ``STATUS_COLOR`` maps — they drifted apart whenever a
status was added. This module is the canonical place; components import
``StatusBadge`` instead of touching colours directly.
*/
import type { StageStatus, TaskStatus } from '../../types';

/** Chinese label per status. */
export const STATUS_LABEL: Record<TaskStatus, string> = {
  DRAFT: '草稿',
  QUEUED: '排队中',
  RUNNING: '生成中',
  REFLECTING: '反思中',
  WAITING_REVIEW: '待审核',
  REWORKING: '返工中',
  COMPLETED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
};

/** AntD ``Tag`` colour token per status. Mirrors the 「墨·工」 palette intent:
 * 朱砂 (cinnabar) for active work, 墨 (ink) neutral, jade for done. */
export const STATUS_COLOR: Record<TaskStatus, string> = {
  DRAFT: 'default',
  QUEUED: 'blue',
  RUNNING: 'processing',
  REFLECTING: 'purple',
  WAITING_REVIEW: 'gold',
  REWORKING: 'volcano',
  COMPLETED: 'green',
  FAILED: 'red',
  CANCELLED: 'magenta',
};

/** AntD Tag colour per stage status (stage timeline). Separate map from
 *  STATUS_COLOR because StageStatus ≠ TaskStatus. */
export const STAGE_STATUS_COLOR: Record<StageStatus, string> = {
  RUNNING: 'processing',
  COMPLETED: 'green',
  FAILED: 'red',
  SKIPPED: 'default',
};

/** Chip order in TaskFilters (most-useful first). */
export const STATUS_FILTER_ORDER: TaskStatus[] = [
  'RUNNING',
  'WAITING_REVIEW',
  'COMPLETED',
  'FAILED',
  'QUEUED',
  'REFLECTING',
  'REWORKING',
  'CANCELLED',
];

/** Statuses where the task is in-flight and a cancel is meaningful. The
 * CancelTaskButton is disabled outside this set (FR-021). */
export const ACTIVE_STATUSES: ReadonlySet<TaskStatus> = new Set([
  'QUEUED',
  'RUNNING',
  'REFLECTING',
  'WAITING_REVIEW',
]);

/** Terminal statuses — no further transitions possible. */
export const TERMINAL_STATUSES: ReadonlySet<TaskStatus> = new Set([
  'COMPLETED',
  'FAILED',
  'CANCELLED',
]);

/** Dead-end statuses that can be re-queued via RerunButton.
 *
 * Mirrors the backend's ``ARTICLE_TASK_RETRYABLE_STATUSES`` (FAILED /
 * CANCELLED). COMPLETED is intentionally excluded — a finished task
 * already produced the artefact the user wanted; "retry" there means
 * "make a new task", which is the CreateTask flow.
 */
export const RETRYABLE_STATUSES: ReadonlySet<TaskStatus> = new Set([
  'FAILED',
  'CANCELLED',
]);

/** WebSocket event-type → Chinese label, for the live feed + toasts. Kept
 * here (not in websocket/client) so the reader component can render
 * human-readable rows without importing the transport layer. */
export const EVENT_LABEL: Record<string, string> = {
  TASK_CREATED: '任务已创建',
  TASK_QUEUED: '已加入队列',
  RUN_STARTED: '开始运行',
  DRAFT_GENERATED: '草稿已生成',
  REFLECTION_STARTED: '开始反思',
  REFLECTION_COMPLETED: '反思完成',
  ARTICLE_WAITING_REVIEW: '等待审核',
  REVIEW_SUBMITTED: '审核已提交',
  TASK_REWORK_REQUESTED: '请求返工',
  TASK_COMPLETED: '任务已完成',
  TASK_FAILED: '任务失败',
  TASK_CANCELLED: '任务已取消',
  USAGE_UPDATE: '用量更新',
  STAGE_STARTED: '阶段开始',
  STAGE_COMPLETED: '阶段完成',
  PARAGRAPH_STREAMED: '段落生成中',
  STYLE_DIAGNOSIS_COMPLETED: '风格诊断完成',
};

/** Terminal event types — the event_bridge surfaces these as toasts. */
export const TERMINAL_EVENT_TYPES: ReadonlySet<string> = new Set([
  'TASK_COMPLETED',
  'TASK_FAILED',
  'TASK_CANCELLED',
]);
