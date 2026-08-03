/** Wire-format DTOs mirror OpenAPI types under packages/contracts. */
import type { ReactElement } from 'react';

export type TaskStatus =
  | 'DRAFT'
  | 'QUEUED'
  | 'RUNNING'
  | 'REFLECTING'
  | 'WAITING_REVIEW'
  | 'REWORKING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED';

export type TaskRunStatus = 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELLED';

export type ArticleVersionStatus = 'DRAFT' | 'WAITING_REVIEW' | 'COMPLETED' | 'DISCARDED';

export type ReviewDecision = 'APPROVE' | 'REQUEST_REWORK';

export type MaterialType = 'MARKDOWN' | 'WEB' | 'PROJECT';

export type MaterialStatus = 'IMPORTING' | 'READY' | 'FAILED' | 'ARCHIVED';

export type LlmPresetKey = 'MINIMAX' | 'GLM' | 'CUSTOM';

/** Four model modalities. One LlmProviderConfig = one modality (migration 0023). */
export type LlmModality = 'TEXT' | 'IMAGE' | 'VIDEO' | 'AUDIO';

export interface PagedResult<T> {
  data: T[];
  meta?: { total: number; page: number; page_size: number };
}

export interface TaskSummary {
  id: string;
  topic: string;
  status: TaskStatus;
  updated_at: string;
}

export interface TaskRunSnapshot {
  id: string;
  run_index: number;
  status: TaskRunStatus;
  started_at: string | null;
  finished_at: string | null;
}

export interface ArticleVersionSnapshot {
  id: string;
  version_index: number;
  status: ArticleVersionStatus;
}

export interface TaskUsageBreakdownRow {
  run_id: string;
  run_index: number;
  started_at: string | null;
  finished_at: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  elapsed_ms: number;
}

export interface TaskUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  elapsed_ms: number;
  runs_with_metrics: number;
  breakdown: TaskUsageBreakdownRow[];
}

export interface TaskDetail {
  id: string;
  topic: string;
  status: TaskStatus;
  max_reflection_rounds: number;
  /** STYLE GROUP id (the legacy single field, kept for backward compat
   *  with the list page's `styles.data.find(s => s.id === task.style_id)`
   *  matcher). Use `style` for the rich snapshot. NULL only when the
   *  style/version couldn't be resolved (transient edge case). */
  style_id: string | null;
  /** 2026-07-29 reversal rich snapshot — the parent style GROUP plus the
   *  PINNED version (the row the drafter actually read). NULL only in
   *  the transient unresolved edge case. */
  style?: {
    style_id: string;
    style_name: string;
    style_version_id: string;
    style_version: {
      id: string;
      description: string;
      source: 'MANUAL' | 'AI' | 'EXTRACTED';
      version_label: string | null;
      created_at: string;
    };
  } | null;
  /** The version the task pinned at create-time. Equals
   *  `style.style_version_id` when `style` is present; NULL in the
   *  transient unresolved edge case. */
  style_version_id?: string | null;
  llm_provider_config_id: string | null;
  web_search_enabled: boolean;
  /** ReAct 分段生成开关 (true=draft/rewrite 逐段生成 + 逐段 WS 流式推送)。
   *  缺省 undefined/false (一次性整篇) 兼容旧任务。 */
  paragraph_mode?: boolean;
  /** 创作指引(可选用户提示词, 后端 writing_guidance)。未填为 null。 */
  writing_guidance: string | null;
  selected_material_ids: string[];
  latest_run: TaskRunSnapshot | null;
  latest_version: ArticleVersionSnapshot | null;
  /** FR-020 / SC-009 — aggregated token + latency usage across runs.
   *  Populated by UsageAggregationService on the backend; absent on older
   *  rows before US4. */
  usage?: TaskUsage;
}

