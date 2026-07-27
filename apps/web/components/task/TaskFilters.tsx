'use client';

import { Input, Segmented, Select, Space } from 'antd';

import { STATUS_FILTER_ORDER, STATUS_LABEL } from '../../lib/theme/status';
import type { TaskStatus } from '../../types';

/** Filter state TasksView owns. Kept separate from the useTasks query so
 *  the component is purely controlled + reusable. ``status === 'ALL'`` maps
 *  to "no status filter". */
export interface TaskFilterState {
  status: TaskStatus | 'ALL';
  keyword: string;
  sort: 'updated_at' | 'created_at' | 'topic';
  order: 'asc' | 'desc';
}

interface Props {
  value: TaskFilterState;
  onChange: (next: TaskFilterState) => void;
}

const STATUS_OPTIONS = [
  { value: 'ALL', label: '全部' },
  ...STATUS_FILTER_ORDER.map((s) => ({ value: s, label: STATUS_LABEL[s] })),
];

const SORT_COMBINED_OPTIONS: { value: string; label: string }[] = [
  { value: 'updated_at:desc', label: '最近更新 ↓' },
  { value: 'updated_at:asc', label: '最近更新 ↑' },
  { value: 'created_at:desc', label: '创建时间 ↓' },
  { value: 'created_at:asc', label: '创建时间 ↑' },
  { value: 'topic:asc', label: '主题 A→Z' },
  { value: 'topic:desc', label: '主题 Z→A' },
];

/** Controlled filter row: status chips + keyword search + sort select (T101).
 *  Deliberately NOT bound to ``useTasks`` — the parent decides when + how to
 *  run the query (debounce, page reset, etc.). */
export function TaskFilters({ value, onChange }: Props) {
  return (
    <Space size={12} wrap>
      <Segmented
        value={value.status}
        onChange={(next) => onChange({ ...value, status: next as TaskStatus | 'ALL' })}
        options={STATUS_OPTIONS}
      />
      <Input.Search
        placeholder="搜索主题"
        allowClear
        value={value.keyword}
        onChange={(e) => onChange({ ...value, keyword: e.target.value })}
        style={{ width: 280 }}
      />
      <Select
        value={`${value.sort}:${value.order}`}
        onChange={(combined) => {
          const [sort, order] = combined.split(':') as [
            TaskFilterState['sort'],
            TaskFilterState['order'],
          ];
          onChange({ ...value, sort, order });
        }}
        options={SORT_COMBINED_OPTIONS}
        style={{ width: 160 }}
      />
    </Space>
  );
}
