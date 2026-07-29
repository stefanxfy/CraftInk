'use client';

/**
 * 文章目录（TOC）—— 显示二级 + 三级标题，点击跳转到对应位置。
 *
 * 设计：
 * - 输入与 CherryMarkdownViewer 同一份 `paragraphs[]`，调用 `headings.ts`
 *   里的 `extractHeadings` 解析 h2/h3 —— 同一份 slug 规则保证链接
 *   锚点与 Cherry 渲染后的 `<a id="heading-{slug}"></a>` 一一对应。
 * - 滚动激活（scroll-spy）：用 IntersectionObserver 追踪当前可见的
 *   标题，匹配 slug 后高亮对应 TOC 项。`rootMargin` 顶部留 0 / 底部
 *   -70% —— 标题滚到视口上 1/3 区域时算"当前章节"。
 * - 点击行为：preventDefault + `scrollIntoView({ behavior: 'smooth' })`
 *   + replaceState 写 URL hash（不触发路由跳转），便于复制深链接。
 * - 无标题时（短文 / 纯段落）整个组件不渲染，避免空 TOC 看着突兀。
 * - sticky 定位：跟随正文滚动常驻右侧，避免长文章里目录滑出视口。
 */

import { useEffect, useMemo, useState } from 'react';

import { useParagraphs } from '../../lib/api/hooks';
import { extractHeadings, type Heading } from '../../lib/article/headings';
import type { ParagraphDto } from '../../types';
import type { ThemeValue } from './ThemeSwitcher';

interface TableOfContentsProps {
  versionId: string;
  /** Cherry 主题。非 'default' 时 TOC 同步切到深色配色，避免浅色背景
   *  浮在深色预览区旁边看着突兀。 */
  theme?: ThemeValue;
}

interface ScrollSpyHandle {
  disconnect: () => void;
}

export function TableOfContents({ versionId, theme = 'default' }: TableOfContentsProps) {
  const paragraphs = useParagraphs(versionId);

  // 用同一个 joinParagraphs 拼接规则 + 同样的 extractHeadings 解析标题；
  // 不过这里只关心 headings 列表（不需要 anchor 注入），所以直接复用
  // headings.ts 里 `extractHeadings`，把整篇 markdown 拼出来再解析。
  // 直接读 `paragraphs.data` 而不是建局部 `list` 变量，避免每次
  // render 重新分配数组身份触发 exhaustive-deps 警告。
  const headings = useMemo<Heading[]>(() => {
    const list: ParagraphDto[] = paragraphs.data ?? [];
    if (list.length === 0) return [];
    const joined = list
      .map((p) => p.content_md)
      .join('\n\n');
    return extractHeadings(joined);
  }, [paragraphs.data]);

  /** 非默认主题（Cherry 的 7 个深色主题）下 TOC 切深色配色。 */
  const isDarkTheme = theme !== 'default';

  const [activeSlug, setActiveSlug] = useState<string | null>(
    headings[0]?.slug ?? null,
  );

  // 标题变化时重置 active 到第一项，避免旧 slug 残留高亮。
  useEffect(() => {
    setActiveSlug(headings[0]?.slug ?? null);
  }, [headings]);

  // Scroll-spy：用 IntersectionObserver 追踪当前在视口上方的标题。
  // 短文章 / 标题数 0 → 跳过 observer 安装。
  useEffect(() => {
    if (headings.length === 0) return;
    const elements: { slug: string; el: HTMLElement }[] = [];
    for (const h of headings) {
      const el = document.getElementById(`heading-${h.slug}`);
      if (el) elements.push({ slug: h.slug, el });
    }
    if (elements.length === 0) return;

    // 维护一个"当前哪些 heading 在视口上"集合 —— 单条
    // IntersectionObserver 回调一次可能只给一个 entry，自己合并
    // 状态后挑最靠上可见的那个作为 active。
    const visible = new Set<string>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const slug = (entry.target as HTMLElement).id.replace(/^heading-/, '');
          if (entry.isIntersecting) visible.add(slug);
          else visible.delete(slug);
        }
        if (visible.size === 0) return;
        // 选 headings 顺序里最靠前且当前可见的 slug —— 对于"已经
        // 滚到文章末尾"的情况，可见集合的最后一个反而是真实章节。
        // 用 boundingClientRect.top 最小（即最接近视口顶部又 < 0 时
        // 仍可见）的元素做 fallback。
        let chosen: string | null = null;
        let topMost = Number.POSITIVE_INFINITY;
        for (const { slug, el } of elements) {
          if (!visible.has(slug)) continue;
          const top = el.getBoundingClientRect().top;
          if (top < topMost) {
            topMost = top;
            chosen = slug;
          }
        }
        if (chosen) setActiveSlug(chosen);
      },
      { rootMargin: '0px 0px -60% 0px', threshold: [0, 1] },
    );

    elements.forEach(({ el }) => observer.observe(el));
    const handle: ScrollSpyHandle = { disconnect: () => observer.disconnect() };
    return () => handle.disconnect();
  }, [headings]);

  if (headings.length === 0) return null;

  const handleClick = (e: React.MouseEvent<HTMLAnchorElement>, slug: string) => {
    e.preventDefault();
    const el = document.getElementById(`heading-${slug}`);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    setActiveSlug(slug);
    // 写 URL hash 让链接可分享，但不触发 Next.js 路由跳转。
    if (typeof window !== 'undefined') {
      window.history.replaceState(null, '', `#heading-${slug}`);
    }
  };

  return (
    <nav
      className={[
        'article-toc',
        isDarkTheme ? 'article-toc--dark' : '',
      ]
        .filter(Boolean)
        .join(' ')}
      aria-label="文章目录"
    >
      <div className="article-toc__title">目录</div>
      <ul className="article-toc__list">
        {headings.map((h) => {
          const isActive = activeSlug === h.slug;
          return (
            <li
              key={h.slug}
              className={[
                'article-toc__item',
                `article-toc__item--level-${h.level}`,
                isActive ? 'article-toc__item--active' : '',
              ]
                .filter(Boolean)
                .join(' ')}
            >
              <a
                href={`#heading-${h.slug}`}
                onClick={(e) => handleClick(e, h.slug)}
                className="article-toc__link"
              >
                {h.text}
              </a>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
