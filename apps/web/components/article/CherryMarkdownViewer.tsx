'use client';

/**
 * Cherry Markdown 只读渲染器（React 封装，整篇文章单实例）。
 *
 * 替换原本的 `react-markdown` + `rehype-highlight`（无 CSS theme、零
 * Mermaid）。Cherry Markdown（腾讯开源，Apache-2.0）的 Full 产物**内置**
 * 代码语法高亮 + Mermaid 图渲染 + 多主题 + 白名单/DomPurify 防 XSS，
 * 一次性补齐 CraftInk 文章阅读器的两个渲染缺口。
 *
 * ## 架构：单实例拼接（plan MVP 升级）
 *
 * MVP 是 per-paragraph：每段一个 Cherry 实例，anchor 由外层
 * `<section id="paragraph-<id>">` 承担。代价是 N 段 → N 次动态
 * import + N 个 Cherry 初始化 + N 套 mermaid / code-block 自渲染，
 * 大文章下首屏和运行期内存都偏重。
 *
 * 现架构是单实例：传入 `paragraphs[]`，内部拼成一段 markdown，每个
 * 段首注入 `<a id="paragraph-<id>" data-paragraph-id="<id>"></a>` 作
 * anchor（用 `\n\n` 与正文隔开），再交给**唯一** Cherry 实例渲染。
 *
 * ## Anchor 保留机制（DOMPurify 关键约束）
 *
 * Cherry 的 sanitizer 是 DOMPurify。默认 `engine.global.htmlAttrWhiteList`
 * 为 `""`，会把 `id` / `data-paragraph-id` 全 strip 掉 —— 即使
 * `<a>` 标签本身能进 DOM。本组件在 Cherry 配置里显式加
 * `engine.global.htmlAttrWhiteList: 'id|data-paragraph-id'` 把这两个
 * 属性放行，anchor 才不会被剥。
 *
 * ## SSR 安全
 *
 * Cherry 是 vanilla JS、依赖 DOM。本组件把 Cherry 运行时放在 `useEffect`
 * 内**动态 import**（SSR 不执行 useEffect → 不访问 window）；CSS 是纯
 * 样式，静态 import 不会触发运行时。这样 TiptapEditor 可以直接静态
 * import 本组件，而无需 `next/dynamic({ ssr: false })` 包裹。
 *
 * ## `editor.defaultModel: 'previewOnly'` + `toolbars.showToolbar: false`
 *
 * 让 Cherry 只渲染预览、不带编辑工具栏，贴合只读阅读场景。
 */
import type Cherry from 'cherry-markdown';
// Cherry 渲染样式：容器/编辑器外壳 + markdown 内容（标题/代码块/表格/图）。
// 纯 CSS，静态 import 不触发 cherry-markdown 运行时。
import 'cherry-markdown/dist/cherry-markdown.markdown.min.css';
import 'cherry-markdown/dist/cherry-markdown.min.css';
import { useEffect, useMemo, useRef } from 'react';
import { injectHeadingAnchors } from '../../lib/article/headings';
import { THEMES, type ThemeValue } from './ThemeSwitcher';

/**
 * CherryMarkdownViewer 输入的最少 paragraph 字段。生产里就是
 * `ParagraphDto`（见 `apps/web/types`），但本组件刻意只声明需要的两
 * 个字段，避免循环依赖并方便单测 / Storybook 直接构造 fixture。
 */
export interface ViewerParagraph {
  paragraph_id: string;
  content_md: string;
}

export interface CherryMarkdownViewerProps {
  /** 整篇文章段落（按渲染顺序）。空数组 → 渲染空容器。 */
  paragraphs: ViewerParagraph[];
  /**
   * Cherry 主主题（对应 `themeSettings.themeList` 的 className）。
   * 见 `apps/web/components/article/ThemeSwitcher.tsx` 的 `THEMES` 表。
   * 未传 → `'default'`。
   */
  theme?: ThemeValue;
}

/**
 * 把段落数组拼成单段 markdown，每段开头插 anchor 元素 + 空行。
 *
 * - 空数组回退 `''`
 * - 段间用 `\n\n` 分隔（Markdown 自然段间距）
 * - 段落 anchor 是 `<a id="..." data-paragraph-id="..."></a>`，被 Cherry
 *   sanitizer 视作 inline HTML；`id` / `data-paragraph-id` 通过
 *   Cherry config 里的 `htmlAttrWhiteList` 放行
 * - 标题 anchor 由 `injectHeadingAnchors` 注入到拼接后的 markdown 上：
 *   每个 h2/h3 标题前插 `<a id="heading-{slug}"></a>`，让 TOC 能
 *   `scrollIntoView` 跳到对应位置。slug 规则与 `TableOfContents` 共享。
 *
 * 注意：`id` 和 `data-paragraph-id` 直接来自 `paragraph_id` 字符串。
 * DOMPurify 也会过滤不安全的 attribute value，但 paragraph_id 来自
 * 后端 UUID，不会包含引号 / 尖括号，正常路径下安全。
 */
