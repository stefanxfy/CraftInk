/**
 * Frontend redaction fallback — US5 / T127b / FR-013 + FR-025.
 *
 * The backend already filters reflection payloads through
 * `app.infrastructure.llm.redaction` before persisting. This module is
 * the *display-layer* backstop: even if a malformed event or a stale
 * cached row reaches the browser, no raw chain-of-thought / tool trace
 * is rendered to the reviewer.
 *
 * Two functions:
 *   - `redactReflectionPayload(body)` — keep only the FR-013 allowlist,
 *     strip CoT markers from each string field.
 *   - `redactEventPayload(payload)` — defence-in-depth for the WS/REST
 *     event surface; drop any key whose name suggests raw reasoning.
 */

const ALLOWED_REFLECTION_KEYS = new Set([
  'issues',
  'suggestions',
  'rewrite_summary',
  'ai_score',
  'reflection_summary',
]);

// Content-level CoT / tool-trace markers. Order matters: block markers
// (greedy across newlines) first, then inline prefixes, then stray tokens.
const COT_PATTERNS: RegExp[] = [
  /<think>.*?<\/think>/gis,
  /<reasoning>.*?<\/reasoning>/gis,
  /<scratchpad>.*?<\/scratchpad>/gis,
  /<reflection_internal>.*?<\/reflection_internal>/gis,
  /```(?:tool|json_tool|scratchpad).*?```/gis,
  /^\s*(?:thinking|internal reasoning|内部推理|cot)\s*:\s*/i,
  /<\|[^|]*\|>/g,
];

function redactString(value: string): string {
  if (typeof value !== 'string' || value.length === 0) return value;
  let out = value;
  for (const pattern of COT_PATTERNS) {
    out = out.replace(pattern, '');
  }
  return out.trim();
}

export interface RedactedReflection {
  issues?: string[];
  suggestions?: string[];
  rewrite_summary?: string;
  ai_score?: number;
  reflection_summary?: string;
}

/**
 * Filter a raw reflection payload (from an LLM-shaped event or a stale
 * row) down to the FR-013 allowlist, with CoT stripping on each string.
 * Returns an empty object for non-object input — callers render "—".
 */
export function redactReflectionPayload(body: unknown): RedactedReflection {
  if (!body || typeof body !== 'object') return {};
  const src = body as Record<string, unknown>;
  const out: RedactedReflection = {};
  for (const key of ALLOWED_REFLECTION_KEYS) {
    if (!(key in src)) continue;
    const value = src[key];
    if (key === 'ai_score') {
      if (typeof value === 'number' && Number.isFinite(value)) {
        out.ai_score = Math.max(0, Math.min(100, Math.round(value)));
      }
    } else if (Array.isArray(value)) {
      (out as Record<string, unknown>)[key] = value
        .filter((v): v is string => typeof v === 'string')
        .map(redactString);
    } else if (typeof value === 'string') {
      (out as Record<string, unknown>)[key] = redactString(value);
    }
    // Non-string / non-number allowlisted values are dropped.
  }
  return out;
}

const FORBIDDEN_EVENT_KEY = /(raw_reasoning|cot|chain.of.thought|internal_|scratchpad|tool_trace)/i;

/**
 * Defence-in-depth for event payloads. Drops any key whose name suggests
 * raw reasoning and runs string values through the CoT stripper. Most
 * event payloads are benign (run_id, sequence) and pass through intact.
 */
export function redactEventPayload(payload: unknown): Record<string, unknown> {
  if (!payload || typeof payload !== 'object') return {};
  const src = payload as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(src)) {
    if (FORBIDDEN_EVENT_KEY.test(key)) continue;
    if (typeof value === 'string') {
      out[key] = redactString(value);
    } else if (Array.isArray(value)) {
      out[key] = value.map((v) => (typeof v === 'string' ? redactString(v) : v));
    } else {
      out[key] = value;
    }
  }
  return out;
}

export { ALLOWED_REFLECTION_KEYS };
