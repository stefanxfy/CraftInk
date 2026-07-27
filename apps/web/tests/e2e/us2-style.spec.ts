import { expect, test } from '@playwright/test';

/**
 * US2 end-to-end (T057).
 *
 * Flow:
 *   1. Navigate to /styles.
 *   2. Create a style (manual mode) via the "新建文风" modal.
 *   3. Assert the new style appears in the list.
 *   4. Open the detail page → see the editable form.
 *   5. Edit the name → return to the list → assert the name updated.
 *   6. Delete the style → assert it disappears from the list.
 *   7. (Create-task path) start a new task and pick the style in the
 *      Select (the formerly-disabled picker).
 *
 * Prerequisites:
 *   - Backend running (docker-compose up) with an active LLM provider configured.
 *   - Playwright installed (`pnpm dlx playwright install`); not part of the MVP
 *     dependency set — this spec is staged for when the e2e harness lands.
 *
 * Run (future): `pnpm --filter @craftink/web exec playwright test us2-style`
 */

test.describe('US2 — 写作风格 (Writing Style)', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/styles');
  });

  test('create → list → detail → edit → delete', async ({ page }) => {
    const name = `E2E 文风 ${Date.now()}`;

    // 1. Open create modal.
    await page.getByRole('button', { name: '+ 新建文风' }).click();
    await page.getByRole('dialog').getByLabel('风格名称').fill(name);
    await page
      .getByRole('dialog')
      .getByLabel('风格描述')
      .fill('语气：沉稳；节奏：长短句交错');

    // 2. Submit (manual mode is default).
    await page.getByRole('dialog').getByRole('button', { name: '创建' }).click();

    // 3. Lands on the detail page; navigate back to the list.
    await expect(page).toHaveURL(/\/styles\/[0-9a-f-]+/);
    await page.getByRole('button', { name: '← 返回列表' }).click();

    // 4. Assert the new style is listed.
    await expect(page.getByText(name).first()).toBeVisible();

    // 5. Open detail, edit the name (single-page editable form, no tabs).
    await page.getByText(name).first().click();
    const nameInput = page.getByLabel('名称');
    await nameInput.fill(`${name}-改`);
    await page.getByRole('button', { name: '保存修改' }).click();

    // 6. Back to list, assert the renamed style is present.
    await page.getByRole('button', { name: '← 返回列表' }).click();
    await expect(page.getByText(`${name}-改`).first()).toBeVisible();

    // 7. Delete via the card's delete button (confirms through the modal).
    await page.getByText(`${name}-改`).first().click();
    // Delete lives on the list card; return there and trigger it.
    await page.getByRole('button', { name: '← 返回列表' }).click();
    await page.getByRole('button', { name: '删除' }).first().click();
    await page.getByRole('button', { name: /确认|确定/ }).click();
    await expect(page.getByText(`${name}-改`)).toHaveCount(0);
  });

  test('create-task form exposes the style picker', async ({ page }) => {
    await page.goto('/tasks/new');
    const picker = page.getByLabel('选择写作风格');
    await expect(picker).toBeVisible();
    // The picker must NOT be disabled (the US1 blocker).
    await expect(picker).not.toBeDisabled();
  });
});
