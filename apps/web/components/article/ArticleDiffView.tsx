'use client';

/**
 * ArticleDiffView — US5 / T126.
 *
 * Side-by-side diff of two article versions of the same task. Composed
 * client-side from ``/article-versions/{id}/paragraphs`` rather than a
 * dedicated diff endpoint (the backend does not expose one today).
 *
 * Algorithm: line-split + Set membership, mirroring
 * ``components/style/StyleDiffView.tsx``. We deliberately inline the
 * helpers here instead of lifting them — keeping the two diff UIs
 * independent avoids a regression in either during refactors.
 *
 * Alignment strategy: paragraphs are matched by their content-stable
 * ``paragraph_id`` so the same paragraph across two versions lines up
 * in the same row. Added (no match in A) and removed (no match in B)
 * paragraphs get ghost rows. The visual palette reuses
 * StyleDiffView's ink / jade / cinnabar tokens.
 */
import { Empty, Select, Skeleton, Space, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';

import { useArticleDiff } from '../../lib/api/hooks';
import type { ParagraphDto } from '../../types';

const { Text, Paragraph } = Typography;

interface VersionOption {
  value: string;
  label: string;
}

export interface ArticleDiffViewProps {
  /** The full list of version options the reviewer can pick from. The
   *  parent ``TaskDetailView`` is responsible for fetching them — the
   *  diff view itself stays narrowly focused on diffing. */
  versions: VersionOption[];
  /** Initial versions to compare. Optional — the user can pick from the
   *  dropdowns if omitted. */
  defaultVersionA?: string;
  defaultVersionB?: string;
}

interface DiffRow {
  text: string;
  state: 'shared' | 'added' | 'removed' | 'empty';
}

interface AlignedRow {
  paragraphId: string | null;
  a: ParagraphDto | null;
  b: ParagraphDto | null;
}

export function ArticleDiffView({
  versions,
  defaultVersionA,
  defaultVersionB,
}: ArticleDiffViewProps) {
  const [a, setA] = useState<string | null>(defaultVersionA ?? null);
  const [b, setB] = useState<string | null>(defaultVersionB ?? null);

  const diff = useArticleDiff(a, b);

  const alignedRows = useMemo(
    () => (diff.data ? align(diff.data.paragraphsA, diff.data.paragraphsB) : []),
    [diff.data],
  );

  const sharedLines = useMemo(() => {
    const setA = new Set<string>();
    for (const p of diff.data?.paragraphsA ?? []) {
      for (const line of (p.content_md ?? '').split('\n')) setA.add(line);
    }
    const setB = new Set<string>();
    for (const p of diff.data?.paragraphsB ?? []) {
      for (const line of (p.content_md ?? '').split('\n')) setB.add(line);
    }
    return { setA, setB };
  }, [diff.data]);

  if (versions.length < 2) {
    return <Empty description="尚无足够版本可对比" />;
  }

  return (
    <div>
      <Space wrap style={{ marginBottom: 12 }}>
        <Space size={4}>
          <Text type="secondary" style={{ fontSize: 12 }}>版本 A:</Text>
          <Select
            size="small"
            style={{ width: 200 }}
            value={a}
            onChange={setA}
            options={versions}
            placeholder="选择版本 A"
          />
        </Space>
        <Space size={4}>
          <Text type="secondary" style={{ fontSize: 12 }}>版本 B:</Text>
          <Select
            size="small"
            style={{ width: 200 }}
            value={b}
            onChange={setB}
            options={versions}
            placeholder="选择版本 B"
          />
        </Space>
        {diff.data ? (
          <Tag color="blue">
            A: {diff.data.paragraphsA.length} 段 / B: {diff.data.paragraphsB.length} 段
          </Tag>
        ) : null}
      </Space>

      {!a || !b ? (
        <Paragraph type="secondary">请选择两个版本进行对比。</Paragraph>
      ) : a === b ? (
        <Paragraph type="secondary">请选择不同的版本。</Paragraph>
      ) : diff.isLoading ? (
        <Skeleton active paragraph={{ rows: 6 }} />
      ) : alignedRows.length === 0 ? (
        <Empty description="两个版本均无段落可对比" />
      ) : (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: '1fr 1fr',
            gap: 12,
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
            fontSize: 13,
          }}
        >
          <DiffColumn
            title={`版本 A · ${labelFor(versions, a)}`}
            rows={alignedRows.map((r) => ({
              text: r.a?.content_md ?? '',
              state: !r.a
                ? 'empty'
                : r.b
                  ? sharedLines.setB.has(contentOf(r.a))
                    ? 'shared'
                    : 'removed'
                  : 'removed',
            }))}
          />
          <DiffColumn
            title={`版本 B · ${labelFor(versions, b)}`}
            rows={alignedRows.map((r) => ({
              text: r.b?.content_md ?? '',
              state: !r.b
                ? 'empty'
                : r.a
                  ? sharedLines.setA.has(contentOf(r.b))
                    ? 'shared'
                    : 'added'
                  : 'added',
            }))}
          />
        </div>
      )}
    </div>
  );
}

function labelFor(versions: VersionOption[], value: string | null): string {
  if (!value) return '-';
  return versions.find((v) => v.value === value)?.label ?? value;
}

function contentOf(p: ParagraphDto): string {
  return p.content_md ?? '';
}

function align(a: ParagraphDto[], b: ParagraphDto[]): AlignedRow[] {
  // Index B by paragraph_id so we can locate the matching paragraph in A
  // for each B entry. Paragraphs missing from one side become ghost rows.
  const aById = new Map<string, ParagraphDto>();
  for (const p of a) aById.set(p.paragraph_id, p);
  const bById = new Map<string, ParagraphDto>();
  for (const p of b) bById.set(p.paragraph_id, p);

  const seen = new Set<string>();
  const rows: AlignedRow[] = [];

  // Walk A first (so order roughly matches the older version).
  for (const pa of a) {
    if (seen.has(pa.paragraph_id)) continue;
    seen.add(pa.paragraph_id);
    const pb = bById.get(pa.paragraph_id) ?? null;
    rows.push({ paragraphId: pa.paragraph_id, a: pa, b: pb });
  }
  // Then any B entries that didn't appear in A (genuinely new paragraphs).
  for (const pb of b) {
    if (seen.has(pb.paragraph_id)) continue;
    seen.add(pb.paragraph_id);
    rows.push({ paragraphId: pb.paragraph_id, a: null, b: pb });
  }
  return rows;
}

function DiffColumn({ title, rows }: { title: string; rows: DiffRow[] }) {
  const styleFor = (state: DiffRow['state']) => {
    switch (state) {
      case 'added':
        return { background: 'rgba(91,138,114,0.10)', color: '#3D5F4E', fontWeight: 600 };
      case 'removed':
        return { background: 'rgba(181,55,44,0.08)', color: '#B5372C', fontWeight: 400 };
      case 'shared':
        return { background: 'transparent', color: '#8A8275', fontWeight: 400 };
      default:
        return { background: 'transparent', color: '#C4BCA9', fontWeight: 400 };
    }
  };

  return (
    <div>
      <Text type="secondary" style={{ fontSize: 12, marginBottom: 4, display: 'block' }}>
        {title}
      </Text>
      <div style={{ background: '#FBFAF6', border: '1px solid #E7E0CF', borderRadius: 2 }}>
        {rows.map((row, idx) => {
          const s = styleFor(row.state);
          return (
            <div
              key={idx}
              style={{
                ...s,
                padding: '2px 8px',
                minHeight: 22,
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
              }}
            >
              {row.text || ' '}
            </div>
          );
        })}
      </div>
    </div>
  );
}
