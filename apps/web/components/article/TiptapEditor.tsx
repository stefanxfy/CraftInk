'use client';

/**
 * Interactive reader wrapper — US5 / T123.
 *
 * Renders paragraph bodies via **Cherry Markdown** (replaces the prior
 * `react-markdown` + `rehype-highlight` stack, which had no highlight.js CSS
 * theme and zero Mermaid support — code blocks rendered unstyled and
 * ```mermaid blocks showed as raw strings). Cherry's Full build ships code
 * syntax highlight + Mermaid diagram rendering + multiple themes + built-in
 * whitelist/DomPurify XSS guard out of the box.
 *
 * ## 单实例拼接（plan MVP 升级）
 *
 * MVP 是 per-paragraph：每段 `<section id="paragraph-<id>">` 外层包一个
 * Cherry 实例。anchor 由外层 `<section>` 承担，跟 Cherry 互不干扰。
 *
 * 现架构是单实例：把整篇文章 paragraphs 一次性交给 `CherryMarkdownViewer`，
 * 由它在 markdown value 里注入 `<a id="paragraph-<id>"></a>` 内联 anchor，
 * Cherry 再通过 `engine.global.htmlAttrWhiteList: 'id|data-paragraph-id'`
 * 把 `id` / `data-paragraph-id` 属性放行，让 anchor 穿过 DOMPurify 留到
 * 预览 DOM 上。这样段落可 scroll-to-id（如未来加 jump-to-paragraph），
 * 但运行时只有一个 Cherry 实例 + 一套 mermaid / code-block 渲染。
 *
 * Phase 2 cleanup: per-paragraph chunk citations (FR-011 paragraph↔chunk
 * linkage + CitationMark chips) were removed. Articles now only carry
 * article-level ``task.selected_material_ids`` so the per-paragraph
 * ``citations: []`` chips and the citation click-to-locate flow are gone.
 */
import { Skeleton, Typography } from 'antd';

import { useParagraphs } from '../../lib/api/hooks';
import type { ParagraphDto } from '../../types';
import { CherryMarkdownViewer } from './CherryMarkdownViewer';
import type { ThemeValue } from './ThemeSwitcher';

const { Paragraph } = Typography;

export interface TiptapEditorProps {
  versionId: string;
  /** Cherry 主主题。由 TaskDetailView 透传过来，未传走 'default'。 */
  theme?: ThemeValue;
}

export function TiptapEditor({ versionId, theme }: TiptapEditorProps) {
  const paragraphs = useParagraphs(versionId);

  if (paragraphs.isLoading) return <Skeleton active paragraph={{ rows: 8 }} />;

  // apiGet unwraps the {data: ParagraphDto[]} envelope, so ``paragraphs.data``
  // is already the array — read it directly instead of double-derefing.
  const list: ParagraphDto[] = paragraphs.data ?? [];

  if (list.length === 0) {
    return <Paragraph type="secondary">该版本暂无可显示正文段落。</Paragraph>;
  }

  return (
    <article style={{ lineHeight: 1.85, fontSize: 15 }}>
      <CherryMarkdownViewer paragraphs={list} theme={theme} />
    </article>
  );
}

export { TiptapEditor as ArticleReaderInteractive };
