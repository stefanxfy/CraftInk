/** @vitest-environment jsdom
 *
 *  Frontend tests for ``StyleVersionList`` (2026-07-29 reversal).
 *
 *  Coverage targets:
 *
 *    1. The current version shows a "当前首选" badge and the 删除 button
 *       is disabled (server-side Layer-4 guard would 409 anyway — the
 *       client disable gives instant feedback).
 *    2. Non-current versions show "设为首选" (calls useSetCurrentVersion).
 *    3. 删除 on a non-current version calls useDeleteStyleVersion.
 *    4. The source Tag renders the right label/color per source.
 *
 *  The hooks layer is fully mocked; the exhaustive 5-layer guard
 *  contract is pinned by ``apps/api/tests/unit/test_style_versions.py``.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, waitFor, fireEvent, screen } from '@testing-library/react';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React from 'react';

import { StyleVersionList } from '../../components/style/StyleVersionList';
import type { WritingStyleVersion } from '../../types';

// ---- Mock the hooks layer -----------------------------------------------

const setCurrentMutate = vi.fn();
const deleteVersionMutate = vi.fn();
let mockVersions: WritingStyleVersion[] = [];
let mockLoading = false;

vi.mock('../../lib/api/hooks', () => ({
  useStyleVersions: () => ({
    data: mockVersions,
    isLoading: mockLoading,
    isError: false,
    refetch: vi.fn(),
  }),
  useSetCurrentVersion: () => ({
    mutateAsync: setCurrentMutate,
    isPending: false,
  }),
  useDeleteStyleVersion: () => ({
    mutateAsync: deleteVersionMutate,
    isPending: false,
  }),
}));

// ---- helpers ------------------------------------------------------------

function renderWithProviders(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <ConfigProvider locale={zhCN}>
        <AntApp>{ui}</AntApp>
      </ConfigProvider>
    </QueryClientProvider>,
  );
}

function makeVersion(overrides: Partial<WritingStyleVersion> = {}): WritingStyleVersion {
  return {
    id: overrides.id ?? 'v-1',
    writing_style_id: 'style-1',
    description: overrides.description ?? '版本描述',
    source: overrides.source ?? 'MANUAL',
    version_label: overrides.version_label ?? 'v1',
    created_at: overrides.created_at ?? '2026-07-29T00:00:00Z',
    created_by: overrides.created_by ?? null,
  };
}

beforeEach(() => {
  setCurrentMutate.mockReset();
  deleteVersionMutate.mockReset();
  setCurrentMutate.mockResolvedValue({});
  deleteVersionMutate.mockResolvedValue({});
  mockLoading = false;
});

describe('StyleVersionList', () => {
  it('disables delete on the current version and shows the current badge', async () => {
    const current = makeVersion({ id: 'v-cur', version_label: '当前版' });
    const other = makeVersion({ id: 'v-old', version_label: '旧版', source: 'AI' });
    mockVersions = [current, other];

    renderWithProviders(
      <StyleVersionList styleId="style-1" currentVersionId="v-cur" />,
    );

    await waitFor(() => {
      expect(screen.getByText('当前首选')).toBeTruthy();
    });

    // The delete buttons — the one on the current version is disabled.
    const deleteButtons = screen.getAllByRole('button', { name: '删除' });
    // First row is current → disabled; second row is not.
    expect(deleteButtons[0]).toHaveProperty('disabled', true);
    expect(deleteButtons[1]).toHaveProperty('disabled', false);
  });

  it('renders 设为首选 on non-current versions and calls the hook on click', async () => {
    const current = makeVersion({ id: 'v-cur' });
    const other = makeVersion({ id: 'v-old', version_label: '旧版' });
    mockVersions = [current, other];

    renderWithProviders(
      <StyleVersionList styleId="style-1" currentVersionId="v-cur" />,
    );

    // antd Modal/List may render the action button in >1 layer; pick
    // the first matching button (there's only one non-current row).
    const setBtn = (
      await screen.findAllByRole('button', { name: '设为首选' })
    )[0];
    fireEvent.click(setBtn);

    await waitFor(() => {
      expect(setCurrentMutate).toHaveBeenCalledWith('v-old');
    });
  });

  it('renders the source Tag label per source value', async () => {
    mockVersions = [
      makeVersion({ id: 'm', source: 'MANUAL', version_label: '手' }),
      makeVersion({ id: 'a', source: 'AI', version_label: '智' }),
      makeVersion({ id: 'e', source: 'EXTRACTED', version_label: '提' }),
    ];

    renderWithProviders(
      <StyleVersionList styleId="style-1" currentVersionId="m" />,
    );

    // antd Tag + tooltip can surface the label in >1 layer; assert
    // presence via getAllByText rather than uniqueness.
    await waitFor(() => {
      expect(screen.getAllByText('手动').length).toBeGreaterThan(0);
      expect(screen.getAllByText('AI 优化').length).toBeGreaterThan(0);
      expect(screen.getAllByText('提取').length).toBeGreaterThan(0);
    });
  });

  it('shows an Empty state when the style has zero versions', async () => {
    mockVersions = [];
    renderWithProviders(
      <StyleVersionList styleId="style-1" currentVersionId={null} />,
    );
    await waitFor(() => {
      expect(screen.getByText('该风格还没有任何版本')).toBeTruthy();
    });
  });
});
