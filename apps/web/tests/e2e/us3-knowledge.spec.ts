import { expect, test } from '@playwright/test';

/**
 * US3 end-to-end (T072).
 *
 * Flow:
 *   1. Navigate to /knowledge.
 *   2. Open the import drawer → Markdown tab → fill + submit.
 *   3. Wait for the worker to flip the material to READY.
 *   4. Search by keyword → assert the material appears in the list.
 *   5. Open detail → assert chunks are listed.
 *   6. Trigger archive via destructive confirm → assert it disappears from list.
 *
 * Prerequisites:
 *   - Backend running (`docker-compose up`) so the worker can process the
 *     enqueued import task.
 *   - Playwright installed (`pnpm dlx playwright install`); not part of the MVP
 *     dependency set — this spec is staged for when the e2e harness lands.
 *
 * Run (future): `pnpm --filter @craftink/web exec playwright test us3-knowledge`
 */

const SUFFIX = Date.now();

test.describe('US3 — 知识库 (Knowledge Base)', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/knowledge');
  });

  test('markdown import → search → detail → archive', async ({ page }) => {
    // 1. Click "导入素材"
    await page.getByRole('button', { name: /导入素材/ }).click();

    // 2. Fill the Markdown form
    const name = `E2E Markdown ${SUFFIX}`;
    await page.getByLabel('名称').first().fill(name);
    await page.getByLabel('Markdown 内容').fill(`# 标题\n\n这是一段用于 E2E 的正文 ${SUFFIX}。`);

    // 3. Submit and wait for navigation to the detail page
    await page.getByRole('button', { name: /提交导入/ }).click();
    await page.waitForURL(/\/knowledge\/[a-f0-9-]+$/, { timeout: 30_000 });

    // 4. Wait for the material to flip to READY (poll until chunk_count > 0)
    await expect
      .poll(
        async () => {
          const chunksText = await page.locator('text=/^\\d+ chunks$/').first().textContent();
          return chunksText ?? '0 chunks';
        },
        { timeout: 30_000 },
      )
      .not.toMatch(/^0 chunks$/);

    // 5. Back to list and search
    await page.goto('/knowledge');
    await page.getByPlaceholder('按名称搜索').fill(`E2E Markdown ${SUFFIX}`);
    await page.waitForTimeout(500); // debounce
    await expect(page.getByText(name)).toBeVisible();

    // 6. Open detail and confirm chunks tab
    await page.getByText(name).click();
    await expect(page.waitForURL(/\/knowledge\/[a-f0-9-]+$/)).resolves.toBeTruthy();
    await expect(page.locator('text=/^#0$/').first()).toBeVisible({ timeout: 10_000 });

    // 7. Archive via destructive confirm modal
    await page.getByRole('button', { name: /归档/ }).first().click();
    await page.getByRole('button', { name: /确认/ }).click();
    await page.waitForTimeout(1_000);

    // 8. After archive the row should not appear in the default list (status=ARCHIVED filtered out)
    await page.goto('/knowledge');
    await expect(page.getByText(name)).toHaveCount(0);
  });

  test('web import rejects unsafe URL', async ({ page }) => {
    await page.getByRole('button', { name: /导入素材/ }).click();
    await page.getByRole('radio', { name: /Web/ }).check();
    await page.getByLabel('名称').first().fill('E2E Bad URL');
    await page.getByLabel('来源 URL').fill('http://127.0.0.1/secret');
    await page.getByRole('button', { name: /提交导入/ }).click();

    // Error alert appears with SSRF code
    await expect(page.locator('text=/导入失败/')).toBeVisible({ timeout: 5_000 });
  });
});
