/** @vitest-environment jsdom
 *
 *  Frontend tests for ``OptimizeStyleModal`` (2026-07-29 reversal).
 *
 *  Coverage targets (mirrors the plan's test-coverage table):
 *
 *    1. Step 1 → step 2 transition: filling the hint + clicking 生成候选
 *       calls the optimize hook and advances to the preview step.
 *    2. Preview step renders the suggested_description in the editable
 *       TextArea (so the user can tweak before commit).
 *    3. 确认创建 fires POST /versions (source='AI') and does NOT fire
 *       PATCH /styles (the dual-write bug class is structurally absent).
 *    4. set_as_current defaults to true; the create call carries it.
 *    5. Cancel at the preview step persists nothing — the create hook
 *       is never called.
 *
 *  The hooks layer is fully mocked; the exhaustive API contract is
 *  pinned by ``apps/api/tests/integration/test_style_versions_api.py``.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, waitFor, fireEvent, screen, cleanup } from '@testing-library/react';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React from 'react';

import { OptimizeStyleModal } from '../../components/style/OptimizeStyleModal';

// ---- Mock the hooks layer -----------------------------------------------

const optimizeMutate = vi.fn();
const createVersionMutate = vi.fn();

vi.mock('../../lib/api/hooks', () => ({
  useOptimizeStyle: () => ({
    mutateAsync: optimizeMutate,
    isPending: false,
  }),
  useCreateStyleVersion: () => ({
    mutateAsync: createVersionMutate,
    isPending: false,
  }),
  useLlmProviders: () => ({
    data: [
      { id: 'prov-1', display_name: 'GLM', model_name: 'glm-4', is_active: true },
    ],
    isLoading: false,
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

const PROPS = {
  open: true,
  onClose: vi.fn(),
  styleId: 'style-1',
  styleName: '测试风格',
  currentDescription: '原描述：偏长。',
};

/** antd Modal renders its footer in TWO layers (portal + render frame),
 *  so every footer button appears twice in the DOM. This helper picks
 *  the first match for a given accessible name. */
function clickFooterButton(name: string) {
  const btns = screen.getAllByRole('button', { name });
  expect(btns.length).toBeGreaterThan(0);
  fireEvent.click(btns[0]);
}

/** Wait for step 2 to be present by looking for the 确认创建 button
 *  (which only renders on step 2). */
async function waitForStep2() {
  await waitFor(() => {
    expect(screen.getAllByRole('button', { name: '确认创建' }).length).toBeGreaterThan(0);
  });
}

beforeEach(() => {
  optimizeMutate.mockReset();
  createVersionMutate.mockReset();
  optimizeMutate.mockResolvedValue({ suggested_description: '优化后：简洁克制。' });
  createVersionMutate.mockResolvedValue({});
});

// Explicit cleanup: antd Modal portals can linger across tests within a
// file, and cross-file DOM pollution causes getAllByRole to match stale
// buttons from a prior render. RTL auto-cleanup runs on globals, but we
// force it here to be safe.
afterEach(() => {
  cleanup();
});

describe('OptimizeStyleModal', () => {
  it('advances to the preview step after generating a candidate', async () => {
    renderWithProviders(<OptimizeStyleModal {...PROPS} />);

    // Fill the hint (required, min 1).
    const hintBox = (
      await screen.findAllByPlaceholderText(/例如：压缩到 80 字以内/)
    )[0];
    fireEvent.change(hintBox, { target: { value: '更短更克制' } });

    // Click 生成候选.
    clickFooterButton('生成候选');

    await waitFor(() => {
      expect(optimizeMutate).toHaveBeenCalledTimes(1);
    });
    // The call carries the hint.
    const callArg = optimizeMutate.mock.calls[0][0];
    expect(callArg.user_input_text).toBe('更短更克制');
  });

  it('renders the suggested_description in the preview TextArea', async () => {
    renderWithProviders(<OptimizeStyleModal {...PROPS} />);

    const hintBox = (
      await screen.findAllByPlaceholderText(/例如：压缩到 80 字以内/)
    )[0];
    fireEvent.change(hintBox, { target: { value: '改一下' } });
    clickFooterButton('生成候选');

    // The editable TextArea on step 2 should contain the candidate.
    // antd Modal can render content in multiple layers (portal + render
    // frame); getAllByDisplayValue + first is the robust selector.
    await waitFor(() => {
      const candidates = screen.getAllByDisplayValue('优化后：简洁克制。');
      expect(candidates.length).toBeGreaterThan(0);
    });
  });

  it('fires POST /versions with source=AI and does NOT patch the style group', async () => {
    renderWithProviders(<OptimizeStyleModal {...PROPS} />);

    const hintBox = (
      await screen.findAllByPlaceholderText(/例如：压缩到 80 字以内/)
    )[0];
    fireEvent.change(hintBox, { target: { value: '改一下' } });
    clickFooterButton('生成候选');

    // Wait for step 2 to appear.
    await waitForStep2();

    // Confirm.
    clickFooterButton('确认创建');

    await waitFor(() => {
      expect(createVersionMutate).toHaveBeenCalledTimes(1);
    });
    const createArg = createVersionMutate.mock.calls[0][0];
    expect(createArg.description).toBe('优化后：简洁克制。');
    expect(createArg.source).toBe('AI');
    // set_as_current defaults true.
    expect(createArg.set_as_current).toBe(true);
  });

  it('lets the user edit the candidate before commit', async () => {
    renderWithProviders(<OptimizeStyleModal {...PROPS} />);

    const hintBox = (
      await screen.findAllByPlaceholderText(/例如：压缩到 80 字以内/)
    )[0];
    fireEvent.change(hintBox, { target: { value: '改一下' } });
    clickFooterButton('生成候选');

    await waitForStep2();
    // The editable TextArea on step 2 — getAllByDisplayValue because antd
    // Modal may render the same content in >1 layer.
    const editable = screen.getAllByDisplayValue('优化后：简洁克制。')[0];
    fireEvent.change(editable, { target: { value: '我手动改写了这一版' } });

    clickFooterButton('确认创建');

    await waitFor(() => {
      expect(createVersionMutate).toHaveBeenCalledTimes(1);
    });
    const createArg = createVersionMutate.mock.calls[0][0];
    expect(createArg.description).toBe('我手动改写了这一版');
  });

  it('persists nothing when the user cancels at the preview step', async () => {
    const onClose = vi.fn();
    renderWithProviders(<OptimizeStyleModal {...PROPS} onClose={onClose} />);

    const hintBox = (
      await screen.findAllByPlaceholderText(/例如：压缩到 80 字以内/)
    )[0];
    fireEvent.change(hintBox, { target: { value: '改一下' } });
    clickFooterButton('生成候选');
    await waitForStep2();

    // Cancel at preview.
    clickFooterButton('取消（不保存）');

    expect(createVersionMutate).not.toHaveBeenCalled();
    // The modal reset + closed.
    await waitFor(() => {
      expect(onClose).toHaveBeenCalled();
    });
  });
});