export interface CreateTaskInput {
  topic: string;
  max_reflection_rounds?: number;
  web_search_enabled?: boolean;
  use_knowledge_base?: boolean;
  selected_material_ids?: string[];
  /** ReAct 分段生成开关 (true=逐段流式, false=一次性整篇)。 */
  paragraph_mode?: boolean;
  /** 创作指引(可选, <=200 字, 平行于写作风格拼进 system prompt)。 */
  writing_guidance?: string;
  style_id: string;
  llm_provider_config_id: string;
}

export interface ParagraphDto {
  id: string;
  paragraph_id: string;
  ordinal: number;
  content_md: string;
}

export interface ReviewInput {
  score: number;
  comment?: string;
  rating_detail?: { factuality: number; style_match: number; readability: number };
  decision?: ReviewDecision;
  rework_suggestion?: string;
  requested_reflection_rounds?: number;
}

export interface WritingStyle {
  id: string;
  name: string;
  owner_id: string;
  /** The style's preferred version pointer (group → version). NULL only
   *  in transient post-migration state; create_task 409s in that case.
   *  No DB-level FK — application-layer validated (see registry reversal
   *  2026-07-29). */
  current_version_id: string | null;
  created_at: string;
  updated_at: string;
}

/** A single immutable version of a style. Owns the ``description`` the
 *  drafter reads. source distinguishes how the row was produced. */
export interface WritingStyleVersion {
  id: string;
  writing_style_id: string;
  description: string;
  source: 'MANUAL' | 'AI' | 'EXTRACTED';
  version_label: string | null;
  created_at: string;
  created_by: string | null;
}

/** A self-evolving-style diagnosis proposal + its human verdict (P5).
 *  root_cause=STYLE carries a dormant source='AI' candidate version
 *  (proposed_version_id); NON_STYLE/PARSE_FAILED carry null. After REJECT the
 *  candidate row is deleted, so proposed_version_id dangles (no FK). */
export type EvolutionProposalRootCause = 'STYLE' | 'NON_STYLE' | 'PARSE_FAILED';
export type EvolutionProposalStatus = 'PENDING' | 'ACCEPTED' | 'ACCEPTED_EDITED' | 'REJECTED';

export interface EvolutionProposal {
  id: string;
  style_id: string;
  triggered_by_task_id: string | null;
  triggered_by_review_id: string | null;
  triggered_by_version_id: string | null;
  triggered_paragraph_ids: string[];
  root_cause: EvolutionProposalRootCause;
  diagnosis_report: string;
  proposed_version_id: string | null;
  status: EvolutionProposalStatus;
  decision_note: string | null;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
}

export interface StyleDetail extends WritingStyle {
  /** Rich snapshot: the current version hydrated by the route layer so
   *  the detail page can render the full state in one round-trip. */
  current_version: WritingStyleVersion | null;
}

export interface CreateStyleInput {
  name: string;
  description?: string;
  owner_id?: string;
  version_label?: string;
}

export interface UpdateStyleInput {
  /** Renames the style GROUP (writing_styles.name). */
  name?: string;
  /** Sugar: creates a new ``source='MANUAL'`` version and sets it
   *  current in the same transaction. */
  description?: string;
  version_label?: string;
  /** Whether the new version also becomes the preferred one. Default
   *  true. */
  set_as_current?: boolean;
}

export interface CreateStyleVersionInput {
  description: string;
  source?: 'MANUAL' | 'AI' | 'EXTRACTED';
  version_label?: string;
  /** Default true — the AI-optimize preview passes the user's checkbox
   *  value here so they can keep the candidate around without flipping
   *  the pointer. */
  set_as_current?: boolean;
}

export interface OptimizeStyleInput {
  user_input_text: string;
  provider_id?: string;
  enable_thinking?: boolean;
  max_tokens?: number;
}

/** Pure LLM reply — NOT persisted. The caller (UI) previews, edits, then
 *  commits via POST /v1/styles/{id}/versions with source='AI'. */
export interface OptimizeStyleResponse {
  suggested_description: string;
}

