'use client';

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationOptions,
} from '@tanstack/react-query';

import type {
  ArticleVersionSnapshot,
  CreateDirectoryInput,
  CreateImageStyleInput,
  CreateLlmProviderInput,
  CreateStyleInput,
  CreateStyleVersionInput,
  CreateTaskInput,
  CreateWebSearchProviderInput,
  DirectoryDto,
  EvolutionProposal,
  EvolutionProposalStatus,
  ExtractStyleInput,
  ExtractStyleResponse,
  ImageStyleDto,
  ImageStylePurpose,
  ImportMarkdownInput,
  ImportProjectInput,
  ImportWebInput,
  LlmProviderDto,
  MaterialChunkDto,
  MaterialDto,
  MaterialSearchFilters,
  OptimizeStyleInput,
  OptimizeStyleResponse,
  PagedResult,
  ParagraphDto,
  PromptDetail,
  PromptSummary,
  ReflectionRoundDto,
  ReviewInput,
  StageDto,
  StyleDetail,
  TaskDetail,
  TaskRunSnapshot,
  TaskSummary,
  TransferArticleInput,
  UpdateImageStyleInput,
  UpdateLlmProviderInput,
  UpdatePromptInput,
  UpdateStyleInput,
  UpdateWebSearchProviderInput,
  WebSearchProviderDto,
  WritingStyle,
  WritingStyleVersion,
} from '../../types';
import { apiClient, apiDelete, apiFormPost, apiGet, apiPatch, apiPost, apiPut } from './client';

export const KEYS = {
  tasks: (filter: Record<string, unknown>) => ['tasks', filter] as const,
  taskDetail: (id: string) => ['tasks', id] as const,
  taskRuns: (id: string) => ['tasks', id, 'runs'] as const,
  runStages: (taskId: string, runId: string) => ['tasks', taskId, 'runs', runId, 'stages'] as const,
  taskVersions: (id: string) => ['tasks', id, 'versions'] as const,
  paragraphs: (versionId: string) => ['article-versions', versionId, 'paragraphs'] as const,
  paragraphsStream: (runId: string) => ['runs', runId, 'paragraphs-stream'] as const,
  reflectionRounds: (versionId: string) =>
    ['article-versions', versionId, 'reflection-rounds'] as const,
  articleDiff: (a: string, b: string) => ['article-versions', 'diff', a, b] as const,
  styles: () => ['styles'] as const,
  style: (id: string) => ['styles', id] as const,
  /** 2026-07-29 reversal: per-style version list. The composite key
   *  (styleId, versionId) is the cache leaf so a single-version
   *  mutation can invalidate just that row without refetching the list.
   *  The list query uses the (styleId) prefix. */
  styleVersions: (styleId: string) => ['styles', styleId, 'versions'] as const,
  styleVersion: (styleId: string, versionId: string) =>
    ['styles', styleId, 'versions', versionId] as const,
  /** Self-evolving style proposals. The list key carries the filter object;
   *  decisions invalidate via the ['styles', styleId, 'evolution', 'proposals']
   *  prefix (see invalidateAfterDecision). */
  styleProposals: (
    styleId: string,
    filter: { status?: string; limit?: number; offset?: number } = {},
  ) => ['styles', styleId, 'evolution', 'proposals', filter] as const,
  materials: (filters?: MaterialSearchFilters) => ['materials', filters ?? {}] as const,
  materialDetail: (id: string) => ['materials', id] as const,
  materialChunks: (id: string) => ['materials', id, 'chunks'] as const,
  directories: () => ['directories'] as const,
  providers: () => ['llm-providers'] as const,
  presets: () => ['llm-providers', 'presets'] as const,
  webSearchProviders: () => ['web-search-providers'] as const,
  webSearchPresets: () => ['web-search-providers', 'presets'] as const,
  publishJob: (id: string) => ['publish', 'jobs', id] as const,
  publishJobs: (taskId: string, versionId: string) =>
    ['tasks', taskId, 'article-versions', versionId, 'publish', 'jobs'] as const,
  publishThemes: () => ['publish', 'themes'] as const,
  platformCredentials: () => ['platform-credentials'] as const,
};

// ---------- tasks ----------

/**
 * List article tasks. Bypasses ``apiGet``: paginated routes need both the
 * ``data[]`` rows and ``meta.total``, but ``apiGet``'s unwrap
 * (``res.data?.data ?? res.data``) drops ``meta`` because the inner array
 * short-circuits the ``??``. Without this hook returning the envelope, the
 * list-table reads ``list.data?.meta?.total`` which is ``undefined`` on an
 * array — see TasksView bug report that started this fix.
 */
export function useTasks(
  filter: {
    status?: string;
    keyword?: string;
    sort?: string;
    order?: string;
    page?: number;
    page_size?: number;
  } = {},
) {
  return useQuery({
    queryKey: KEYS.tasks(filter),
    queryFn: async () => {
      const res = await apiClient.get('/tasks', { params: filter });
      return res.data as PagedResult<TaskSummary>;
    },
    staleTime: 10_000,
    // Live-ish list: poll every 5s so status changes (RUNNING →
    // WAITING_REVIEW, etc.) surface without a manual refresh. React Query
    // pauses this while the tab is hidden (refetchIntervalInBackground
    // defaults to false), so it costs nothing when the user isn't looking.
    // True sub-second updates still live on the detail page via WebSocket;
    // the list only needs "eventually fresh" — see the cross-process WS
    // bridge in apps/api redis_bus.py for the real-time path.
    refetchInterval: 5_000,
  });
}

export function useTaskDetail(taskId: string) {
  return useQuery({
    queryKey: KEYS.taskDetail(taskId),
    queryFn: async () => apiGet<TaskDetail>(`/tasks/${taskId}`),
    enabled: Boolean(taskId),
  });
}

