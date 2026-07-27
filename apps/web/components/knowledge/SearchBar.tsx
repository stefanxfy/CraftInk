'use client';

import { Input, Select, Space } from 'antd';
import { useEffect, useState } from 'react';

import type { MaterialSearchFilters, MaterialStatus, MaterialType } from '../../types';

const STATUS_OPTIONS: { label: string; value: MaterialStatus }[] = [
  { label: '导入中', value: 'IMPORTING' },
  { label: '就绪', value: 'READY' },
  { label: '失败', value: 'FAILED' },
  { label: '已归档', value: 'ARCHIVED' },
];

interface SearchBarProps {
  directories: Array<{ id: string; name: string; path: string }>;
  value: MaterialSearchFilters;
  onChange: (next: MaterialSearchFilters) => void;
  /** Debounce delay in ms for the keyword input. Defaults to 300. */
  debounceMs?: number;
}

/**
 * Knowledge base search controls. The keyword input is debounced locally
 * (default 300ms) to avoid hitting the API on every keystroke; status /
 * directory / tags selection propagates immediately so the user sees the
 * filter land without delay.
 */
export function SearchBar({ directories, value, onChange, debounceMs = 300 }: SearchBarProps) {
  const [keywordInput, setKeywordInput] = useState(value.keyword ?? '');

  useEffect(() => {
    const handle = window.setTimeout(() => {
      if ((value.keyword ?? '') !== keywordInput) {
        onChange({ ...value, keyword: keywordInput || undefined });
      }
    }, debounceMs);
    return () => window.clearTimeout(handle);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keywordInput]);

  return (
    <Space.Compact style={{ width: '100%' }}>
      <Input.Search
        allowClear
        placeholder="按名称搜索"
        value={keywordInput}
        onChange={(e) => setKeywordInput(e.target.value)}
        onSearch={(kw) => onChange({ ...value, keyword: kw || undefined })}
        style={{ width: '40%' }}
      />
      <Select
        allowClear
        placeholder="目录"
        style={{ minWidth: 160 }}
        value={value.directory_id ?? undefined}
        onChange={(directory_id) => onChange({ ...value, directory_id })}
        options={directories.map((d) => ({ label: d.path || d.name, value: d.id }))}
      />
      <Select
        allowClear
        placeholder="状态"
        style={{ minWidth: 130 }}
        value={value.status ?? undefined}
        onChange={(status) => onChange({ ...value, status })}
        options={STATUS_OPTIONS}
      />
      <Select
        allowClear
        mode="tags"
        placeholder="标签"
        style={{ minWidth: 200 }}
        value={value.tags ?? []}
        onChange={(tags: string[]) => onChange({ ...value, tags })}
      />
    </Space.Compact>
  );
}

/** Re-export for convenience (the type lives in /types). */
export type { MaterialSearchFilters, MaterialStatus, MaterialType };
