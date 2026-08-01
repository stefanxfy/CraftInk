'use client';

/**
 * StyleVersionDiffModal — 版本对比(2026-07-29 reversal 扩展).
 *
 * 给定一个"基准版本"(点击「对比」的那一行)和用户在 Select 里选的"对比版本",
 * 渲染两份 ``description`` 的逐行 diff。
 *
 * 纯前端,不新增后端 endpoint:``useStyleVersions`` 已经把该风格全部版本的
 * ``description`` 拉到客户端,这里只做本地 diff。算法 + 配色刻意镜像
 * ``components/article/ArticleDiffView.tsx``(line-split + Set membership,
 * ink / jade / cinnabar token),两套 diff UI 保持视觉一致。
 *
 * Diff 粒度选择:风格描述是自由文本(常带 Markdown),按**行**对比比逐字
 * 更可读——一行通常表达一个维度(语气/节奏/结构/禁忌),行级 diff 直接对应
 * "哪几条要求变了"。逐字 diff 在长段落里会刷屏。
 *
 * 选择对比版本的方式:点列表里某行的「对比」打开本 Modal,Select 里
 * **排除基准版本本身**(对比自己无意义)。默认预选「最近一个非基准版本」
 * 让用户打开即见差异,不用再手动选。
 */
import { Empty, Modal, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';

import type { WritingStyleVersion } from '../../types';

const { Text, Paragraph } = Typography;

interface Props {
  open: boolean;
  onClose: () => void;
  /** 该风格全部版本(父组件已通过 useStyleVersions 拿到,直接透传避免重复请求)。 */
  versions: WritingStyleVersion[];
  /** 基准版本——点「对比」的那一行。null = Modal 未指定基准(理论上不会发生)。 */
  baseVersionId: string | null;
}

export type LineState = 'shared' | 'added' | 'removed' | 'empty';

export interface LineRow {
  text: string;
  state: LineState;
}

const SOURCE_LABELS: Record<WritingStyleVersion['source'], string> = {
  MANUAL: '手动',
  AI: 'AI 优化',
  EXTRACTED: '提取',
};

function labelFor(v: WritingStyleVersion): string {
  return `${v.version_label || '未命名版本'} · ${SOURCE_LABELS[v.source]} · ${new Date(
    v.created_at,
  ).toLocaleDateString()}`;
}

/** 逐行 diff:把两段文本按行拆开,用 Set membership 判断每行是否在对方出现。
 *  和 ArticleDiffView 同款朴素算法——足够可读,且不引入第三方 diff 库
 *  (项目刻意保持零 diff 依赖,见 ArticleDiffView 的设计注释)。 */
export function diffLines(base: string, other: string): { a: LineRow[]; b: LineRow[] } {
  const linesA = base.split('\n');
  const linesB = other.split('\n');
  const setA = new Set(linesA);
  const setB = new Set(linesB);

  // 对齐到等长(短的补空行),side-by-side 才不会错位。
  const maxLen = Math.max(linesA.length, linesB.length);
  const a: LineRow[] = [];
  const b: LineRow[] = [];
  for (let i = 0; i < maxLen; i++) {
    const la = linesA[i] ?? '';
    const lb = linesB[i] ?? '';
    a.push({
      text: la,
      state: la === '' && i >= linesA.length ? 'empty' : setB.has(la) ? 'shared' : 'removed',
    });
    b.push({
      text: lb,
      state: lb === '' && i >= linesB.length ? 'empty' : setA.has(lb) ? 'shared' : 'added',
    });
  }
  return { a, b };
}

export const STATE_STYLE: Record<LineState, React.CSSProperties> = {
  added: { background: 'rgba(91,138,114,0.10)', color: '#3D5F4E', fontWeight: 600 },
  removed: { background: 'rgba(181,55,44,0.08)', color: '#B5372C', fontWeight: 400 },
  shared: { background: 'transparent', color: '#8A8275', fontWeight: 400 },
  empty: { background: 'transparent', color: '#C4BCA9', fontWeight: 400 },
};

export function DiffColumn({ title, rows }: { title: string; rows: LineRow[] }) {
  return (
    <div>
      <Text type="secondary" style={{ fontSize: 12, marginBottom: 4, display: 'block' }}>
        {title}
      </Text>
      <div style={{ background: '#FBFAF6', border: '1px solid #E7E0CF', borderRadius: 2 }}>
        {rows.map((row, idx) => (
          <div
            key={idx}
            style={{
              ...STATE_STYLE[row.state],
              padding: '2px 8px',
              minHeight: 22,
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-word',
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              fontSize: 13,
            }}
          >
            {row.text || ' '}
          </div>
        ))}
      </div>
    </div>
  );
}

export function StyleVersionDiffModal({ open, onClose, versions, baseVersionId }: Props) {
  // 对比版本——默认预选"最近的非基准版本"。
  // 在 Modal 外提前算好默认值,Modal 打开时直接赋给 state,避免 setState in render。
  const defaultOther = useMemo(() => {
    const others = versions.filter((v) => v.id !== baseVersionId);
    // versions 来自后端 newest-first,第一个就是最近的。
    return others[0]?.id ?? null;
  }, [versions, baseVersionId]);
  // 初始化用 defaultOther 而非 null:用户首次打开对话框就有默认对比项,不需要手动选。
  // baseVersionId 变化(用户点了不同行的对比)时,通过下面的 effect 重置回默认。
  const [otherVersionId, setOtherVersionId] = useState<string | null>(defaultOther);
  // Effect 而非 useMemo 副作用——useMemo 不能调 setState,React 严格模式下会重复触发。
  useEffect(() => {
    setOtherVersionId(defaultOther);
  }, [defaultOther]);

  const baseVersion = versions.find((v) => v.id === baseVersionId) ?? null;
  const otherVersion = versions.find((v) => v.id === otherVersionId) ?? null;

  const diff = useMemo(() => {
    if (!baseVersion || !otherVersion) return null;
    return diffLines(baseVersion.description ?? '', otherVersion.description ?? '');
  }, [baseVersion, otherVersion]);

  // Select 选项:排除基准版本自己。
  const selectOptions = versions
    .filter((v) => v.id !== baseVersionId)
    .map((v) => ({ value: v.id, label: labelFor(v) }));

  const identical =
    baseVersion && otherVersion && (baseVersion.description ?? '') === (otherVersion.description ?? '');

  return (
    <Modal
      title="版本对比"
      open={open}
      onCancel={onClose}
      footer={null}
      width={900}
      destroyOnHidden
    >
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Space wrap>
          <Space size={4}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              基准:
            </Text>
            <Tag color="blue">{baseVersion ? labelFor(baseVersion) : '—'}</Tag>
          </Space>
          <Space size={4}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              对比:
            </Text>
            <Select
              size="small"
              style={{ width: 260 }}
              value={otherVersionId}
              onChange={setOtherVersionId}
              options={selectOptions}
              placeholder="选择对比版本"
            />
          </Space>
        </Space>

        {!baseVersion || !otherVersion ? (
          <Paragraph type="secondary">请选择一个对比版本。</Paragraph>
        ) : selectOptions.length === 0 ? (
          <Empty description="该风格只有一个版本,无法对比" />
        ) : identical ? (
          <Paragraph type="secondary">两个版本的描述完全一致,没有差异。</Paragraph>
        ) : diff ? (
          <>
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: '1fr 1fr',
                gap: 12,
              }}
            >
              <DiffColumn title="基准版本" rows={diff.a} />
              <DiffColumn title="对比版本(新增为绿,删除为红)" rows={diff.b} />
            </div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              绿色 = 对比版本新增 / 基准版本没有;红色 = 基准版本独有 / 对比版本已删除;灰色 = 两版相同。
              按行对比,适合查看「哪几条风格要求变了」。
            </Text>
          </>
        ) : null}
      </Space>
    </Modal>
  );
}
