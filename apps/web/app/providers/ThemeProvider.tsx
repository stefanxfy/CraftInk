'use client';

import { AntdRegistry } from '@ant-design/nextjs-registry';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import type { ReactNode } from 'react';

import { inkTheme } from '../../lib/theme/ink-theme';

/**
 * Root AntD providers — 「墨·工」 palette + paper/ink/cinnabar tokens.
 *
 * ``AntdRegistry`` is REQUIRED under the Next.js app router: antd v5 is
 * CSS-in-JS, so without it the component styles (``.ant-layout{display:flex}``,
 * ``.ant-space{display:inline-flex}``, etc.) are never injected during SSR.
 * The browser then receives the markup with antd class names but zero layout
 * CSS, so every component collapses to default block flow — Sider/Content
 * stack vertically, Space items lose inline-flex, and CJK text ends up
 * one-glyph-per-line. AntdRegistry wires the SSR style extractor so the
 * ``<style>`` tags are present in the first paint.
 *
 * ``locale=zhCN`` makes every default validation message render in
 * Simplified Chinese (e.g. "请输入 LLM 服务商" instead of antd's English
 * fallback "Please enter LLM 服务商"). Without it, users on the task-create
 * form saw an English/Chinese hybrid that read like a broken translation.
 */
export function AppThemeProvider({ children }: { children: ReactNode }) {
  return (
    <AntdRegistry>
      <ConfigProvider theme={inkTheme} locale={zhCN}>
        {children}
      </ConfigProvider>
    </AntdRegistry>
  );
}
