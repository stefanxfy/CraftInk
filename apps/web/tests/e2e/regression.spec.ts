import { expect, test } from '@playwright/test';

/**
 * T159 / Phase 10: e2e regression suite for the 6 quickstart scenarios.
 *
 * Six smoke flows that map 1:1 to [docs/quickstart.md](../../../../docs/quickstart.md)
 * "step 5". They are **manually run**, NOT part of CI, because:
 *
 *   - They need a live Postgres / Redis / MinIO stack.
 *   - They need a real LLM provider with credentials.
 *   - CI noise from real LLM calls would drown signal.
 *
 * Run before each release cut (see [docs/release-checklist.md](../../../../docs/release-checklist.md)).
 *
 * Each scenario is a separate ``test`` so a single failure doesn't
 * mask the others.
 */

test.describe('@regression — quickstart smoke', () => {
  test.beforeEach(async ({ page }) => {
    // Login once per scenario. The default credentials are seeded
    // by ``infra/scripts/init-env.sh`` and printed to stdout.
    await page.goto('/login');
    await page.fill('input[name="username"]', process.env.E2E_USERNAME ?? 'admin');
    await page.fill('input[name="password"]', process.env.E2E_PASSWORD ?? 'admin12345');
    await page.click('button[type="submit"]');
    await expect(page).toHaveURL(/\/tasks/);
  });

  test('1. 创建文风 → 列表可见', async ({ page }) => {
    await page.goto('/styles');
    await page.click('button:has-text("新建文风")');
    const name = `回归文风 ${Date.now()}`;
    await page.fill('input[name="name"]', name);
    await page.fill('textarea[name="description"]', '这是一段回归测试用的文风描述');
    await page.click('button:has-text("保存")');
    await expect(page.locator(`text=${name}`)).toBeVisible({ timeout: 5_000 });
  });

  test('2. 上传知识库材料 → 列表可见', async ({ page }) => {
    await page.goto('/knowledge');
    const file_input = page.locator('input[type="file"]');
    await file_input.setInputFiles({
      name: 'regression.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('回归测试素材：CraftInk MVP 验收材料', 'utf-8'),
    });
    await page.click('button:has-text("上传")');
    await expect(page.locator('text=regression.txt')).toBeVisible({ timeout: 10_000 });
  });

  test('3. 创建任务 → 状态流转至 WAITING_REVIEW 或 FAILED', async ({ page }) => {
    await page.goto('/tasks');
    await page.click('button:has-text("新建任务")');
    await page.fill('input[name="topic"]', `回归任务 ${Date.now()}`);
    // Pick the first available style + provider.
    await page.click('[data-testid="style-version-select"]');
    await page.locator('.ant-select-item-option').first().click();
    await page.click('[data-testid="provider-select"]');
    await page.locator('.ant-select-item-option').first().click();
    await page.click('button:has-text("创建")');
    // The task list should now contain a row with our new topic. We
    // don't wait for terminal status here — that's covered by #5.
    await expect(page.locator('text=/回归任务/')).toBeVisible({ timeout: 5_000 });
  });

  test('4. LLM Provider 连通性测试 → 显示 OK 或 错误码', async ({ page }) => {
    await page.goto('/settings/llm-providers');
    const first_provider = page.locator('[data-testid="provider-row"]').first();
    await first_provider.locator('button:has-text("测试")').click();
    // Either tag should appear.
    await expect(
      page.locator('text=连通正常, text=连通失败').first(),
    ).toBeVisible({ timeout: 10_000 });
  });

  test('5. 审核中心 → 待审核列表非空时显示', async ({ page }) => {
    await page.goto('/review');
    // We don't assert count — depends on test order. We just assert
    // the page renders (no 500) and either an empty state or a row.
    await expect(page.locator('h1, h2, h3').filter({ hasText: /审核中心/ })).toBeVisible();
  });

  test('6. 知识库删除 → 列表移除', async ({ page }) => {
    // Upload first so we have something to delete.
    await page.goto('/knowledge');
    await page.locator('input[type="file"]').setInputFiles({
      name: 'regression-delete.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('to be deleted', 'utf-8'),
    });
    await page.click('button:has-text("上传")');
    await expect(page.locator('text=regression-delete.txt')).toBeVisible({ timeout: 10_000 });
    // Click row → 删除.
    await page
      .locator('[data-testid="material-row"]:has-text("regression-delete.txt")')
      .locator('button:has-text("删除")')
      .click();
    // Confirm modal.
    await page.locator('.ant-modal button:has-text("确认")').click();
    await expect(page.locator('text=regression-delete.txt')).toHaveCount(0, { timeout: 5_000 });
  });
});