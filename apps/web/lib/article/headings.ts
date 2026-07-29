/**
 * Markdown 标题提取 & 锚点注入 —— 文章目录（TOC）共用工具。
 *
 * 设计要点
 * --------
 * 1. 只关心 h2/h3（CraftInk 文章正文里的二级 + 三级标题，对应读者
 *    真正关心的章节粒度；h1 是文章标题，h4+ 太碎不进 TOC）。
 * 2. 标题 → slug 的规则要 deterministic —— 同一篇文章重复解析得到
 *    同一组 slug，CherryMarkdownViewer 注入的 anchor id 和 TOC 的
 *    链接锚点必须用同一份规则生成，所以两者共享本文件。
 * 3. slug 同时保留中英文字符（中文按连续字符保留）。空白 / 标点
 *    折叠为 `-`，首尾 `-` 修剪。
 * 4. 同名标题自动追加 `-1` `-2` 后缀，避免 id 碰撞。
 * 5. 不解析代码块 / 引用块里的 `#` 行 —— MVP 简化：依赖段落内容
 *    制造时不会在非标题行出现孤立 `#`。后续要加严解析再说。
 */

export interface Heading {
  level: 2 | 3;
  text: string;
  slug: string;
}

/** 仅匹配 h2/h3：行首 `##` 或 `###` + 空格 + 文字 + 可选尾部 `##` (setext 兼容)。 */
const HEADING_REGEX = /^(#{2,3})\s+(.+?)(?:\s+#+)?\s*$/;

/** 文本 → 锚点 slug。中文按连续字符保留，英文/数字走单词字符，其余折叠 `-`。 */
export function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\w一-龥]+/g, '-')
    .replace(/^-+|-+$/g, '');
}

/**
 * 从 markdown 文本中提取 h2/h3 标题。返回顺序与文档顺序一致。
 * 同名标题自动追加 `-1` `-2` 后缀以避免 slug 碰撞。
 */
export function extractHeadings(markdown: string): Heading[] {
  const headings: Heading[] = [];
  const seenSlugs = new Map<string, number>();
  for (const line of markdown.split('\n')) {
    const match = HEADING_REGEX.exec(line);
    if (!match) continue;
    const level = match[1].length as 2 | 3;
    const text = match[2].trim();
    const baseSlug = slugify(text);
    if (!baseSlug) continue;
    const count = seenSlugs.get(baseSlug) ?? 0;
    seenSlugs.set(baseSlug, count + 1);
    const slug = count === 0 ? baseSlug : `${baseSlug}-${count}`;
    headings.push({ level, text, slug });
  }
  return headings;
}

/**
 * 在每个 h2/h3 标题前注入 `<a id="heading-{slug}"></a>` 锚点。
 * 锚点属性 `id` 已在 CherryMarkdownViewer 的 htmlAttrWhiteList
 * `'id|data-paragraph-id'` 里放行，能穿过 DOMPurify 留到预览 DOM。
 *
 * - slug 规则与 `extractHeadings` 严格一致 —— 两份代码使用同一份
 *   `slugify` + 同名去重 Map，调用方拿到唯一的 `headings` 列表。
 * - 锚点与标题行之间用 `\n` 分隔，跟 joinParagraphs 的段间 `\n\n`
 *   兼容：不会改变 Markdown 段落结构。
 */
export function injectHeadingAnchors(markdown: string): { markdown: string; headings: Heading[] } {
  const headings: Heading[] = [];
  const seenSlugs = new Map<string, number>();
  const out: string[] = [];
  for (const line of markdown.split('\n')) {
    const match = HEADING_REGEX.exec(line);
    if (!match) {
      out.push(line);
      continue;
    }
    const level = match[1].length as 2 | 3;
    const text = match[2].trim();
    const baseSlug = slugify(text);
    if (!baseSlug) {
      out.push(line);
      continue;
    }
    const count = seenSlugs.get(baseSlug) ?? 0;
    seenSlugs.set(baseSlug, count + 1);
    const slug = count === 0 ? baseSlug : `${baseSlug}-${count}`;
    headings.push({ level, text, slug });
    out.push(`<a id="heading-${slug}"></a>`);
    out.push(line);
  }
  return { markdown: out.join('\n'), headings };
}
