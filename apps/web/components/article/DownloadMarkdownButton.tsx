'use client';

/**
 * 下载最新正文为 Markdown 文件（antd Button，size="small"）。
 *
 * 放在「最新正文」卡片 `extra` 里，跟 `ThemeSwitcher` 并排。点击把当前
 * 版本的所有段落 `content_md` 用 `\n\n` 拼成一份纯 markdown，作为
 * `<topic>.md` 触发浏览器下载。
 *
 * ## 数据来源
 *
 * 直接复用 `useParagraphs(versionId)`。`ArticleReader` → `TiptapEditor`
 * 已经在调同一个 hook，React Query 按 `KEYS.paragraphs(versionId)` 去重，
 * 所以这里不会多打一次网络请求，命中的是已缓存的数据。
 *
 * ## 与 CherryMarkdownViewer.joinParagraphs 的区别
 *
 * Cherry 那边给每段段首注入 `<a id="paragraph-<id>">` anchor 用于页面内
 * 滚动定位，那是**渲染期**的需要。导出成 .md 文件要的是干净正文，不
 * 该带这些 inline HTML anchor，所以这里只拼 `content_md` 本身。
 *
 * 段落顺序按 `ordinal` 升序兜底排序（后端路由本就按 ordinal 返回，这里
 * 防御性地再排一次，保证导出顺序稳定）。
 */
import { DownloadOutlined } from '@ant-design/icons';
import { Button, message } from 'antd';
import { useMemo } from 'react';

import { useParagraphs } from '../../lib/api/hooks';

export interface DownloadMarkdownButtonProps {
  versionId: string;
  /** 用作文件名（会做安全清洗）。一般是 task.topic。 */
  topic?: string;
}

/** 把任意字符串清洗成跨平台安全的文件名片段（去掉 `/ \ : * ? " < > |`）。 */
function sanitizeFileName(name: string): string {
  const trimmed = name.trim();
  const safe = trimmed.replace(/[\\/:*?"<>|]/g, '-').replace(/\s+/g, ' ').trim();
  return safe.length > 0 ? safe : '正文';
}

export function DownloadMarkdownButton({ versionId, topic }: DownloadMarkdownButtonProps) {
  const paragraphs = useParagraphs(versionId);

  // 预先拼好 markdown + 文件名 + 是否为空，依赖 React Query 给的稳定 data
  // 引用（`paragraphs.data`），不要把 `?? []` 兜底放在 useMemo 外面 ——
  // 否则每次渲染都是新数组引用，useMemo 每次都重算。
  const { md, fileName, empty } = useMemo(() => {
    const list = paragraphs.data ?? [];
    const sorted = [...list].sort((a, b) => a.ordinal - b.ordinal);
    return {
      md: sorted.map((p) => p.content_md).join('\n\n'),
      fileName: `${sanitizeFileName(topic ?? '正文')}.md`,
      empty: sorted.length === 0 || sorted.every((p) => p.content_md.trim() === ''),
    };
  }, [paragraphs.data, topic]);

  const handleDownload = () => {
    if (empty) {
      void message.warning('当前版本没有可导出的正文。');
      return;
    }
    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = fileName;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  return (
    <Button
      size="small"
      icon={<DownloadOutlined />}
      onClick={handleDownload}
      loading={paragraphs.isLoading}
      disabled={empty && !paragraphs.isLoading}
      aria-label="下载 Markdown"
    >
      下载 .md
    </Button>
  );
}

export default DownloadMarkdownButton;
