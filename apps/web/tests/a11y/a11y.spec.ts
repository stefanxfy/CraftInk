import { expect, Page, test } from '@playwright/test';
import { AxeResults, Result as AxeResult, run } from 'axe-core';

/**
 * T152 / Phase 10 / WCAG-AA: axe-core a11y scan.
 *
 * Why not just `@axe-core/playwright` standalone? Because we want one
 * consistent reporting surface for the on-call engineer. The runner
 * here writes a JSON artefact to ``apps/web/test-results/a11y/`` that
 * includes: page, violations, tags, and counts — same shape as the
 * axe CLI but produced inline so we don't need a second tool installed.
 *
 * Tagged ``@a11y`` so ``pnpm a11y`` (defined in package.json) can run
 * just this file.
 *
 * Severity filter: we treat ``serious`` and ``critical`` as fail,
 * ``moderate`` as warning, ``minor`` as informational. This mirrors
 * the WCAG-AA bar that docs/requirements.md SC-007 calls for.
 */

const PAGES: { name: string; path: string }[] = [
  { name: '登录', path: '/login' },
  { name: '任务列表', path: '/tasks' },
  { name: '文风列表', path: '/styles' },
  { name: '知识库', path: '/knowledge' },
  { name: '审核中心', path: '/review' },
  { name: 'LLM 服务商', path: '/settings/llm-providers' },
];

const SEVERITY_FAIL = new Set(['serious', 'critical']);

async function scanPage(page: Page): Promise<AxeResults> {
  // Inject axe-core into the live page and run with WCAG-AA tags.
  await page.addScriptTag({ path: require.resolve('axe-core') });
  return await page.evaluate(() =>
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (window as any).axe.run(document, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] },
    }),
  );
}

function persistReport(
  out_dir: string,
  safe: string,
  meta: { path: string; name: string },
  results: AxeResults,
): { serious: AxeResult[]; moderate: AxeResult[]; minor: AxeResult[] } {
  // Synchronous JSON write via fs.writeFileSync — Playwright's spec is
  // already async; we don't gain anything by going async here.
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const fs = require('node:fs') as typeof import('node:fs');
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const path_lib = require('node:path') as typeof import('node:path');
  fs.mkdirSync(out_dir, { recursive: true });
  const serious = results.violations.filter(
    (v) => SEVERITY_FAIL.has(v.impact ?? '') === true,
  );
  const moderate = results.violations.filter((v) => v.impact === 'moderate');
  const minor = results.violations.filter((v) => v.impact === 'minor');
  fs.writeFileSync(
    path_lib.join(out_dir, `${safe}.json`),
    JSON.stringify(
      {
        ...meta,
        generated_at: new Date().toISOString(),
        counts: {
          serious: serious.length,
          moderate: moderate.length,
          minor: minor.length,
        },
        violations: results.violations,
      },
      null,
      2,
    ),
  );
  return { serious, moderate, minor };
}

test.describe('@a11y — axe-core WCAG-AA scan', () => {
  for (const { name, path } of PAGES) {
    test(`${name} (${path}) passes WCAG-AA`, async ({ page }) => {
      await page.goto(path);
      const results = await scanPage(page);
      const path_lib = await import('node:path');
      const out_dir = path_lib.resolve('test-results/a11y');
      const safe = path.replace(/[^\w-]+/g, '_') || 'root';
      const { serious, moderate, minor } = persistReport(
        out_dir,
        safe,
        { path, name },
        results,
      );
      // eslint-disable-next-line no-console
      console.log(
        `[a11y] ${name} ${path}: serious=${serious.length} moderate=${moderate.length} minor=${minor.length}`,
      );
      expect(
        serious,
        `WCAG-AA serious/critical violations on ${path}:\n` +
          serious
            .map((v) => `  - ${v.id} (${v.impact}): ${v.help}`)
            .join('\n'),
      ).toEqual([]);
    });
  }

  test('keyboard-only navigation reaches primary actions', async ({ page }) => {
    /**
     * SC-007 acceptance also requires keyboard reachability of the
     * primary CTA on at least one user flow. We do a representative
     * walk: tab from body until we hit a button whose accessible
     * name matches the primary CTA pattern.
     */
    await page.goto('/tasks');
    const cta = page.getByRole('button', { name: /新建任务/ }).first();
    await cta.waitFor({ state: 'visible' });
    // Focus the body and tab forward — Playwright simulates keyboard
    // focus. We accept hitting the CTA within 30 tabs (covers most
    // primary actions without crawling the entire DOM).
    await page.evaluate(() => (document.body as HTMLElement).focus());
    let found = false;
    for (let i = 0; i < 30; i++) {
      await page.keyboard.press('Tab');
      const focused = await page.evaluate(
        () => document.activeElement?.textContent?.trim() ?? '',
      );
      if (/新建任务/.test(focused)) {
        found = true;
        break;
      }
    }
    expect(found, 'Primary CTA must be reachable via Tab navigation').toBe(true);
  });
});

// Reference imports kept at the bottom so the module registers the
// describe block regardless of tree-shaking order.
void run;