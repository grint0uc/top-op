// Product shell against the real server (project `real`): built-in samples open and run, the soft licence key
// round-trips through POST/DELETE /api/license with a real Ed25519 signature, and a real under-constrained study is
// explained in plain words. The server runs with TOPOP_CONFIG_DIR in the e2e temp dir and trusts only the e2e
// signing key (playwright.config.ts), so nothing here touches the user's own licence.
import { expect, test } from '@playwright/test';
import { openPage, state, viewportStats } from './helpers';
import { signedKey } from './license-helpers';

test.describe.configure({ mode: 'serial' });

test.afterAll(async ({ playwright }) => {
  const request = await playwright.request.newContext({ baseURL: String(test.info().project.use.baseURL) });
  await request.delete('/api/license'); // leave the e2e config dir without a key
  await request.dispose();
});

test('GET /api/examples lists the shipped samples', async ({ request }) => {
  const res = await request.get('/api/examples');
  expect(res.status()).toBe(200);
  const rows = (await res.json()) as { id: string; title: string }[];
  expect(rows.map((r) => r.id)).toEqual(['bracket', 'cantilever', 'beam']);
  expect(rows[0]!.title).toBe('L-bracket');
});

test('the L-bracket sample opens from the start card with everything set up, and runs', async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto('/');
  await page.getByTestId('welcome-sample-bracket').click();
  await expect.poll(async () => (await viewportStats(page)).designFaces, { timeout: 30_000 }).toBeGreaterThan(0);
  await expect.poll(() => state(page, (s) => Object.keys(s.meshes).length)).toBe(2);
  expect(await state(page, (s) => [s.project.name, s.project.loads.length, s.project.supports.length, s.project.ref_models.length])).toEqual([
    'L-bracket',
    1,
    1,
    1,
  ]);
  await expect(page.getByTestId('property-manager')).toHaveAttribute('data-page', 'study');
  await page.getByTestId('p-max-iter').fill('3');
  await openPage(page, 'domain');
  await page.getByTestId('domain-elements').fill('20');
  await page.getByTestId('run-start').click();
  await expect.poll(() => state(page, (s) => s.run.status), { timeout: 90_000 }).toBe('done');
  expect(await state(page, (s) => s.run.history.length)).toBe(3);
});

test('a real under-constrained study is explained in plain words, the server text behind Details', async ({ page }) => {
  test.setTimeout(60_000);
  await page.goto('/');
  await page.getByTestId('welcome-sample-cantilever').click();
  await expect.poll(() => state(page, (s) => s.project.supports.length)).toBe(1);
  await page.getByTestId('support-row').first().click();
  await page.getByTestId('fix-y').uncheck();
  await page.getByTestId('fix-z').uncheck();
  await page.getByTestId('run-start').click();
  await expect(page.getByTestId('run-error')).toContainText('The fixtures do not hold the part still', { timeout: 30_000 });
  await page.getByTestId('run-error-details-toggle').click();
  await expect(page.getByTestId('run-error-details')).toContainText('rigid-body mode(s) free');
});

test('licence: invalid key refused with the server reason; a signed key shows in the badge, persists, and is removed', async ({ page }) => {
  await page.goto('/');
  const badge = page.getByTestId('license-badge');
  await expect(badge).toHaveText('Non-commercial use');
  await page.getByTestId('help-menu').click();
  await page.getByTestId('help-about').click();
  await expect(page.getByTestId('about-version')).toHaveText(/^\d+\.\d+\.\d+/);
  await expect(page.getByTestId('about-release')).toHaveText(/^\d{4}-\d{2}-\d{2}$/);

  await page.getByTestId('license-key').fill('not a key');
  await page.getByTestId('license-activate').click();
  await expect(page.getByTestId('license-error')).toContainText('invalid licence key: this is not a top-op licence key');

  const key = signedKey({ plan: 'enterprise', licensee: 'E2E Works', seats: 5, kind: 'perpetual', expires: null, updates_until: '2099-12-31' });
  await page.getByTestId('license-key').fill(key);
  await page.getByTestId('license-activate').click();
  await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'valid');
  await expect(page.getByTestId('about-license-message')).toContainText('Enterprise licence for E2E Works (5 seats, perpetual, updates until 2099-12-31)');
  await page.keyboard.press('Escape');
  await expect(badge).toHaveText('Enterprise · E2E Works');
  await page.reload();
  await expect(page.getByTestId('license-badge')).toHaveText('Enterprise · E2E Works');

  // diagnostics carry the licence status, never the key
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }));
  await page.reload();
  await page.getByTestId('license-badge').click();
  await page.getByTestId('copy-diagnostics').click();
  const diag = await page.getByTestId('diagnostics-text').inputValue();
  expect(JSON.parse(diag).license.status).toBe('valid');
  expect(diag).not.toContain(key.split('.')[2]!);

  await page.getByTestId('license-remove').click();
  await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'noncommercial');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('license-badge')).toHaveText('Non-commercial use');
});
