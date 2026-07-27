// Settings → 提示词配置 — wire-format DTOs (mirror the backend
// response shapes from `apps/api/app/adapters/http/routes/prompts.py`).

export type PromptRiskLevel = 'safe' | 'moderate' | 'advanced';

export interface PromptSummary {
  key: string;
  description: string;
  risk_level: PromptRiskLevel;
  preview: string;
  updated_at: string | null;
}

export interface PromptDetail {
  key: string;
  text: string;
  default: string;
  risk_level: PromptRiskLevel;
  description: string;
  updated_at: string | null;
}

export interface UpdatePromptInput {
  text: string;
  // Required true when the row's risk_level is "advanced" (only
  // ``prompt.schema.markdown_content.description`` in this iteration).
  acknowledge_risk: boolean;
}
