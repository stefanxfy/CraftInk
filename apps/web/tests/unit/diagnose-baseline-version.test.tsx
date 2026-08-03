/** @vitest-environment jsdom
 *
 *  Frontend tests for the AC-14 diagnose-baseline version picker
 *  (StyleVersionPicker) + its wiring into the LIVE rework entry point
 *  (ReviewPanel — the inline form in the task detail right column).
 *
 *  Coverage:
 *
 *    Picker (StyleVersionPicker):
 *      1. Renders every version when opened; the current version is badged.
 *      2. While the task pin is present in the list, onChange is NOT fired
 *         (reviewer intent preserved — never auto-flipped to current/newest).
 *      3. When the pinned id is absent (deleted), onChange fires with the
 *         current version; when current is also gone, with the newest.
 *
 *    Entry point (mutation body carries ONLY the version UUID, never the
 *    description text):
 *      4. ReviewPanel: checking「诊断并进化写作风格」+ submitting a rework
 *         forwards ``diagnose_style_version_id`` (default = task pin) to
 *         useRequestRework, with no description in the body.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, waitFor, fireEvent, screen, cleanup } from '@testing-library/react';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';

import { ReviewPanel } from '../../components/review/ReviewPanel';
import { StyleVersionPicker } from '../../components/style/StyleVersionPicker';
import type { WritingStyleVersion } from '../../types';

// ---- Mock data -----------------------------------------------------------

function makeVersion(
  id: string,
  over: Partial<WritingStyleVersion> = {},
): WritingStyleVersion {
  return {
    id,
    writing_style_id: 'style-1',
    description: `desc-${id}`,
    source: 'MANUAL',
    version_label: null,
    created_at: '2026-07-30T00:00:00Z',
    created_by: null,
    ...over,
  };
}

// versions holder + style detail holder mutated per-test via setMockData.
let mockVersions: WritingStyleVersion[] = [];
let mockCurrentVersionId: string | null = null;

const requestReworkMutate = vi.fn();

vi.mock('../../lib/api/hooks', () => ({
  useStyleVersions: () => ({ data: mockVersions, isLoading: false, isError: false }),
  useStyleDetail: () => ({
    data: { id: 'style-1', name: '测试风格', current_version_id: mockCurrentVersionId },
    isLoading: false,
  }),
  useRequestRework: () => ({ mutateAsync: requestReworkMutate, isPending: false }),
  useParagraphs: () => ({
    data: [{ id: 'p1', paragraph_id: 'p1', ordinal: 1, content_md: '正文一' }],
    isLoading: false,
  }),
  useLlmProviders: () => ({ data: [], isLoading: false }),
  useReflectionRounds: () => ({ data: [], isLoading: false }),
  useSubmitReview: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useVersionReviews: () => ({ data: [], isLoading: false }),
}));

// ---- helpers -------------------------------------------------------------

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

/** Open an AntD Select dropdown (options render in a body portal only after
 *  mouseDown on the selector). */
function openSelect(container: HTMLElement) {
  const selector = container.querySelector('.ant-select-selector') as HTMLElement;
  fireEvent.mouseDown(selector);
}

beforeEach(() => {
  mockVersions = [];
  mockCurrentVersionId = null;
  requestReworkMutate.mockReset();
  requestReworkMutate.mockResolvedValue({ new_run_id: 'run-1' });
});
afterEach(() => cleanup());

// ---- Picker tests --------------------------------------------------------

