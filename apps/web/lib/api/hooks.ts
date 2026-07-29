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
  CreateLlmProviderInput,
  CreateStyleInput,
  CreateStyleVersionInput,
  CreateTaskInput,
  DirectoryDto,
  ExtractStyleInput,
  ExtractStyleResponse,
  ImportMarkdownInput,
  ImportProjectInput,
  ImportWebInput,
  LlmProviderDto,
  WebSearchProviderDto,
  CreateWebSearchProviderInput,
  UpdateWebSearchProviderInput,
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
  UpdateLlmProviderInput,
  UpdatePromptInput,
  UpdateStyleInput,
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
  materials: (filters?: MaterialSearchFilters) => ['materials', filters ?? {}] as const,
  materialDetail: (id: string) => ['materials', id] as const,
  materialChunks: (id: string) => ['materials', id, 'chunks'] as const,
  directories: () => ['directories'] as const,
  providers: () => ['llm-providers'] as const,
  presets: () => ['llm-providers', 'presets'] as const,
  webSearchProviders: () => ['web-search-providers'] as const,
  webSearchPresets: () => ['web-search-providers', 'presets'] as const,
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
