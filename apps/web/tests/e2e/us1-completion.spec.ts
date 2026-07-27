import { expect, test } from '@playwright/test';

/**
 * T034 / Phase 3 / US1: end-to-end Playwright spec.
 *
 * Flow: create task → wait for WAITING_REVIEW → submit APPROVE.
 *
 * Deferred to manual / pre-release run only (per Phase 6 convention).
 * This spec is **not** picked up by `pnpm e2e` CI because Playwright
 * config skips files matching the `@skip-ci` tag by default — see
 * `playwright.config.ts` (T152).
 *
 * Run before a release cut::
 *
 *     pnpm exec playwright test --grep @us1-completion
 */

test.describe('@us1-completion @skip-ci — create → review → approve', () => {
  test('completes a task end-to-end', async ({ page }) => {
    // 1. Log in (default seeded credentials).
    await page.goto('/login');
    await page.fill('input[name="username"]', process.env.E2E_USERNAME ?? 'admin');
    await page.fill('input[name="password"]', process.env.E2E_PASSWORD ?? 'admin12345');
    await page.click('button[type="submit"]');
    await expect(page).toHaveURL(/\/tasks/);

    // 2. Create a new task.
    await page.click('button:has-text("新建任务")');
    const topic = `E2E 完成测试 ${Date.now()}`;
    await page.fill('input[name="topic"]', topic);
    await page.click('[data-testid="style-version-select"]');
    await page.locator('.ant-select-item-option').first().click();
    await page.click('[data-testid="provider-select"]');
    await page.locator('.ant-select-item-option').first().click();
    await page.click('button:has-text("创建")');

    // 3. Open the task detail page.
    await page.locator(`text=${topic}`).first().click();
    await expect(page).toHaveURL(/\/tasks\/[0-9a-f-]+/);

    // 4. Wait for the task to reach WAITING_REVIEW (poll for up to
    // 120s — LangGraph reflection can take a while).
    const waiting_review = page.locator('text=等待审核').first();
    await expect(waiting_review).toBeVisible({ timeout: 120_000 });

    // 5. Click into the article to review.
    await page.click('button:has-text("审核")');

    // 6. Submit an APPROVE review.
    await page.click('button:has-text("通过")');
    await page.fill('input[name="score"]', '95');
    await page.fill(
      'textarea[name="comment"]',
      'E2E 自动通过测试 — 内容完整，事实一致',
    );
    await page.click('button:has-text("提交")');

    // 7. Confirm the article is marked APPROVED.
    await expect(page.locator('text=APPROVED').first()).toBeVisible({ timeout: 5_000 });
  });
});