'use client';

/**
 * Cherry Markdown 主题切换器（antd Select，受控）。
 *
 * Cherry 自带 8 个内置主题（`dist/cherry-markdown.engine.core.esm.js` 里
 * 默认 `themeList`），运行时通过 `cherry.setTheme(<className>)` 切换
 * （`dist/types/Cherry.d.ts:925`）。这里把这 8 个主题固化成本组件的
 * 选项，下发给上层。
 *
 * 状态模型：
 * - **受控**：`value` / `onChange` 由父组件（TaskDetailView）持有，本
 *   组件只是 UI + 把每次变化写到 localStorage。
 * - 持久化 key：`craftink.article.theme`。显式存字符串（含
 *   `'default'`），便于排查。非法值兜底回 `'default'`。
 *
 * SSR / hydration：
 * 父组件初始 `theme = 'default'`，客户端 mount 后通过 `useEffect`
 * 一次性从 localStorage 同步过来 → Select 值会"跳"一下，但不会触发
 * hydration warning（服务端/客户端首屏渲染都是 `'default'`）。
 */
import { Select } from 'antd';
import { useEffect } from 'react';

const STORAGE_KEY = 'craftink.article.theme';

export const THEMES = [
  { value: 'default', label: '默认' },
  { value: 'dark', label: '暗黑' },
  { value: 'gray', label: '沉稳' },
  { value: 'abyss', label: '深海' },
  { value: 'green', label: '清新' },
  { value: 'red', label: '热情' },
  { value: 'violet', label: '淡雅' },
  { value: 'blue', label: '清幽' },
] as const;

export type ThemeValue = (typeof THEMES)[number]['value'];

/** 从 localStorage 读主题，非法值兜底回 `'default'`。仅客户端可用。 */
export function loadStoredTheme(): ThemeValue {
  const raw = window.localStorage.getItem(STORAGE_KEY);
  return THEMES.some((t) => t.value === raw) ? (raw as ThemeValue) : 'default';
}

export interface ThemeSwitcherProps {
  value: ThemeValue;
  onChange: (v: ThemeValue) => void;
}

export function ThemeSwitcher({ value, onChange }: ThemeSwitcherProps) {
  // 副作用：每次 value 变化都同步写回 localStorage。组件本身不持有
  // state —— 全权交给父组件，避免双源真相。
  useEffect(() => {
    window.localStorage.setItem(STORAGE_KEY, value);
  }, [value]);

  return (
    <Select<ThemeValue>
      size="small"
      value={value}
      onChange={onChange}
      options={[...THEMES]}
      style={{ width: 96 }}
      aria-label="Cherry 主题"
    />
  );
}

export default ThemeSwitcher;