describe('StyleVersionPicker', () => {
  it('renders every version when opened and badges the current one', async () => {
    mockVersions = [
      makeVersion('v3', { version_label: 'V3 newest' }),
      makeVersion('v2', { version_label: 'V2' }),
      makeVersion('v1', { version_label: 'V1 pin' }),
    ];
    mockCurrentVersionId = 'v3';

    const { container } = renderWithProviders(
      <StyleVersionPicker styleId="style-1" value="v1" onChange={() => {}} />,
    );
    // The selected value's label renders in the closed Select control.
    expect(screen.getByText('V1 pin')).toBeTruthy();

    // Open the dropdown — all three options render, current one badged.
    openSelect(container);
    await waitFor(() => {
      const body = document.body.textContent ?? '';
      expect(body).toContain('V3 newest');
      expect(body).toContain('V2');
      expect(body).toContain('（当前）'); // badge on the current option
    });
  });

  it('does NOT auto-change while the task pin is present (even if not current/newest)', () => {
    mockVersions = [
      makeVersion('v3', { version_label: 'V3 newest' }),
      makeVersion('v2', { version_label: 'V2' }),
      makeVersion('v1', { version_label: 'V1 pin' }),
    ];
    mockCurrentVersionId = 'v3'; // current is v3, NOT the pin v1
    const onChange = vi.fn();

    renderWithProviders(
      <StyleVersionPicker styleId="style-1" value="v1" onChange={onChange} />,
    );
    // The pin v1 is still in the list → no fallback fires.
    expect(onChange).not.toHaveBeenCalled();
  });

  it('falls back to current when the pin is deleted, then to newest when current is also gone', async () => {
    // Round A: pin v1 absent, current v3 present → fallback to v3.
    mockVersions = [
      makeVersion('v3', { version_label: 'V3 current' }),
      makeVersion('v2', { version_label: 'V2' }),
    ];
    mockCurrentVersionId = 'v3';
    const onChangeA = vi.fn();
    renderWithProviders(
      <StyleVersionPicker styleId="style-1" value="v1-deleted" onChange={onChangeA} />,
    );
    await waitFor(() => expect(onChangeA).toHaveBeenCalledWith('v3'));

    cleanup();

    // Round B: pin absent AND current absent → fallback to newest (versions[0]).
    mockVersions = [makeVersion('vX', { version_label: 'only one' })];
    mockCurrentVersionId = 'v3-still-gone';
    const onChangeB = vi.fn();
    renderWithProviders(
      <StyleVersionPicker styleId="style-1" value="v1-deleted" onChange={onChangeB} />,
    );
    await waitFor(() => expect(onChangeB).toHaveBeenCalledWith('vX'));
  });
});

// ---- ReviewPanel wiring (the LIVE entry point) ---------------------------

describe('ReviewPanel — diagnose baseline forwarding', () => {
  it('forwards the baseline version id (default = task pin) on a rework submit, with no description in the body', async () => {
    mockVersions = [
      makeVersion('v2', { version_label: 'V2 newer' }),
      makeVersion('v1', { version_label: 'V1 pin' }),
    ];
    mockCurrentVersionId = 'v1';

    renderWithProviders(
      <ReviewPanel
        versionId="ver-1"
        taskStatus="WAITING_REVIEW"
        maxReflectionRounds={2}
        llmProviderConfigId={null}
        styleId="style-1"
        pinnedStyleVersionId="v1"
      />,
    );

    // The rework-only fields (incl. 返工建议) are gated on score < 90, so set
    // the 总分 first. Walk from the 总分 label to its Form.Item's input
    // (AntD InputNumber has no stable role/aria-label in jsdom).
    const scoreItem = screen.getByText(/总分/).closest('.ant-form-item')!;
    const scoreInput = scoreItem.querySelector('input')!;
    fireEvent.change(scoreInput, { target: { value: '50' } });
    fireEvent.blur(scoreInput);

    // Switch the decision to 返工 (AntD Radio — click the option wrapper).
    fireEvent.click(screen.getByText('返工').closest('label')!);
    // Wait for the rework-only fields to render.
    await waitFor(() =>
      expect(screen.queryByText('返工建议')).not.toBeNull(),
    );

    // Fill the required rework suggestion.
    const suggestion = screen.getByRole('textbox', { name: /返工建议/ });
    fireEvent.change(suggestion, { target: { value: '语气太随意，需要更专业' } });

    // Opt into diagnosis — the baseline picker (label 诊断基线版本) appears.
    fireEvent.click(screen.getByRole('checkbox'));
    await waitFor(() =>
      expect(screen.queryByText('诊断基线版本')).not.toBeNull(),
    );

    // Submit the rework decision.
    const submitBtns = screen.getAllByRole('button', { name: '提交决定' });
    fireEvent.click(submitBtns[0]);

    await waitFor(() => expect(requestReworkMutate).toHaveBeenCalled());
    const body = requestReworkMutate.mock.calls[0][0];
    expect(body.diagnose_style).toBe(true);
    expect(body.diagnose_style_version_id).toBe('v1'); // default = task pin
    // The body must carry only the UUID — never the description text.
    expect(JSON.stringify(body)).not.toContain('desc-v1');
    expect(JSON.stringify(body)).not.toContain('description');
  });
});
