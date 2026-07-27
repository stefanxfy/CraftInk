import { defineConfig } from 'vitest/config';
import { fileURLToPath } from 'node:url';

export default defineConfig({
  esbuild: {
    jsx: 'automatic',
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./', import.meta.url)),
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./tests/setup.ts'],
    // e2e specs use @playwright/test's `test.describe` runner — they
    // blow up under vitest. Exclude them explicitly so vitest only
    // owns unit + a11y suites.
    exclude: [
      '**/node_modules/**',
      '**/dist/**',
      '**/.next/**',
      // Playwright specs — they use @playwright/test's runner, not vitest.
      'tests/e2e/**',
      'tests/a11y/**',
    ],
  },
});