export function useTaskRuns(taskId: string) {
  return useQuery({
    queryKey: KEYS.taskRuns(taskId),
    queryFn: async () => apiGet<TaskRunSnapshot[]>(`/tasks/${taskId}/runs`),
    enabled: Boolean(taskId),
  });
}

/** Per-actor stage timeline for a run (refresh-resilient). Fetches every
 *  DRAFT / REFLECT_n / REWRITE_n / REVIEW row with the model's CoT — the UI
 *  rebuilds the timeline from this after a page refresh. WS STAGE_* events
 *  invalidate this query so it stays live. */
export function useRunStages(
  taskId: string,
  runId: string | undefined | null,
  opts: { refetchInterval?: number | false } = {},
) {
  return useQuery({
    queryKey: KEYS.runStages(taskId, runId ?? ''),
    queryFn: async () => apiGet<StageDto[]>(`/tasks/${taskId}/runs/${runId}/stages`),
    enabled: Boolean(taskId && runId),
    // Stale cache window between WS-driven invalidations; the WS path is the
    // primary live trigger, this just bounds staleness if a frame is missed.
    staleTime: 5_000,
    // Poll fallback so the timeline advances even if a STAGE_* WS frame doesn't
    // reach the client (reconnect gap / missed invalidate). Only polls while
    // the caller (task in-flight) passes a positive interval; terminal tasks
    // pass false and poll never.
    refetchInterval: opts.refetchInterval ?? false,
    refetchIntervalInBackground: false,
  });
}

/** US5 / T126 — list all article versions for a task, ordered by
 *  ``version_index`` ASC. Drives the ``ArticleDiffView`` picker. */
export function useTaskVersions(taskId: string) {
  return useQuery({
    queryKey: KEYS.taskVersions(taskId),
    queryFn: async () => apiGet<ArticleVersionSnapshot[]>(`/tasks/${taskId}/versions`),
    enabled: Boolean(taskId),
  });
}

export function useCreateTask(opts?: UseMutationOptions<TaskSummary, Error, CreateTaskInput>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input) => apiPost<TaskSummary>('/tasks', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['tasks'] }),
    ...opts,
  });
}

export function useCancelTask(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (reason?: string) =>
      apiPost<{ id: string; status: string }>(`/tasks/${taskId}/cancel`, { reason }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.taskDetail(taskId) });
      qc.invalidateQueries({ queryKey: ['tasks'] });
    },
  });
}

/**
 * Re-queue a FAILED/CANCELLED task. Backend creates a fresh TaskRun
 * (run_index = previous + 1) and returns the new run_id; the detail view
 * re-fetches so the WS feed + run history show the new attempt.
 *
 * Only valid when the task status is in ``ARTICLE_TASK_RETRYABLE_STATUSES``
 * (FAILED / CANCELLED). Other statuses surface as 409 from the route;
 * the UI guards against that with the disabled state on RerunButton so
 * the user never sees the error in normal flow.
 */
export function useRetryTask(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      apiPost<{ id: string; run_id: string; run_index: number; status: string }>(
        `/tasks/${taskId}/retry`,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.taskDetail(taskId) });
      qc.invalidateQueries({ queryKey: KEYS.taskRuns(taskId) });
      qc.invalidateQueries({ queryKey: ['tasks'] });
    },
  });
}

/**
 * Hard delete a task + cascade. Backend only accepts DELETE on tasks in
 * the deletable set (FAILED / CANCELLED); other statuses surface as 409
 * from the route. Mirrors `useDeleteStyle` semantically — invalidate the
 * list query and any open detail cache so a stale "已删除" row doesn't
 * linger. The task detail key is invalidated because a user who clicks
 * delete on the list while viewing the same task's detail page must see
 * the row vanish on their next refresh.
 */
