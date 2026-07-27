import { defineConfig, devices } from '@playwright/test';

/**
 * Playwright config (T152 / Phase 10 / a11y).
 *
 * Coverage:
 *   - US1..US7 happy-path specs in tests/e2e/*.spec.ts
 *   - Axe-core a11y scans in tests/a11y/*.spec.ts (T152)
 *
 * Runs are **manual / not gated by CI** — we run the suites before
 * each release cut (see docs/release-checklist.md T161). The default
 * is `--grep` so devs can target a subset.
 */
export default defineConfig({
  testDir: './tests',
  testMatch: ['**/*.spec.ts'],
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : 'list',
  timeout: 30_000,
  expect: { timeout: 5_000 },
  use: {
    baseURL: process.env.CRAFTINK_BASE_URL ?? 'http://localhost:3000',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
    {
      name: 'firefox',
      use: { ...devices['Desktop Firefox'] },
    },
  ],
  // WebServer: opt-in via `PLAYWRIGHT_WEB=1`; default assumes the
  // dev stack is already running (`pnpm dev`).
  webServer: process.env.PLAYWRIGHT_WEB
    ? {
        command: 'pnpm dev',
        url: 'http://localhost:3000',
        reuseExistingServer: true,
        timeout: 120_000,
      }
    : undefined,
});