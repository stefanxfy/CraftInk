import { expect, test } from '@playwright/test';

/**
 * T109 / Phase 7 / US5: end-to-end Playwright spec for paragraph citation.
 *
 * Flow: review a WAITING_REVIEW article → click a paragraph → see the
 *       citation popover with the source material → click into the
 *       material detail page.
 *
 * Deferred to manual / pre-release run only (per Phase 6 convention).
 *
 * Run before a release cut::
 *
 *     pnpm exec playwright test --grep @us5-citation
 */

test.describe('@us5-citation @skip-ci — paragraph → citation → material', () => {
  test('reviews a citation chain end-to-end', async ({ page }) => {
    // 1. Login.
    await page.goto('/login');
    await page.fill('input[name="username"]', process.env.E2E_USERNAME ?? 'admin');
    await page.fill('input[name="password"]', process.env.E2E_PASSWORD ?? 'admin12345');
    await page.click('button[type="submit"]');
    await expect(page).toHaveURL(/\/tasks/);

    // 2. Open the first WAITING_REVIEW task.
    await page.goto('/review');
    await page.locator('[data-testid="review-row"]').first().click();
    await expect(page).toHaveURL(/\/tasks\/[0-9a-f-]+\/article/);

    // 3. Wait for the article body to render.
    await page.locator('[data-testid="article-body"]').waitFor({ state: 'visible' });

    // 4. Click the first paragraph.
    const first_p = page.locator('[data-testid="article-body"] p').first();
    await first_p.click();

    // 5. Citation popover should appear with at least one source.
    const popover = page.locator('[data-testid="citation-popover"]');
    await expect(popover).toBeVisible({ timeout: 3_000 });

    // 6. Click "查看素材" — navigates to the material detail page.
    await popover.locator('button:has-text("查看素材")').click();

    // 7. Material detail page shows the source.
    await expect(page).toHaveURL(/\/knowledge\/materials\/[0-9a-f-]+/);
    await expect(page.locator('h1, h2').first()).toBeVisible();
  });
});