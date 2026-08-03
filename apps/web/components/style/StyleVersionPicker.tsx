'use client';

/**
 * StyleVersionPicker (AC-14, 2026-07-30).
 *
 * A Select that lists EVERY WritingStyleVersion of a style, for the reviewer
 * to pick the diagnosis BASELINE (the version whose ``description`` feeds the
 * diagnose LLM). Shared by the rework form (ReviewPanel) so the
 * two entry points can't drift.
 *
 * Default / fallback contract (mirrors the backend's
 * ``resolve_diagnose_base_style_version``):
 *   - The caller seeds ``selected`` with the TASK PIN (``task.style_version_id``).
 *   - While that pin exists in the version list it is NEVER auto-changed —
 *     even if it is neither current nor newest. Reviewer intent is preserved.
 *   - Only when the pinned id is ABSENT from the list (deleted) does this
 *     component call ``onChange`` with a fallback: the style's
 *     ``current_version_id`` if still present, else the newest (versions[0]).
 *   - The current version gets a「（当前）」badge sourced from
 *     ``useStyleDetail`` (the version list has no ``is_current`` flag).
 *
 * The component emits ONLY a version UUID via ``onChange`` — never the
 * ``description`` text (the backend rejects description in any payload).
 */
import { Select, Typography } from 'antd';
import { useEffect, useMemo, useRef } from 'react';

import { useStyleDetail, useStyleVersions } from '../../lib/api/hooks';

const { Text } = Typography;

export interface StyleVersionPickerProps {
  styleId: string;
  /** The currently-selected baseline version id (usually the task pin).
   *  Named ``value`` so the picker is a drop-in AntD Form.Item child
   *  (Form.Item injects ``value`` + ``onChange`` automatically). Optional
   *  because AntD supplies them via cloneElement at runtime — TS can't see
   *  that, so the props are declared optional and guarded internally. */
  value?: string;
  onChange?: (versionId: string) => void;
  disabled?: boolean;
}

function formatLabel(version: {
  version_label: string | null;
  created_at: string;
  source: string;
}): string {
  // Prefer the human-written label; fall back to source + creation date so
  // every option is identifiable even when labels are absent (AI/EXTRACTED
  // versions often have no label).
  if (version.version_label?.trim()) return version.version_label.trim();
  const date = new Date(version.created_at).toLocaleString();
  const sourceTag = version.source === 'AI' ? 'AI' : version.source === 'EXTRACTED' ? '抽取' : '手动';
  return `${sourceTag} · ${date}`;
}

export function StyleVersionPicker({
  styleId,
  value,
  onChange,
  disabled,
}: StyleVersionPickerProps) {
  const versionsQuery = useStyleVersions(styleId);
  const styleQuery = useStyleDetail(styleId);
  // Stable reference — the effect's ``versions`` dep would otherwise be a new
  // array on every render (``?? []``), defeating the useEffect deps lint
  // and re-running the fallback effect unnecessarily.
  const versions = useMemo(() => versionsQuery.data ?? [], [versionsQuery.data]);
  const currentVersionId = styleQuery.data?.current_version_id ?? null;

  // Track the last fallback we applied for a given (styleId, selected, fallback)
  // triple so a re-render with the same data doesn't fire onChange in a loop.
  // Ref (not state) so it never triggers a re-render itself.
  const lastFallback = useRef<string>('');

  useEffect(() => {
    if (versionsQuery.isLoading || versions.length === 0) return;

    const selectedExists = versions.some((v) => v.id === value);
    if (selectedExists) {
      lastFallback.current = '';
      return; // pin (or prior pick) still valid — never override reviewer intent.
    }

    // Pinned id is gone (deleted): fall back to current, else newest.
    const currentExists = currentVersionId
      ? versions.some((v) => v.id === currentVersionId)
      : false;
    const fallbackId = (currentExists ? currentVersionId : versions[0]?.id) ?? null;
    if (!fallbackId) return;

    const key = `${styleId}|${value ?? ''}|${fallbackId}`;
    if (lastFallback.current === key) return; // already applied this fallback
    lastFallback.current = key;
    onChange?.(fallbackId);
  }, [versionsQuery.isLoading, versions, value, currentVersionId, styleId, onChange]);

  if (versionsQuery.isError) {
    return <Text type="danger">写作风格版本加载失败，请重试</Text>;
  }
  if (!versionsQuery.isLoading && versions.length === 0) {
    return <Text type="warning">该写作风格暂无版本，无法诊断</Text>;
  }

  return (
    <Select
      value={value}
      onChange={onChange ?? (() => {})}
      loading={versionsQuery.isLoading}
      disabled={disabled || versions.length === 0}
      style={{ width: '100%' }}
      placeholder="请选择诊断基线版本"
      options={versions.map((v) => ({
        value: v.id,
        label: `${formatLabel(v)}${v.id === currentVersionId ? '（当前）' : ''}`,
      }))}
    />
  );
}

export default StyleVersionPicker;