export interface ExtractStyleInput {
  name?: string;
  /** Knowledge-base material ids; backend resolves each to its chunks. */
  material_ids: string[];
  user_hint?: string;
  owner_id?: string;
  /** Optional LLM provider override. When omitted, backend uses
   *  `LlmProviderFactory.create_default` (first active by created_at). */
  provider_id?: string;
  /** Tri-state GLM-family thinking toggle. Omitted when no provider is
   *  chosen (model default); true/false forces enabled/disabled. */
  enable_thinking?: boolean;
}

export interface ExtractStyleResponse {
  suggested_name: string;
  description: string;
}

export interface MaterialDto {
  id: string;
  name: string;
  material_type: MaterialType;
  directory_id?: string | null;
  status: MaterialStatus;
  tags: string[];
  retry_count: number;
  import_error?: Record<string, unknown> | null;
  /** Populated when this material was created via article → knowledge transfer. */
  source_task_id?: string | null;
  /** Number of chunks the material has been split into (0 while IMPORTING). */
  chunk_count?: number;
  created_at: string;
  updated_at: string;
}

export interface MaterialChunkDto {
  id: string;
  material_id: string;
  ordinal: number;
  content_md: string;
  token_count: number;
}

/** US5 / T116 / FR-013 — one round of LLM self-evaluation. Field shape
 *  matches the backend route at ``/v1/article-versions/{id}/reflection-rounds``.
 *  The backend already filters CoT/tool-chain raw text via redaction; the
 *  ``lib/llm/reflection.ts`` bridge is a defense-in-depth backstop for
 *  stale or malformed rows. */
export interface ReflectionRoundDto {
  id: string;
  run_id: string;
  round_index: number;
  article_version_id: string;
  issues: string[];
  suggestions: string[];
  rewrite_summary: string;
  /** 0..100; ``null`` when the LLM did not return a numeric score. */
  ai_score: number | null;
  reflection_summary: string;
  created_at: string;
}

/** Stage timeline — refresh-resilient per-actor progress for a run (2026-07).
 *  Matches backend ``GET /v1/tasks/{id}/runs/{runId}/stages``. The
 *  ``reasoning_content`` field carries the model's CoT verbatim — single-user
 *  project, user decision 2026-07 (no redaction on this path: it arrives via
 *  REST, not the WS event surface the redact layer guards). */
export type StageType = 'DRAFT' | 'REFLECT' | 'REWRITE' | 'REVIEW' | 'REVIEWED';
export type StageStatus = 'RUNNING' | 'COMPLETED' | 'FAILED' | 'SKIPPED';

export interface StageDto {
  id: string;
  run_id: string;
  task_id: string;
  stage_key: string;
  stage_type: StageType;
  status: StageStatus;
  round_index: number | null;
  /** Model CoT, verbatim — NOT redacted (single-user project). */
  reasoning_content: string | null;
  result_summary: Record<string, unknown>;
  article_version_id: string | null;
  reflection_round_id: string | null;
  started_at: string | null;
  finished_at: string | null;
  elapsed_ms: number | null;
  /** Per-stage token usage (输入/输出/合计/缓存命中). Null for RUNNING /
   *  REVIEWED / pre-token-tracking rows — the UI renders the token chip
   *  only when total_tokens > 0. */
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  cached_tokens: number | null;
  created_at: string | null;
}

export interface ImportMarkdownInput {
  name: string;
  directory_id?: string | null;
  tags?: string[];
  markdown: string;
}

export interface ImportWebInput {
  name: string;
  directory_id?: string | null;
  tags?: string[];
  source_url: string;
  allow_private_network?: boolean;
}

export interface ImportProjectInput {
  name: string;
  directory_id?: string | null;
  tags?: string[];
  /** A File or Blob from the browser upload control. */
  file: File;
}

export interface MaterialSearchFilters {
  keyword?: string;
  tags?: string[];
  directory_id?: string;
  status?: MaterialStatus;
  limit?: number;
  offset?: number;
}

export interface TransferArticleInput {
  material_name: string;
  directory_id?: string | null;
  tags?: string[];
  conflict_policy?: 'reject' | 'replace' | 'rename';
}