export function useDeleteTask(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => apiDelete<void>(`/tasks/${taskId}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.taskDetail(taskId) });
      qc.invalidateQueries({ queryKey: ['tasks'] });
    },
  });
}

// ---------- article-versions ----------

export function useParagraphs(versionId: string) {
  return useQuery({
    queryKey: KEYS.paragraphs(versionId),
    queryFn: async () => apiGet<ParagraphDto[]>(`/article-versions/${versionId}/paragraphs`),
    enabled: Boolean(versionId),
  });
}

/** 人工编辑最新正文(整篇 markdown 提交)mutation。
 *
 * 后端 PATCH /v1/article-versions/{id}/body:原地覆盖 paragraphs,新段数 < 旧段数
 * 时必须 acknowledge_loss=true(否则 409,前端二次确认后再带 ack 重发)。
 * 成功后 invalidate 同一 key,ArticleReader / TiptapEditor / CherryMarkdownViewer
 * 立刻拿到新正文。WS ARTICLE_BODY_EDITED 事件另由 event_bridge 处理(多端同步)。
 */
export interface UpdateArticleBodyInput {
  content_md: string;
  acknowledge_loss?: boolean;
}
export interface UpdateArticleBodyResult {
  id: string;
  paragraph_count: number;
  paragraphs: ParagraphDto[];
}

export function useUpdateArticleBody(versionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateArticleBodyInput) =>
      apiPatch<{ data: UpdateArticleBodyResult }>(
        `/article-versions/${versionId}/body`,
        input,
      ).then((res) => res.data),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: KEYS.paragraphs(versionId) });
    },
  });
}

/** 分段生成 (paragraph_mode=True) 的逐段渲染 hook。
 *
 * stage RUNNING 时按 run_id 订阅 stream 缓存 (由 event_bridge 的
 * PARAGRAPH_STREAMED 处理器 setQueryData 逐段累积);version 在拼完后才创建,
 * 故分段期间没有 version_id。stream 收到段落后优先返回它,让 StageArticlePreview
 * 逐段浮现;STAGE_COMPLETED 后 event_bridge 清 stream 缓存,本 hook 回落
 * useParagraphs(version_id) 显示持久化正文 (对账)。 */
export function useStreamingParagraphs(
  runId: string | undefined,
  versionId: string | undefined,
  isStreaming: boolean,
) {
  const stream = useQuery<ParagraphDto[]>({
    queryKey: KEYS.paragraphsStream(runId ?? ''),
    queryFn: () => [] as ParagraphDto[],
    enabled: isStreaming && Boolean(runId),
    staleTime: Infinity,
  });
  const persisted = useParagraphs(versionId ?? '');
  if (isStreaming && (stream.data?.length ?? 0) > 0) {
    return stream;
  }
  return persisted;
}

/** US5 / T116 — list of reflection rounds for an article version, ordered by
 *  ``round_index`` ascending. The backend route already filters CoT raw text
 *  (FR-013); the `extractReflection` bridge in ``lib/llm/reflection.ts`` is
 *  a display-layer backstop that components should pipe round payloads
 *  through before rendering. */
export function useReflectionRounds(versionId: string) {
  return useQuery({
    queryKey: KEYS.reflectionRounds(versionId),
    queryFn: async () =>
      apiGet<ReflectionRoundDto[]>(`/article-versions/${versionId}/reflection-rounds`),
    enabled: Boolean(versionId),
    staleTime: 5_000,
  });
}

/** Human review attached to a single article version. ``data[0]`` is the
 *  newest (backend orders by ``created_at desc``); a version carries 0..1
 *  reviews in practice because rework always mints a fresh version. */
export interface VersionReviewDto {
  id: string;
  score: number;
  decision: 'APPROVE' | 'REQUEST_REWORK';
  comment: string;
  rework_suggestion: string | null;
}

/** Version-scoped human review for ReviewPanel's 「人工评价」 card.
 *
 *  Deliberately version-scoped — NOT the task-level ``useObservability``
 *  ``latest_*`` (which spans every version). After a rework the new version
 *  has no review yet, so this returns an empty array and the card hides,
 *  instead of resurfacing the previous round's stale review. Cache is
 *  invalidated through the ``['article-versions', versionId]`` prefix
 *  already cleared by ``useSubmitReview`` / ``useRequestRework``. */
export function useVersionReviews(versionId: string) {
  return useQuery({
    queryKey: ['article-versions', versionId, 'reviews'],
    queryFn: async () => apiGet<VersionReviewDto[]>(`/article-versions/${versionId}/reviews`),
    enabled: Boolean(versionId),
    staleTime: 5_000,
  });
}

/** US5 / T126 — fetch the paragraphs list for two versions in parallel and
 *  return them for client-side diff rendering. The backend does not expose a
 *  diff endpoint, so the component renders line-level diff from these
 *  paragraph arrays directly (mirroring ``StyleDiffView``'s pattern). */
export interface ArticleDiffPayload {
  versionA: string;
  versionB: string;
  paragraphsA: ParagraphDto[];
  paragraphsB: ParagraphDto[];
}

export function useArticleDiff(
  versionA: string | null | undefined,
  versionB: string | null | undefined,
) {
  return useQuery({
    queryKey:
      versionA && versionB
        ? KEYS.articleDiff(versionA, versionB)
        : ['article-versions', 'diff', 'disabled'],
    queryFn: async () => {
      const [a, b] = await Promise.all([
        apiGet<ParagraphDto[]>(`/article-versions/${versionA}/paragraphs`),
        apiGet<ParagraphDto[]>(`/article-versions/${versionB}/paragraphs`),
      ]);
      // apiGet already unwraps the {data: [...]} envelope, so a and b ARE the
      // ParagraphDto[] arrays. Using `a?.data` here was double-dereffing and
      // produced empty diffs silently — see useTasks for the same bug.
      return {
        versionA: versionA!,
        versionB: versionB!,
        paragraphsA: a ?? [],
        paragraphsB: b ?? [],
      } satisfies ArticleDiffPayload;
    },
    enabled: Boolean(versionA && versionB && versionA !== versionB),
  });
}

export function useSubmitReview(versionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: ReviewInput) =>
      apiPost<{ id: string; score: number; decision: string; task_status: string }>(
        `/article-versions/${versionId}/reviews`,
        input,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['article-versions', versionId] });
      // A review decision changes the TASK status (APPROVE → COMPLETED;
      // REQUEST_REWORK → back into the workflow). Refresh task queries so the
      // status badge + ReviewPanel re-render. Without this the stale
      // WAITING_REVIEW keeps the submit form live and the user re-submits,
      // hitting a 409 ILLEGAL_STATE_TRANSITION (task already COMPLETED).
      // The ['tasks'] prefix covers detail + list without needing the taskId
      // here (this hook only knows versionId) — same pattern as useCancelTask.
      qc.invalidateQueries({ queryKey: ['tasks'] });
    },
  });
}

export function useRequestRework(versionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      requested_reflection_rounds: number;
      rework_suggestion: string;
      llm_provider_config_id?: string;
      paragraph_mode?: boolean;
      /** Self-evolving style: when true, the backend fans out an async
       *  diagnosis task after the rework run starts. */
      diagnose_style?: boolean;
      /** Human-selected paragraph anchors (paragraph_id); null/empty = full
       *  text. Only sent when diagnose_style is true. */
      diagnose_paragraph_ids?: string[] | null;
      /** US5 self-evolving — per-call provider override for the diagnosis
       *  task only (the rework run keeps using the task's pinned provider
       *  unless ``llm_provider_config_id`` is also sent). null/undefined
       *  → fan-out uses task's pinned provider (today's behaviour). */
      diagnose_provider_id?: string | null;
      /** US5 self-evolving — per-call thinking-mode override for the
       *  diagnosis task only. Tri-state: null/undefined → keep the
       *  construction-time default; true/false → bind(extra_body=...). */
      diagnose_enable_thinking?: boolean | null;
      /** AC-14 — the WritingStyleVersion whose description is the diagnosis
       *  BASELINE. undefined/omitted → worker uses the task's pinned version
       *  (today's behaviour). An explicit id is validated 404/422 same-style
       *  in RequestReworkHandler before the rework commits. Only meaningful
       *  when ``diagnose_style`` is true. */
      diagnose_style_version_id?: string | null;
    }) => apiPost<{ new_run_id: string }>(`/article-versions/${versionId}/rework`, input),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['article-versions', versionId] });
      // Rework relaunches the run (task leaves WAITING_REVIEW) — refresh task
      // queries so the status badge + ReviewPanel reflect it. Same reason as
      // useSubmitReview above.
      qc.invalidateQueries({ queryKey: ['tasks'] });
    },
  });
}

/**
 * POST /article-versions/{id}/diagnose-style — manually trigger a style
 * diagnosis on this version (independent of rework). Fan out the async
 * diagnose_style_run; does NOT rework. No query to invalidate — the PENDING
 * proposal surfaces in the style detail page's proposals list.
 *
 * US5 self-evolving — supports per-call ``provider_id`` + ``enable_thinking``
 * overrides so the human can route the diagnosis through a different LLM /
 * thinking mode than the one used to draft. The pattern mirrors
 * ``useExtractStyle`` (extract) and ``useOptimizeStyle`` (optimize).
 */
export function useDiagnoseStyle(versionId: string) {
  return useMutation({
    mutationFn: async (input: {
      paragraph_ids?: string[] | null;
      provider_id?: string | null;
      enable_thinking?: boolean | null;
      /** AC-14 — the WritingStyleVersion whose description is the diagnosis
       *  BASELINE. null/undefined → backend uses the task's pinned version
       *  (today's behaviour). Mirrors useRequestRework's
       *  diagnose_style_version_id. */
      style_version_id?: string | null;
    }) => apiPost<{ status: string }>(`/article-versions/${versionId}/diagnose-style`, input),
  });
}

// ---------- US7 / T146: observability snapshot for the review-prep page ----------

export interface ObservabilityReflectionRound {
  round_id: string;
  round_index: number;
  ai_score: number | null;
  reflection_summary: string;
  rewrite_summary: string;
  issues: string[];
  suggestions: string[];
  created_at: string;
}

export interface ObservabilityRun {
  run_id: string;
  run_index: number;
  started_at: string | null;
  finished_at: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  elapsed_ms: number;
}

export interface ObservabilitySnapshot {
  task_id: string;
  task_status: string;
  total_runs: number;
  runs_with_metrics: number;
  total_reflection_rounds: number;
  latest_ai_score: number | null;
  latest_review_score: number | null;
  latest_decision: string | null;
  latest_rework_suggestion: string | null;
  usage: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    elapsed_ms: number;
    runs_with_metrics: number;
  };
  runs: ObservabilityRun[];
  reflection_rounds: ObservabilityReflectionRound[];
}

export function useObservability(taskId: string) {
  return useQuery({
    queryKey: ['observability', taskId],
    queryFn: async () => {
      const data = await apiGet<ObservabilitySnapshot | null>(`/tasks/${taskId}/observability`);
      return data;
    },
    enabled: !!taskId,
    staleTime: 5_000,
  });
}

// ---------- styles ----------

export interface StyleListFilter {
  keyword?: string;
  owner_id?: string;
  sort_by?: 'updated_at' | 'created_at' | 'name';
  order?: 'asc' | 'desc';
  limit?: number;
  offset?: number;
}

export function useStyles(filter: StyleListFilter = {}) {
  return useQuery({
    queryKey: ['styles', 'list', filter] as const,
    queryFn: async () =>
      // apiGet unwraps the `{ data, meta }` envelope, so the query returns the
      // inner `data` array directly. `meta.total` is not surfaced here; the
      // list view is unpaginated in MVP.
      apiGet<WritingStyle[]>('/styles', filter as Record<string, unknown>),
    staleTime: 10_000,
  });
}

export function useStyleDetail(styleId: string) {
  return useQuery({
    queryKey: KEYS.style(styleId),
    queryFn: async () => apiGet<StyleDetail>(`/styles/${styleId}`),
    enabled: Boolean(styleId),
  });
}

export function useCreateStyle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateStyleInput) => apiPost<StyleDetail>('/styles', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['styles'] }),
  });
}

export function useUpdateStyle(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateStyleInput) =>
      apiPatch<StyleDetail>(`/styles/${styleId}`, input),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.style(styleId) });
      qc.invalidateQueries({ queryKey: ['styles'] });
    },
  });
}

export function useDeleteStyle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (styleId: string) => apiDelete<void>(`/styles/${styleId}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['styles'] }),
  });
}

