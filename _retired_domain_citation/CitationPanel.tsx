'use client';

/**
 * CitationPanel — US5 / T124.
 *
 * Side panel that shows the full provenance chain for the currently
 * selected paragraph: which material chunks / web sources it cites, and
 * the full body of each. Click flow:
 *
 *   1. Reviewer clicks a citation chip in the article reader (T123).
 *   2. TaskDetailView lifts the paragraph_id into its own state and
 *      passes it down as ``selectedParagraphId``.
 *   3. This panel resolves the matching citations from the pre-fetched
 *      ``useCitations(versionId)`` cache (no extra HTTP) and lazy-loads
 *      chunk / web_source detail via ``useMaterialChunk`` /
 *      ``useWebSource`` only for the row the reviewer is inspecting.
 *
 * Click-to-locate latency (SC-002 <1s): the chip click already scrolls
 * the article synchronously in TiptapEditor; the panel itself updates
 * from the React Query cache, which is in-memory and resolves on the
 * next paint. End-to-end under 1s on a normal connection.
 */
import { Empty, Skeleton, Tabs, Tag, Typography } from 'antd';
import { useMemo } from 'react';

import {
  useCitations,
  useMaterialChunk,
  useWebSource,
} from '../../lib/api/hooks';
import type { CitationDto } from '../../types';

const { Paragraph, Text } = Typography;

export interface CitationPanelProps {
  versionId: string;
  selectedParagraphId: string | null;
}

export function CitationPanel({ versionId, selectedParagraphId }: CitationPanelProps) {
  const citations = useCitations(versionId);

  const list: CitationDto[] = useMemo(
    () => citations.data ?? [],
    [citations.data],
  );

  const paragraphCitations = useMemo(
    () =>
      selectedParagraphId
        ? list.filter((c) => c.paragraph_id === selectedParagraphId)
        : [],
    [list, selectedParagraphId],
  );

  if (citations.isLoading) {
    return <Skeleton active paragraph={{ rows: 4 }} />;
  }

  if (!selectedParagraphId) {
    return <Empty description="请在正文中点击引用标记查看溯源详情" />;
  }

  if (paragraphCitations.length === 0) {
    return <Empty description="该段落暂无可溯源引用" />;
  }

  return (
    <div>
      <Paragraph type="secondary" style={{ marginBottom: 12 }}>
        段落引用 <Text strong>{paragraphCitations.length}</Text> 条
      </Paragraph>
      <Tabs
        defaultActiveKey="chunks"
        items={[
          {
            key: 'chunks',
            label: `素材 (${paragraphCitations.filter((c) => c.source_type === 'MATERIAL_CHUNK').length})`,
            children: <ChunkList citations={paragraphCitations} />,
          },
          {
            key: 'web',
            label: `网页 (${paragraphCitations.filter((c) => c.source_type === 'WEB_SOURCE').length})`,
            children: <WebSourceList citations={paragraphCitations} />,
          },
        ]}
      />
      <div style={{ marginTop: 12 }}>
        <Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 4 }}>
          引用速览
        </Paragraph>
        {paragraphCitations.map((c) => (
          <Tag
            key={c.id}
            color={c.source_type === 'MATERIAL_CHUNK' ? 'geekblue' : 'magenta'}
            style={{ marginBottom: 6 }}
          >
            {c.source_type === 'MATERIAL_CHUNK'
              ? `M-${c.material_chunk_id?.slice(0, 6) ?? '?'}`
              : `W-${c.web_source_id?.slice(0, 6) ?? '?'}`}
            {c.quote_text ? ` · ${c.quote_text.slice(0, 30)}${c.quote_text.length > 30 ? '...' : ''}` : ''}
          </Tag>
        ))}
      </div>
    </div>
  );
}

function ChunkList({ citations }: { citations: CitationDto[] }) {
  const chunks = citations.filter((c) => c.source_type === 'MATERIAL_CHUNK' && c.material_chunk_id);
  if (chunks.length === 0) {
    return <Empty description="无素材引用" />;
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {chunks.map((c) => (
        <ChunkDetail key={c.id} chunkId={c.material_chunk_id!} quoteText={c.quote_text} />
      ))}
    </div>
  );
}

function ChunkDetail({ chunkId, quoteText }: { chunkId: string; quoteText?: string }) {
  const { data, isLoading } = useMaterialChunk(chunkId);
  if (isLoading) return <Skeleton active paragraph={{ rows: 3 }} />;
  if (!data) {
    return (
      <div>
        <Tag color="default">素材片段不可用</Tag>
        <Paragraph type="secondary" style={{ fontSize: 12 }}>
          chunk id: {chunkId}
        </Paragraph>
        {quoteText ? (
          <Paragraph style={{ fontSize: 13 }}>&ldquo;{quoteText}&rdquo;</Paragraph>
        ) : null}
      </div>
    );
  }
  return (
    <div>
      <div style={{ marginBottom: 6 }}>
        <Tag color="geekblue">素材 §{data.ordinal}</Tag>
        <Text type="secondary" style={{ fontSize: 12 }}>
          {data.token_count} tokens
        </Text>
      </div>
      {quoteText ? (
        <Paragraph style={{ fontSize: 13, fontStyle: 'italic' }}>
          &ldquo;{quoteText}&rdquo;
        </Paragraph>
      ) : null}
      <Paragraph
        style={{ fontSize: 13, lineHeight: 1.7, whiteSpace: 'pre-wrap' }}
      >
        {data.content_md}
      </Paragraph>
    </div>
  );
}

function WebSourceList({ citations }: { citations: CitationDto[] }) {
  const webs = citations.filter((c) => c.source_type === 'WEB_SOURCE' && c.web_source_id);
  if (webs.length === 0) {
    return <Empty description="无网页引用" />;
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {webs.map((c) => (
        <WebSourceDetail key={c.id} webSourceId={c.web_source_id!} quoteText={c.quote_text} />
      ))}
    </div>
  );
}

function WebSourceDetail({
  webSourceId,
  quoteText,
}: {
  webSourceId: string;
  quoteText?: string;
}) {
  const { data, isLoading } = useWebSource(webSourceId);
  if (isLoading) return <Skeleton active paragraph={{ rows: 2 }} />;
  if (!data) {
    return (
      <div>
        <Tag color="magenta">网页来源不可用</Tag>
        <Paragraph type="secondary" style={{ fontSize: 12 }}>
          web_source id: {webSourceId}
        </Paragraph>
        {quoteText ? (
          <Paragraph style={{ fontSize: 13 }}>&ldquo;{quoteText}&rdquo;</Paragraph>
        ) : null}
      </div>
    );
  }
  return (
    <div>
      <div style={{ marginBottom: 6 }}>
        <Tag color="magenta">网页</Tag>
        <a href={data.source_url} target="_blank" rel="noopener noreferrer" style={{ fontSize: 12 }}>
          {data.source_url}
        </a>
      </div>
      {data.title ? (
        <Paragraph style={{ fontSize: 13, fontWeight: 500 }}>{data.title}</Paragraph>
      ) : null}
      {quoteText ? (
        <Paragraph style={{ fontSize: 13, fontStyle: 'italic' }}>
          &ldquo;{quoteText}&rdquo;
        </Paragraph>
      ) : null}
    </div>
  );
}