export interface DirectoryDto {
  id: string;
  name: string;
  parent_id?: string | null;
  path: string;
}

export interface CreateDirectoryInput {
  name: string;
  parent_id?: string | null;
}

export interface LlmProviderDto {
  id: string;
  display_name: string;
  preset_key?: LlmPresetKey | null;
  modality: LlmModality;
  base_url: string;
  /** Default model (the one chat / image generation invokes). */
  model_name: string;
  /** Same-modality model names. */
  models: string[];
  /** Modality-specific config (TEXT: temperature/max_tokens/thinking_enabled/
   *  timeout_seconds; IMAGE: aspect_ratio/response_format/n). */
  settings: Record<string, unknown>;
  allow_private_network: boolean;
  is_active: boolean;
  last_connected_at?: string | null;
  api_key_masked: string;
}

export interface CreateLlmProviderInput {
  display_name: string;
  preset_key?: LlmPresetKey;
  modality: LlmModality;
  base_url: string;
  api_key: string;
  /** Default model. */
  model_name: string;
  /** Same-modality model names. */
  models: string[];
  /** Modality-specific config JSON. */
  settings: Record<string, unknown>;
  allow_private_network?: boolean;
}

/** PATCH /llm-providers/{id} — all fields optional. `preset_key` is not
 *  editable server-side (see UpdateProviderBody); omit `api_key` to keep the
 *  existing encrypted key. */
export interface UpdateLlmProviderInput {
  display_name?: string;
  base_url?: string;
  api_key?: string;
  model_name?: string;
  models?: string[];
  settings?: Record<string, unknown>;
  allow_private_network?: boolean;
  is_active?: boolean;
}

// ---------- Image styles ----------

export type ImageStylePurpose = 'COVER' | 'BODY' | 'GENERAL';

export interface ImageStyleDto {
  id: string;
  name: string;
  purpose: ImageStylePurpose;
  prompt: string;
  aspect_ratio?: string | null;
  is_active: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface CreateImageStyleInput {
  name: string;
  purpose: ImageStylePurpose;
  prompt: string;
  aspect_ratio?: string | null;
  is_active?: boolean;
}

export interface UpdateImageStyleInput {
  name?: string;
  purpose?: ImageStylePurpose;
  prompt?: string;
  aspect_ratio?: string | null;
  is_active?: boolean;
}

// ---------- Web search providers ----------

export type WebSearchPresetKey = 'BOCHA' | 'TAVILY';

export interface WebSearchProviderDto {
  id: string;
  display_name: string;
  preset_key?: WebSearchPresetKey | null;
  base_url: string;
  count_default: number;
  timeout_seconds: number;
  freshness?: string | null;
  is_active: boolean;
  priority: number;
  last_connected_at?: string | null;
  api_key_masked: string;
}

export interface CreateWebSearchProviderInput {
  display_name: string;
  preset_key?: WebSearchPresetKey;
  base_url?: string;
  api_key: string;
  count_default?: number;
  timeout_seconds?: number;
  freshness?: string | null;
  is_active?: boolean;
  priority?: number;
}

/** PATCH /web-search-providers/{id} — all fields optional. Omit `api_key` to
 *  keep the existing encrypted key. */
export interface UpdateWebSearchProviderInput {
  display_name?: string;
  base_url?: string;
  api_key?: string;
  count_default?: number;
  timeout_seconds?: number;
  freshness?: string | null;
  is_active?: boolean;
  priority?: number;
}

export interface TaskEventEnvelope {
  event_id: string;
  task_id: string;
  run_id: string | null;
  type: string;
  sequence: number;
  occurred_at: string;
  payload: Record<string, unknown>;
}

export interface ApiErrorShape {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

// Re-export AntD ReactElement type for theme tokens consumers.
export type { ReactElement };

// Settings → 提示词配置
export type {
  PromptDetail,
  PromptRiskLevel,
  PromptSummary,
  UpdatePromptInput,
} from './prompts';