export function useExtractStyle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: ExtractStyleInput) =>
      apiPost<ExtractStyleResponse>('/styles/extract', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['styles'] }),
  });
}

// ---------- style versions (2026-07-29 reversal) ----------
//
// Six hooks mirroring the four version routes + the optimize route:
//   useStyleVersions        GET    /styles/{id}/versions
//   useCreateStyleVersion   POST   /styles/{id}/versions
//   useSetCurrentVersion    PATCH  /styles/{id}/versions/{vid}/current
//   useDeleteStyleVersion   DELETE /styles/{id}/versions/{vid}
//   useOptimizeStyle        POST   /styles/{id}/optimize   (pure LLM, no persist)
//
// Every version mutation invalidates BOTH the version list (KEYS.styleVersions)
// AND the style detail (KEYS.style) because the detail's ``current_version``
// snapshot depends on which version is current. The list (KEYS.styles) is only
// invalidated on pointer changes (set-current / delete) since the list row
// itself doesn't carry version data — but the current badge could.

/**
 * List a style's versions, newest first. The 404 on a wrong style id is
 * surfaced as a React Query error so the caller can show "风格不存在" rather
 * than an empty list that looks like "风格还没有版本".
 */
export function useStyleVersions(styleId: string) {
  return useQuery({
    queryKey: KEYS.styleVersions(styleId),
    queryFn: async () =>
      apiGet<WritingStyleVersion[]>(`/styles/${styleId}/versions`),
    enabled: Boolean(styleId),
  });
}