function joinParagraphs(paragraphs: ViewerParagraph[]): string {
  if (paragraphs.length === 0) return '';
  const joined = paragraphs
    .map(
      (p) =>
        `<a id="paragraph-${p.paragraph_id}" data-paragraph-id="${p.paragraph_id}"></a>\n\n${p.content_md}`,
    )
    .join('\n\n');
  return ensureFenceBlankLine(injectHeadingAnchors(joined).markdown);
}

/**
 * 给 fenced code block 围栏前补空行（Cherry 兼容兜底）。
 *
 * Cherry 的 markdown 引擎对 fenced code block 比 CommonMark 严格：``` / ~~~
 * 围栏行**前面必须有空行**才会被识别成代码块，否则当成普通文本 —— mermaid
 * 块就会原样显示成 `graph TD …` 源码（"mermaid 不渲染"的根因）。LLM 逐段
 * 生成的 content_md 里围栏常紧贴标题或正文（无空行），这里在拼接后兜底给
 * 每个「开头围栏」前补一个空行。
 *
 * 只补开头围栏前；用 fence 状态机跟踪是否已在代码块内，避免给围栏内部的
 * ``` 行误补空行。闭合围栏后紧跟表格/正文的情况由 Cherry 自行处理（实测
 * 不影响识别），故不在此处理。
 */
function ensureFenceBlankLine(md: string): string {
  const lines = md.split('\n');
  const out: string[] = [];
  let inFence = false;
  let fenceChar = '';
  for (const line of lines) {
    const fenceMatch = /^(`{3,}|~{3,})/.exec(line.trimStart());
    if (fenceMatch) {
      const ch = fenceMatch[1][0];
      if (!inFence) {
        // 开头围栏：前一行非空 → 插一个空行隔开
        const last = out.length ? out[out.length - 1] : undefined;
        if (last !== undefined && last.trim() !== '') {
          out.push('');
        }
        inFence = true;
        fenceChar = ch;
      } else if (ch === fenceChar) {
        // 闭合围栏（同种标记）
        inFence = false;
        fenceChar = '';
      }
    }
    out.push(line);
  }
  return out.join('\n');
}

export function CherryMarkdownViewer({ paragraphs, theme = 'default' }: CherryMarkdownViewerProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const cherryRef = useRef<Cherry | null>(null);
  // joinedRef 解决动态 import 的初始化竞态：Cherry 异步 import 完成时，
  // 用最新的 joined markdown（而非 mount 那一刻的）初始化，避免 import
  // 期间内容已变更却被旧值覆盖。后续 paragraphs 变化时也靠 setValue
  // 同步给已创建的 Cherry 实例，而不是重建实例。
  const joined = useMemo(() => joinParagraphs(paragraphs), [paragraphs]);
  const joinedRef = useRef(joined);
  joinedRef.current = joined;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    let active = true;
    void import('cherry-markdown').then((mod) => {
      if (!active) return;
      const CherryCtor = mod.default;
      cherryRef.current = new CherryCtor({
        el,
        value: joinedRef.current,
        editor: { defaultModel: 'previewOnly' },
        toolbars: { showToolbar: false },
        // 放行 inline anchor 的 id / data-paragraph-id，否则 DOMPurify
        // 会把这两个属性 strip 掉。`<a>` 标签本身已在 DOMPurify 默认
        // tag 白名单里，无需 htmlWhiteList。
        engine: { global: { htmlAttrWhiteList: 'id|data-paragraph-id' } },
        // 主主题：对应 THEMES 里的 className。Cherry 默认 className
        // 即 'default'；切到 'dark' 时整片预览切深色配色。
        //
        // `themeSettings` 类型上要求 `themeList` / `codeBlockTheme` /
        // `inlineCodeTheme` 必填，但 Cherry 内部都有 defaults。直接把
        // 我们同步过来的 THEMES 当 themeList 喂进去（className 完全
        // 对应 Cherry 内置 8 主题），其余两个字段填 Cherry 默认值。
        themeSettings: {
          themeList: THEMES.map((t) => ({ className: t.value, label: t.label })),
          mainTheme: theme,
          codeBlockTheme: 'default',
          inlineCodeTheme: 'red',
        },
      });
    });
    return () => {
      active = false;
      cherryRef.current?.destroy();
      cherryRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 故意只 mount 一次：theme 变更走下方独立 setTheme effect，避免重建 Cherry 实例/丢滚动位置
  }, []);

  // 后续 paragraphs 变化（如切换版本 / 段落重排 / 实时编辑回流）同步给
  // 已创建的 Cherry 实例。joined 由 useMemo 派生，引用稳定，不会触发
  // 不必要的 re-render。
  useEffect(() => {
    cherryRef.current?.setValue(joined);
  }, [joined]);

  // 主题切换：依赖 theme 走 `setTheme`，不动 Cherry 实例本身（不动
  // value、不重建 DOM、不丢滚动位置）。Cherry 实例化时拿到的 theme
  // 是 mount 那一刻的；后续父组件改 theme 走这里同步。
  useEffect(() => {
    cherryRef.current?.setTheme(theme);
  }, [theme]);

  return <div ref={containerRef} className="cherry-markdown-viewer" />;
}

export default CherryMarkdownViewer;
