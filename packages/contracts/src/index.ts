/**
 * Shared DTO contracts between the CraftInk API and Web clients.
 *
 * The FastAPI app's OpenAPI schema is the source of truth; this package is the
 * shipping target for the auto-generated TypeScript DTOs. The actual generator
 * (`scripts/build-dto.ts`) lands in Phase 10 polish — until then we publish
 * hand-rolled shapes that mirror the routes declared in `apps/api`.
 */

// ----- Task lifecycle (US1) -----

export type ArticleTaskStatus =
  | 'DRAFT'
  | 'QUEUED'
  | 'RUNNING'
  | 'REFLECTING'
  | 'WAITING_REVIEW'
  | 'REWORKING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED';

export type TaskRunStatus =
  | 'QUEUED'
  | 'RUNNING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED';

export type ArticleVersionStatus =
  | 'DRAFT'
  | 'WAITING_REVIEW'
  | 'COMPLETED'
  | 'DISCARDED';

export type ReviewDecision = 'APPROVE' | 'REQUEST_REWORK';

export type MaterialImportStatus = 'IMPORTING' | 'READY' | 'FAILED' | 'ARCHIVED';

export type MaterialType = 'MARKDOWN' | 'WEB' | 'PROJECT';

export type StyleSource = 'MANUAL' | 'EXTRACTED' | 'OPTIMIZED';

export type ProposalStatus = 'PENDING' | 'ACCEPTED' | 'REJECTED';

export type LlmPreset = 'MINIMAX' | 'GLM' | 'CUSTOM';

export interface ApiError {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}