/**
 * POST /styles/{id}/versions — materialise a new version row. Used by both
 * the AI-optimize confirm flow (source='AI') and direct UI creation
 * (source='MANUAL'). ``set_as_current`` defaults true server-side.
 */
export function useCreateStyleVersion(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateStyleVersionInput) =>
      apiPost<WritingStyleVersion>(`/styles/${styleId}/versions`, input),
    onSuccess: () => {
      // New version ⇒ version list + style detail (current_version may
      // have flipped). The group list row is unchanged unless
      // set_as_current (handled server-side; detail refetch picks it up).
      qc.invalidateQueries({ queryKey: KEYS.styleVersions(styleId) });
      qc.invalidateQueries({ queryKey: KEYS.style(styleId) });
    },
  });
}

/**
 * PATCH /styles/{id}/versions/{vid}/current — switch the preferred
 * version. Invalidates detail + list so the current badge moves on the
 * style card too.
 */
export function useSetCurrentVersion(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (versionId: string) =>
      apiPatch<{ ok: boolean }>(`/styles/${styleId}/versions/${versionId}/current`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.style(styleId) });
      qc.invalidateQueries({ queryKey: KEYS.styles() });
    },
  });
}

/**
 * DELETE /styles/{id}/versions/{vid} — guarded delete (server-side
 * 5-layer guard returns 404/409 with friendly messages). Invalidates the
 * version list + detail; the list row is unaffected.
 */
