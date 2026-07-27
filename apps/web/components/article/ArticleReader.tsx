'use client';

import { Skeleton, Typography } from 'antd';

import { useParagraphs } from '../../lib/api/hooks';
import type { ParagraphDto } from '../../types';
import type { ThemeValue } from './ThemeSwitcher';
import { TiptapEditor } from './TiptapEditor';

const { Paragraph } = Typography;

interface Props {
  versionId: string;
  /** Cherry 主主题，由 TaskDetailView 持有。透传给 TiptapEditor。 */
  theme?: ThemeValue;
}

/** Article body reader — delegates to ``TiptapEditor`` for the markdown
 *  render. Per-paragraph citation chip click flow (US5 / T123) was
 *  removed in phase 2 alongside the backend citation tables; the reader
 *  now renders paragraphs only. */
export function ArticleReader({ versionId, theme }: Props) {
  const paragraphs = useParagraphs(versionId);
  if (paragraphs.isLoading) return <Skeleton active paragraph={{ rows: 8 }} />;
  // apiGet unwraps the {data: ParagraphDto[]} envelope, so ``paragraphs.data``
  // is already the array — read it directly instead of double-derefing.
  const list: ParagraphDto[] = paragraphs.data ?? [];
  if (list.length === 0) {
    return <Paragraph type="secondary">该版本暂无可显示正文段落。</Paragraph>;
  }
  return <TiptapEditor versionId={versionId} theme={theme} />;
}