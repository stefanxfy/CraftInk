/**
 * Reflection payload bridge — US5 / T116 / FR-013.
 *
 * Thin convenience layer over ``lib/llm/redact.ts`` so component code
 * doesn't need to import the (deliberately generically-named) redactor
 * directly. The backend is the source of truth for filtering CoT raw
 * text out of persisted reflection rounds; this bridge is the
 * display-layer backstop (defence-in-depth) for stale rows, malformed
 * websocket events, or future code paths that bypass the backend filter.
 *
 * Usage:
 *   const { data: rounds } = useReflectionRounds(versionId);
 *   const safe = rounds?.map(extractReflection) ?? [];
 *   // ...render safe[i].issues / suggestions / reflection_summary
 */
import { redactReflectionPayload, type RedactedReflection } from './redact';

/** Extract a FR-013-allowlisted view of a reflection round. The input can be
 *  a ``ReflectionRoundDto`` (the common case) or any plain object from a
 *  websocket event payload. The output is always the same shape regardless
 *  of the input — keys outside the allowlist are dropped, CoT markers are
 *  stripped from each string. */
export function extractReflection(input: unknown): RedactedReflection {
  return redactReflectionPayload(input);
}

export type { RedactedReflection };