export function useDeleteStyleVersion(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (versionId: string) =>
      apiDelete<void>(`/styles/${styleId}/versions/${versionId}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.styleVersions(styleId) });
      qc.invalidateQueries({ queryKey: KEYS.style(styleId) });
    },
  });
}

/**
 * POST /styles/{id}/optimize — pure LLM call, NO persist. Returns the
 * candidate ``suggested_description`` for the UI to preview + edit.
 * The caller commits via ``useCreateStyleVersion`` with source='AI' and
 * the user's ``set_as_current`` checkbox value. Does NOT invalidate any
 * query keys — the optimize call writes nothing.
 */
export function useOptimizeStyle(styleId: string) {
  return useMutation({
    mutationFn: async (input: OptimizeStyleInput) =>
      apiPost<OptimizeStyleResponse>(`/styles/${styleId}/optimize`, input),
  });
}

// ---------- self-evolving style proposals (P5) ----------

export interface ProposalListFilter {
  status?: EvolutionProposalStatus;
  limit?: number;
  offset?: number;
}

/** List a style's evolution proposals. Bypasses ``apiGet`` — paginated routes
 *  need ``meta.total`` and ``apiGet``'s unwrap drops it on the inner array
 *  (see ``useTasks`` for the same fix). */
export function useStyleProposals(styleId: string, filter: ProposalListFilter = {}) {
  return useQuery({
    queryKey: KEYS.styleProposals(styleId, filter),
    queryFn: async () => {
      const res = await apiClient.get(`/styles/${styleId}/evolution/proposals`, {
        params: filter,
      });
      return res.data as PagedResult<EvolutionProposal>;
    },
    enabled: Boolean(styleId),
  });
}

/** POST .../accept — flip the dormant candidate to current. */
export function useAcceptProposal(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (proposalId: string) =>
      apiPost<EvolutionProposal>(
        `/styles/${styleId}/evolution/proposals/${proposalId}/accept`,
      ),
    onSuccess: () => invalidateAfterDecision(qc, styleId),
  });
}

/** POST .../accept-edited — build a fresh version from edited text, set current. */
export function useAcceptEditedProposal(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (args: {
      proposalId: string;
      description: string;
      decisionNote?: string;
    }) =>
      apiPost<EvolutionProposal>(
        `/styles/${styleId}/evolution/proposals/${args.proposalId}/accept-edited`,
        { description: args.description, decision_note: args.decisionNote },
      ),
    onSuccess: () => invalidateAfterDecision(qc, styleId),
  });
}

/** POST .../reject — delete the candidate; keep the proposal + reason as memory. */
export function useRejectProposal(styleId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (args: { proposalId: string; reason: string }) =>
      apiPost<EvolutionProposal>(
        `/styles/${styleId}/evolution/proposals/${args.proposalId}/reject`,
        { reason: args.reason },
      ),
    onSuccess: () => invalidateAfterDecision(qc, styleId),
  });
}

/** accept / accept-edited flip current_version (style detail + versions change);
 *  reject changes only proposal status. Invalidating all three is cheap and
 *  keeps the proposals list + history fresh after any verdict. */
function invalidateAfterDecision(
  qc: ReturnType<typeof useQueryClient>,
  styleId: string,
) {
  qc.invalidateQueries({ queryKey: ['styles', styleId, 'evolution', 'proposals'] });
  qc.invalidateQueries({ queryKey: KEYS.style(styleId) });
  qc.invalidateQueries({ queryKey: KEYS.styleVersions(styleId) });
}

// ---------- knowledge ----------

/**
 * Search materials. Always hits `/materials/search` (the legacy `/materials`
 * endpoint returns an empty list when called without filters — see the
 * `else: rows = []` branch in routes/knowledge.py — so routing everything
 * through search is the only reliable way to populate pickers and lists).
 *
 * `apiGet` already unwraps the `{ data, ... }` envelope, so the query returns
 * `MaterialDto[]` directly — not `{ data: MaterialDto[] }`.
 */
export function useMaterials(filters?: MaterialSearchFilters) {
  return useQuery({
    queryKey: KEYS.materials(filters),
    queryFn: async () =>
      apiGet<MaterialDto[]>('/materials/search', {
        keyword: filters?.keyword,
        tags: filters?.tags?.join(','),
        directory_id: filters?.directory_id,
        status: filters?.status,
        limit: filters?.limit,
        offset: filters?.offset,
      }),
    staleTime: 10_000,
  });
}

export function useMaterialDetail(materialId: string) {
  return useQuery({
    queryKey: KEYS.materialDetail(materialId),
    queryFn: async () => apiGet<MaterialDto>(`/materials/${materialId}`),
    enabled: Boolean(materialId),
  });
}

export function useMaterialChunks(materialId: string) {
  return useQuery({
    queryKey: KEYS.materialChunks(materialId),
    queryFn: async () => apiGet<MaterialChunkDto[]>(`/materials/${materialId}/chunks`),
    enabled: Boolean(materialId),
  });
}

export function useDirectories() {
  return useQuery({
    queryKey: KEYS.directories(),
    queryFn: async () => apiGet<DirectoryDto[]>('/directories/tree'),
  });
}

export function useImportMarkdown() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: ImportMarkdownInput) =>
      apiPost<MaterialDto>('/materials/markdown', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['materials'] }),
  });
}

export function useImportWeb() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: ImportWebInput) => apiPost<MaterialDto>('/materials/web', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['materials'] }),
  });
}

export function useImportProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: ImportProjectInput) => {
      const form = new FormData();
      form.append('file', input.file, input.file.name);
      form.append('name', input.name);
      if (input.directory_id) form.append('directory_id', input.directory_id);
      if (input.tags && input.tags.length > 0) {
        form.append('tags', input.tags.join(','));
      }
      return apiFormPost<MaterialDto>('/materials/project', form);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['materials'] }),
  });
}

export function useArchiveMaterial() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (materialId: string) =>
      apiPost<MaterialDto>(`/materials/${materialId}/archive`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['materials'] }),
  });
}

export function useRestoreMaterial() {
  // ARCHIVED → READY (2026-08-04). Reverse of archive(); chunks/embeddings
  // are preserved on disk so retrieval surfaces this material again on next run.
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (materialId: string) =>
      apiPost<MaterialDto>(`/materials/${materialId}/restore`),
    onSuccess: (_data, materialId) => {
      qc.invalidateQueries({ queryKey: ['materials'] });
      qc.invalidateQueries({ queryKey: KEYS.materialDetail(materialId) });
    },
  });
}

export function useDeleteMaterial() {
  // Physical delete (2026-08-04). 204 No Content on success — apiDelete falls
  // back to {} for empty bodies. Caller is responsible for navigating away
  // (e.g. router.push('/knowledge')) since the detail query will 404 after.
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (materialId: string) =>
      apiDelete<void>(`/materials/${materialId}`),
    onSuccess: (_data, materialId) => {
      qc.invalidateQueries({ queryKey: ['materials'] });
      qc.removeQueries({ queryKey: KEYS.materialDetail(materialId) });
    },
  });
}

export function useRetryMaterial() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (materialId: string) =>
      apiPost<MaterialDto>(`/materials/${materialId}/retry`),
    onSuccess: (_data, materialId) => {
      qc.invalidateQueries({ queryKey: ['materials'] });
      qc.invalidateQueries({ queryKey: KEYS.materialDetail(materialId) });
    },
  });
}

export function useMoveMaterial() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: { materialId: string; directoryId: string }) =>
      apiPost<MaterialDto>(`/materials/${input.materialId}/move`, {
        directory_id: input.directoryId,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['materials'] }),
  });
}

export function useCreateDirectory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateDirectoryInput) =>
      apiPost<DirectoryDto>('/directories/tree', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.directories() }),
  });
}

export function useTransferArticle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: { articleVersionId: string; body: TransferArticleInput }) =>
      apiPost<MaterialDto>(`/articles/${input.articleVersionId}/transfer-to-knowledge`, input.body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['materials'] }),
  });
}

// ---------- LLM providers ----------

export function useLlmProviders() {
  return useQuery({
    queryKey: KEYS.providers(),
    queryFn: async () => apiGet<LlmProviderDto[]>('/llm-providers'),
  });
}

export function useLlmPresets() {
  return useQuery({
    queryKey: KEYS.presets(),
    queryFn: async () =>
      apiGet<Array<{ key: string; base_url: string; default_model: string }>>(
        '/llm-providers/presets',
      ),
    staleTime: 5 * 60_000,
  });
}

export function useCreateProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateLlmProviderInput) =>
      apiPost<LlmProviderDto>('/llm-providers', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.providers() }),
  });
}

export function useUpdateProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, input }: { id: string; input: UpdateLlmProviderInput }) =>
      apiPatch<LlmProviderDto>(`/llm-providers/${id}`, input),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.providers() }),
  });
}

export function useDeleteProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => apiDelete<void>(`/llm-providers/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.providers() }),
  });
}

export function useTestProvider() {
  return useMutation({
    mutationFn: async (id: string) =>
      apiPost<{ ok: boolean; message: string }>(`/llm-providers/${id}/test`, {}),
  });
}

// ---------- Image styles ----------

export function useImageStyles(purpose?: ImageStylePurpose) {
  return useQuery({
    queryKey: ['image-styles', purpose ?? 'all'],
    queryFn: async () =>
      apiGet<ImageStyleDto[]>('/image-styles', purpose ? { purpose } : undefined),
  });
}

export function useCreateImageStyle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateImageStyleInput) =>
      apiPost<ImageStyleDto>('/image-styles', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['image-styles'] }),
  });
}

export function useUpdateImageStyle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      id,
      input,
    }: {
      id: string;
      input: UpdateImageStyleInput;
    }) => apiPatch<ImageStyleDto>(`/image-styles/${id}`, input),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['image-styles'] }),
  });
}

export function useDeleteImageStyle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => apiDelete<void>(`/image-styles/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['image-styles'] }),
  });
}

// ---------- Web search providers ----------

export function useWebSearchProviders() {
  return useQuery({
    queryKey: KEYS.webSearchProviders(),
    queryFn: async () => apiGet<WebSearchProviderDto[]>('/web-search-providers'),
  });
}

export function useWebSearchPresets() {
  return useQuery({
    queryKey: KEYS.webSearchPresets(),
    queryFn: async () =>
      apiGet<Array<{ key: string; base_url: string; display_name: string; description: string }>>(
        '/web-search-providers/presets',
      ),
    staleTime: 5 * 60_000,
  });
}

export function useCreateWebSearchProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateWebSearchProviderInput) =>
      apiPost<WebSearchProviderDto>('/web-search-providers', input),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.webSearchProviders() }),
  });
}

export function useUpdateWebSearchProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, input }: { id: string; input: UpdateWebSearchProviderInput }) =>
      apiPatch<WebSearchProviderDto>(`/web-search-providers/${id}`, input),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.webSearchProviders() }),
  });
}

export function useDeleteWebSearchProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: string) => apiDelete<void>(`/web-search-providers/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.webSearchProviders() }),
  });
}

export function useTestWebSearchProvider() {
  return useMutation({
    mutationFn: async (id: string) =>
      apiPost<{ ok: boolean; message: string; code?: string }>(`/web-search-providers/${id}/test`, {}),
  });
}

// ---------- Prompt configuration (Settings → 提示词配置) ----------

export function usePrompts() {
  return useQuery({
    queryKey: ['prompts'] as const,
    queryFn: async () => apiGet<PromptSummary[]>('/prompts'),
  });
}

export function usePrompt(key: string | null) {
  return useQuery({
    queryKey: ['prompts', key] as const,
    queryFn: async () => apiGet<PromptDetail>(`/prompts/${key}`),
    enabled: !!key,
  });
}

export function useUpdatePrompt() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ key, input }: { key: string; input: UpdatePromptInput }) =>
      apiPut<PromptDetail>(`/prompts/${key}`, input),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['prompts'] });
    },
  });
}

export function useRestorePrompt() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (key: string) => apiPost<PromptDetail>(`/prompts/${key}/restore`, {}),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['prompts'] });
    },
  });
}

// ---------- publish (发布到平台, 首发微信公众号) ----------

export type PublishJobStatus =
  | 'PENDING'
  | 'RUNNING'
  | 'RENDERING'      // 兼容老 job 顶层 status (老 PublishJob.status 写过 RENDERING, 后端派生为 RUNNING 后前端可能仍拿到历史值)
  | 'AWAITING_CONFIRM'
  | 'PUBLISHING'     // 兼容老 status (老 job 顶层 status 写过 PUBLISHING, 新版 → RUNNING)
  | 'PUBLISHED'
  | 'FAILED';

export type SubStageStatus = 'PENDING' | 'RUNNING' | 'SUCCESS' | 'FAILED';

/** 单阶段错误项 (preprocess 阶段: mermaid 单块渲染失败等). */
export interface SubStageErrorItem {
  block_index: number;
  code: string;
  message: string;
}

export interface PublishJobDto {
  id: string;
  article_version_id: string;
  task_id: string;
  platform: string;
  theme_id: string;
  status: PublishJobStatus; // 顶层派生 status
  preview_html: string | null;
  media_id: string | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string | null;
  // ---- preprocess 子阶段 (2026-08-01 三阶段流水线) ----
  preprocess_status: SubStageStatus;
  preprocess_started_at: string | null;
  preprocess_finished_at: string | null;
  preprocess_images_count: number;
  preprocess_images_failed: number;
  preprocess_errors: SubStageErrorItem[];
  preprocess_output_dir: string | null;
  preprocess_error_code: string | null;
  preprocess_error_message: string | null;
  // ---- render 子阶段 ----
  render_status: SubStageStatus;
  render_started_at: string | null;
  render_finished_at: string | null;
  render_error_code: string | null;
  render_error_message: string | null;
  // ---- publish 子阶段 ----
  publish_status: SubStageStatus;
  publish_started_at: string | null;
  publish_finished_at: string | null;
  publish_error_code: string | null;
  publish_error_message: string | null;
}

export interface PublishTheme {
  id: string;
  display_name: string;
  accent: string;
}

export interface PlatformCredentialDto {
  id: string;
  platform: string;
  app_id: string;
  is_active: boolean;
  app_secret_masked: string;
  created_at: string | null;
}

/** 阶段一: 触发/重跑 preprocess (mermaid→PNG). 任意状态可重做. */
export function usePublishPreprocess() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      taskId: string;
      versionId: string;
      themeId?: string;
    }) =>
      apiPost<PublishJobDto>(
        `/tasks/${input.taskId}/article-versions/${input.versionId}/publish/preprocess`,
        { theme_id: input.themeId ?? 'moyu-green' },
      ),
    onSuccess: (job) => {
      qc.invalidateQueries({ queryKey: KEYS.publishJobs(job.task_id, job.article_version_id) });
      qc.invalidateQueries({ queryKey: KEYS.publishJob(job.id) });
    },
  });
}

/** 阶段二: 触发/重跑 render (主题渲染). 前置: preprocess SUCCESS.
 *  旧版本同时含 mermaid+主题渲染, 新版语义 = render-only (客户端须先调 preprocess). */
export function usePublishRender() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      taskId: string;
      versionId: string;
      platform?: string;
      themeId?: string;
      coverSrc?: string;
    }) =>
      apiPost<PublishJobDto>(
        `/tasks/${input.taskId}/article-versions/${input.versionId}/publish`,
        {
          platform: input.platform ?? 'wechat',
          theme_id: input.themeId ?? 'moyu-green',
          cover_src: input.coverSrc ?? null,
        },
      ),
    onSuccess: (job) => {
      qc.invalidateQueries({ queryKey: KEYS.publishJobs(job.task_id, job.article_version_id) });
      qc.invalidateQueries({ queryKey: KEYS.publishJob(job.id) });
    },
  });
}

/** 一键 preprocess → render (不发布). 命令层 celery chain 串行. */
export function usePublishOneClick() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      jobId: string;
      themeId?: string;
      coverSrc?: string;
    }) =>
      apiPost<PublishJobDto>(
        `/publish/jobs/${input.jobId}/oneclick`,
        {
          theme_id: input.themeId ?? 'moyu-green',
          cover_src: input.coverSrc ?? null,
        },
      ),
    onSuccess: (job) => {
      qc.invalidateQueries({ queryKey: KEYS.publishJobs(job.task_id, job.article_version_id) });
      qc.invalidateQueries({ queryKey: KEYS.publishJob(job.id) });
    },
  });
}

/** 单个 PublishJob 状态/预览 (WS PUBLISH_* invalidate + refetchInterval 兜底). */
export function usePublishJob(
  jobId: string | null | undefined,
  opts: { refetchInterval?: number | false } = {},
) {
  return useQuery({
    queryKey: KEYS.publishJob(jobId ?? ''),
    queryFn: async () => apiGet<PublishJobDto>(`/publish/jobs/${jobId}`),
    enabled: Boolean(jobId),
    refetchInterval: opts.refetchInterval ?? false,
    refetchIntervalInBackground: false,
  });
}

/** 某 task 某 version 的发布任务列表 (取最新 = 当前活跃 job). */
export function usePublishJobs(taskId: string, versionId: string) {
  return useQuery({
    queryKey: KEYS.publishJobs(taskId, versionId),
    queryFn: async () =>
      apiGet<PublishJobDto[]>(
        `/tasks/${taskId}/article-versions/${versionId}/publish/jobs`,
      ),
    enabled: Boolean(taskId && versionId),
  });
}

/** 切主题重渲染 (AWAITING_CONFIRM, 确定性秒出). */
export function usePublishRerender() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: { jobId: string; themeId: string }) =>
      apiPost<PublishJobDto>(`/publish/jobs/${input.jobId}/re-render`, { theme_id: input.themeId }),
    onSuccess: (job) => {
      qc.invalidateQueries({ queryKey: KEYS.publishJob(job.id) });
    },
  });
}

/** LLM 美化 (AWAITING_CONFIRM 内异步, 可选模型 + 思考). */
export function usePublishBeautify() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: { jobId: string; providerId?: string; enableThinking?: boolean }) =>
      apiPost<PublishJobDto>(`/publish/jobs/${input.jobId}/beautify`, {
        provider_id: input.providerId ?? null,
        enable_thinking: input.enableThinking ?? null,
      }),
    onSuccess: (job) => {
      qc.invalidateQueries({ queryKey: KEYS.publishJob(job.id) });
    },
  });
}

/** 人工确认 → 发布. 前置: preprocess + render 都 SUCCESS.
 *  设计: 触发 publish 子阶段 (worker 跑 publisher).
 *  注: plan 提到的 ``usePublishPublish`` 与本 hook 重名/重复, 故合并; 不新增. */
export function usePublishConfirm() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (jobId: string) => apiPost<PublishJobDto>(`/publish/jobs/${jobId}/confirm`),
    onSuccess: (job) => {
      qc.invalidateQueries({ queryKey: KEYS.publishJob(job.id) });
    },
  });
}

export function usePublishThemes() {
  return useQuery({
    queryKey: KEYS.publishThemes(),
    queryFn: async () => apiGet<PublishTheme[]>('/publish/themes'),
  });
}

export function usePlatformCredentials() {
  return useQuery({
    queryKey: KEYS.platformCredentials(),
    queryFn: async () => apiGet<PlatformCredentialDto[]>('/platform-credentials'),
  });
}

export function useSavePlatformCredential() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      credentialId?: string; // 有 = PATCH 更新; 无 = POST 新建
      platform: string;
      appId: string;
      appSecret?: string; // 更新时空 = 不改; 新建时必填
    }) => {
      if (input.credentialId) {
        return apiPatch<PlatformCredentialDto>(`/platform-credentials/${input.credentialId}`, {
          app_id: input.appId,
          ...(input.appSecret ? { app_secret: input.appSecret } : {}),
        });
      }
      return apiPost<PlatformCredentialDto>('/platform-credentials', {
        platform: input.platform,
        app_id: input.appId,
        app_secret: input.appSecret ?? '',
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEYS.platformCredentials() });
    },
  });
}
