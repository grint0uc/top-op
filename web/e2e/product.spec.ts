// Product shell (project `chromium`, mock backend): first-run welcome dialog with the built-in samples, Help menu,
// About with the soft licence key and diagnostics, the status-bar licence badge, plain-language errors, material
// presets. Dialogs are checked with axe in both themes and for focus handling (WCAG 2.1.2, 2.4.3).
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';
import { contrastIssues, focusedTestId } from './a11y-helpers';
import { BRACKET, importBracket, openPage, state, viewportStats } from './helpers';
import { mockKey } from './license-helpers';

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];

async function audit(page: Page, label: string): Promise<void> {
  await page.waitForTimeout(150);
  const all = await new AxeBuilder({ page }).withTags(TAGS).disableRules(['color-contrast']).analyze();
  const contrast = await new AxeBuilder({ page }).withRules(['color-contrast']).exclude('canvas#viewport').analyze();
  const blocking = [...all.violations, ...contrast.violations].filter((v) => v.impact === 'serious' || v.impact === 'critical');
  expect(
    blocking.map((v) => `${v.impact} ${v.id}: ${v.help} ${v.nodes.map((n) => n.target.join(' ')).join(' | ')}`),
    `${label}: serious/critical axe violations`,
  ).toEqual([]);
  expect(await contrastIssues(page), `${label}: contrast`).toEqual([]);
}

const FIRST_RUN = { storageState: { cookies: [], origins: [] } };

test.describe('first-run welcome dialog', () => {
  test.use(FIRST_RUN);

  test('opens on the first start, keeps focus inside, Esc closes it and it stays closed after a reload', async ({ page }) => {
    await page.goto('/');
    const dialog = page.getByTestId('welcome-dialog');
    await expect(dialog).toBeVisible();
    await expect(dialog).toHaveAttribute('aria-modal', 'true');
    await expect(page.getByRole('dialog', { name: 'Welcome to top-op' })).toBeVisible();
    await expect(dialog).toHaveAccessibleDescription(/lightest shape that still carries your loads/);
    await expect(page.getByTestId('welcome-dialog-sample-bracket')).toBeVisible();
    await expect(page.getByTestId('welcome-dialog-sample-cantilever')).toContainText('ready to run');
    await expect(page.getByTestId('welcome-guide')).toHaveAttribute('href', /docs\/USER_GUIDE\.md$/);
    // focus starts inside and Tab cycles inside (both directions)
    expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="welcome-dialog"]'))).toBe(true);
    for (let i = 0; i < 15; i++) {
      await page.keyboard.press('Tab');
      expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="welcome-dialog"]')), `Tab ${i}`).toBe(true);
    }
    for (let i = 0; i < 4; i++) {
      await page.keyboard.press('Shift+Tab');
      expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="welcome-dialog"]'))).toBe(true);
    }
    // the hotkeys do not act behind the modal
    await page.keyboard.press('5');
    expect(await state(page, (s) => s.tool)).toBe('orbit');
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    expect(await page.evaluate(() => localStorage.getItem('topop.welcome.v1'))).toBe('seen');
    await page.reload();
    await expect(page.getByTestId('welcome')).toBeVisible(); // the start card in the viewport is still there
    await expect(page.getByTestId('welcome-dialog')).toHaveCount(0);
  });

  test('a sample opens in one click: geometry, forces, fixtures and keep-out set up, then it runs', async ({ page }) => {
    await page.goto('/');
    await page.getByTestId('welcome-dialog-sample-bracket').click();
    await expect(page.getByTestId('welcome-dialog')).toHaveCount(0);
    await expect.poll(async () => (await viewportStats(page)).designFaces).toBeGreaterThan(0);
    await expect.poll(() => state(page, (s) => Object.keys(s.meshes).length)).toBe(2); // the design body and the keep-out slot
    const doc = await state(page, (s) => ({
      name: s.project.name,
      loads: s.project.loads.length,
      supports: s.project.supports.length,
      refs: s.project.ref_models.length,
      meshes: Object.keys(s.meshes).length,
      meta: s.projectMeta?.id ?? null,
    }));
    expect(doc).toMatchObject({ name: 'L-bracket', loads: 1, supports: 1, refs: 1, meshes: 2 });
    expect(doc.meta).toMatch(/^proj-/);
    await expect(page.getByTestId('notice')).toContainText('Opened the sample "L-bracket"');
    await expect(page.getByTestId('property-manager')).toHaveAttribute('data-page', 'study');
    await page.getByTestId('p-max-iter').fill('4');
    await page.getByTestId('run-start').click();
    await expect.poll(() => state(page, (s) => s.run.status), { timeout: 30_000 }).toBe('done');
  });

  test('"Import your own model" closes the dialog and imports through the file input', async ({ page }) => {
    await page.goto('/');
    const chooser = page.waitForEvent('filechooser');
    await page.getByTestId('welcome-dialog-import').click();
    await (await chooser).setFiles(BRACKET);
    await expect(page.getByTestId('welcome-dialog')).toHaveCount(0);
    await expect.poll(async () => (await viewportStats(page)).designFaces).toBeGreaterThan(0);
  });

  for (const theme of ['light', 'dark'] as const) {
    test(`axe: welcome dialog, ${theme} theme`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem('topop.ui.theme', t), theme);
      await page.goto('/');
      await expect(page.getByTestId('welcome-dialog-sample-beam')).toBeVisible();
      await audit(page, `${theme} welcome dialog`);
    });
  }
});

test.describe('samples and help (returning user)', () => {
  test('the viewport start card and the ribbon open samples too', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByTestId('welcome-dialog')).toHaveCount(0);
    await page.getByTestId('welcome-sample-cantilever').click();
    await expect.poll(() => state(page, (s) => s.project.name)).toBe('Cantilever beam');
    await expect.poll(async () => (await viewportStats(page)).designFaces).toBeGreaterThan(0);
    expect(await state(page, (s) => [s.project.loads[0]!.selection.kind, s.project.supports[0]!.selection.kind])).toEqual(['normal', 'plane']);
    // "design" in the sample's selections was replaced by the real mesh id
    expect(await state(page, (s) => (s.project.loads[0]!.selection as { mesh_id: string }).mesh_id)).toBe(await state(page, (s) => s.project.design_mesh!.mesh_id));
    await page.getByTestId('ribbon-tab-model').click();
    await page.getByTestId('rb-samples').click();
    await expect(page.getByTestId('welcome-dialog')).toBeVisible();
    await page.getByTestId('welcome-dialog-sample-beam').click();
    await expect.poll(() => state(page, (s) => s.project.supports.length)).toBe(2);
    expect(await page.title()).toBe('Simply supported beam - top-op');
  });

  test('Help menu: keyboard opens it, arrows move, Esc returns focus; shortcuts sheet and welcome reopen', async ({ page }) => {
    await page.goto('/');
    await page.getByTestId('help-menu').focus();
    await page.keyboard.press('Enter');
    await expect(page.getByTestId('help-menu-list')).toBeVisible();
    await expect(page.getByTestId('help-menu')).toHaveAttribute('aria-expanded', 'true');
    expect(await focusedTestId(page)).toBe('help-welcome');
    await page.keyboard.press('ArrowDown');
    expect(await focusedTestId(page)).toBe('help-guide');
    await expect(page.getByTestId('help-guide')).toHaveAttribute('target', '_blank');
    await page.keyboard.press('End');
    expect(await focusedTestId(page)).toBe('help-about');
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('help-menu-list')).toHaveCount(0);
    expect(await focusedTestId(page)).toBe('help-menu');

    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    expect(await focusedTestId(page)).toBe('help-shortcuts');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeVisible();
    await expect(page.getByTestId('shortcuts-dialog')).toContainText('Fit all');
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('shortcuts-dialog')).toHaveCount(0);
    expect(await focusedTestId(page)).toBe('help-menu'); // focus back on the opener of the menu

    await page.getByTestId('help-menu').click();
    await page.getByTestId('help-welcome').click();
    await expect(page.getByTestId('welcome-dialog')).toBeVisible();
    await page.getByTestId('welcome-dialog-close').click();
    await expect(page.getByTestId('welcome-dialog')).toHaveCount(0);
  });
});

async function openAbout(page: Page): Promise<void> {
  await page.getByTestId('help-menu').click();
  await page.getByTestId('help-about').click();
  await expect(page.getByTestId('about-dialog')).toBeVisible();
}

test.describe('About and the soft licence key (mock backend)', () => {
  test('no key: non-commercial badge links to the plans; About shows version, release, links and privacy', async ({ page }) => {
    await page.goto('/');
    const badge = page.getByTestId('license-badge');
    await expect(badge).toHaveText('Non-commercial use');
    await expect(badge).toHaveAttribute('data-status', 'noncommercial');
    await expect(badge).toHaveAttribute('href', /PRICING\.md$/);
    await expect(badge).toHaveAttribute('title', /Free for non-commercial use/);
    await openAbout(page);
    await expect(page.getByRole('dialog', { name: 'About top-op' })).toBeVisible();
    await expect(page.getByTestId('about-version')).toHaveText('0.3.0');
    await expect(page.getByTestId('about-release')).toHaveText('2026-11-30');
    await expect(page.getByTestId('about-license-label')).toHaveText('Non-commercial use');
    await expect(page.getByTestId('about-pricing')).toHaveAttribute('href', /PRICING\.md$/);
    await expect(page.getByTestId('about-commercial')).toHaveAttribute('href', /COMMERCIAL-LICENSE\.md$/);
    await expect(page.getByTestId('about-dialog')).toContainText('@grint0uc');
    await expect(page.getByTestId('about-privacy')).toContainText('never leave this computer');
    await expect(page.getByTestId('about-update')).toHaveCount(0);
    await expect(page.getByTestId('license-remove')).toHaveCount(0);
    await expect(page.getByTestId('license-activate')).toBeDisabled();
  });

  test('an invalid key is refused with the reason; nothing changes and nothing is blocked', async ({ page }) => {
    await page.goto('/');
    await openAbout(page);
    await page.getByTestId('license-key').fill('hello there');
    await page.getByTestId('license-activate').click();
    await expect(page.getByTestId('license-error')).toContainText('invalid licence key: this is not a top-op licence key');
    await page.getByTestId('license-key').fill(mockKey().replace('mock-signature', 'forged'));
    await page.getByTestId('license-activate').click();
    await expect(page.getByTestId('license-error')).toContainText('signature does not verify');
    await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'noncommercial');
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('license-badge')).toHaveText('Non-commercial use');
    // the GUI keeps working as before
    await page.getByTestId('mesh-file-input').setInputFiles(BRACKET);
    await expect.poll(async () => (await viewportStats(page)).designFaces).toBeGreaterThan(0);
  });

  test('a valid key: badge shows plan and licensee, survives a reload, and can be removed', async ({ page }) => {
    await page.goto('/');
    await openAbout(page);
    // pasted keys may be wrapped over lines
    const key = mockKey({ plan: 'pro', licensee: 'Demo Co' });
    await page.getByTestId('license-key').fill(`${key.slice(0, 30)}\n${key.slice(30)}`);
    await page.getByTestId('license-activate').click();
    await expect(page.getByTestId('license-done')).toContainText('Licence key saved');
    await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'valid');
    await expect(page.getByTestId('about-license-message')).toContainText('Pro licence for Demo Co (2 seats, subscription until 2099-12-31)');
    await expect(page.getByTestId('license-key')).toHaveValue('');
    await page.getByTestId('about-dialog-close').click();
    const badge = page.getByTestId('license-badge');
    await expect(badge).toHaveText('Pro · Demo Co');
    await expect(badge).toHaveAttribute('data-status', 'valid');
    await page.reload();
    await expect(page.getByTestId('license-badge')).toHaveText('Pro · Demo Co');
    // the badge opens About, where the key can be removed
    await page.getByTestId('license-badge').click();
    await expect(page.getByTestId('about-dialog')).toBeVisible();
    await page.getByTestId('license-remove').click();
    await expect(page.getByTestId('license-done')).toContainText('removed');
    await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'noncommercial');
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('license-badge')).toHaveText('Non-commercial use');
  });

  test('expired and not-covered keys are stored and explained in the badge tooltip', async ({ page }) => {
    await page.goto('/');
    await openAbout(page);
    await page.getByTestId('license-key').fill(mockKey({ plan: 'indie', licensee: 'Solo', seats: 1, expires: '2025-01-31' }));
    await page.getByTestId('license-activate').click();
    await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'expired');
    await expect(page.getByTestId('license-done')).toContainText('does not cover this use');
    await page.keyboard.press('Escape');
    const badge = page.getByTestId('license-badge');
    await expect(badge).toHaveText('Licence expired');
    await expect(badge).toHaveAttribute('title', /expired on 2025-01-31/);
    await expect(badge).toHaveAccessibleName(/^Licence expired\. .*renewal/);

    await badge.click();
    await page.getByTestId('license-key').fill(mockKey({ kind: 'perpetual', expires: null, updates_until: '2026-06-30' }));
    await page.getByTestId('license-activate').click();
    await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'not_covered');
    await page.keyboard.press('Escape');
    await expect(badge).toHaveText('Licence: newer version');
    await expect(badge).toHaveAttribute('title', /covers versions released up to 2026-06-30/);
  });

  test('an available update is announced in About', async ({ page, context, baseURL }) => {
    await context.addCookies([{ name: 'topop_mock_update', value: '9.9.9', url: baseURL! }]);
    await page.goto('/');
    await openAbout(page);
    await expect(page.getByTestId('about-update')).toContainText('Update available: v9.9.9');
    await expect(page.getByTestId('about-update').getByRole('link')).toHaveAttribute('href', /releases/);
  });

  test('Copy diagnostics: to the clipboard, or into a selected text box when the clipboard is unavailable', async ({ page, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    await page.goto('/');
    await openAbout(page);
    await page.getByTestId('copy-diagnostics').click();
    await expect(page.getByTestId('diagnostics-status')).toContainText('copied to the clipboard');
    const copied = JSON.parse(await page.evaluate(() => navigator.clipboard.readText())) as Record<string, unknown>;
    expect(Object.keys(copied)).toEqual(expect.arrayContaining(['top_op', 'python', 'platform', 'packages', 'license', 'step_support']));
    expect(JSON.stringify(copied)).not.toContain('TOPOP1.'); // never the key itself
  });

  test('Copy diagnostics fallback', async ({ page }) => {
    await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }));
    await page.goto('/');
    await openAbout(page);
    await page.getByTestId('copy-diagnostics').click();
    await expect(page.getByTestId('diagnostics-status')).toContainText('copy the text below');
    await expect(page.getByTestId('diagnostics-text')).toHaveValue(/"top_op"/);
    expect(await focusedTestId(page)).toBe('diagnostics-text');
  });

  for (const theme of ['light', 'dark'] as const) {
    test(`axe: About with an error and diagnostics shown, and the badges, ${theme} theme`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem('topop.ui.theme', t), theme);
      await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }));
      await page.goto('/');
      await expect(page.getByTestId('license-badge')).toBeVisible();
      await audit(page, `${theme} non-commercial badge`);
      await openAbout(page);
      await page.getByTestId('license-key').fill('nope');
      await page.getByTestId('license-activate').click();
      await expect(page.getByTestId('license-error')).toBeVisible();
      await page.getByTestId('copy-diagnostics').click();
      await expect(page.getByTestId('diagnostics-text')).toBeVisible();
      await audit(page, `${theme} about`);
      await page.getByTestId('license-key').fill(mockKey({ expires: '2025-01-31' }));
      await page.getByTestId('license-activate').click();
      await expect(page.getByTestId('about-license')).toHaveAttribute('data-status', 'expired');
      await page.keyboard.press('Escape');
      await audit(page, `${theme} expired badge`);
    });
  }
});

test.describe('plain-language errors (mock backend)', () => {
  test('lost connection: plain message, Retry, technical details behind a toggle', async ({ page }) => {
    await page.goto('/');
    await page.route('**/api/meshes', (r) => r.abort('connectionrefused'));
    await page.getByTestId('mesh-file-input').setInputFiles(BRACKET);
    await expect(page.getByTestId('notice-text')).toHaveText(/^Upload failed: Lost connection to the top-op engine\. Is it still running\?/);
    await expect(page.getByTestId('notice-details')).toBeHidden();
    await page.getByTestId('notice-details-toggle').click();
    await expect(page.getByTestId('notice-details')).toContainText('TypeError');
    await page.unroute('**/api/meshes');
    await page.getByTestId('notice-retry').click();
    await expect.poll(async () => (await viewportStats(page)).designFaces).toBeGreaterThan(0);
    await expect(page.getByTestId('notice')).toHaveCount(0);
  });

  test('a plain-text 500 and an unknown file type are reworded', async ({ page }) => {
    await page.goto('/');
    await page.route('**/api/meshes', (r) => r.fulfill({ status: 500, contentType: 'text/plain', body: 'Internal Server Error' }));
    await page.getByTestId('mesh-file-input').setInputFiles(BRACKET);
    await expect(page.getByTestId('notice-text')).toContainText('The top-op engine hit an unexpected error. Help > About > Copy diagnostics');
    await page.route('**/api/meshes', (r) =>
      r.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ detail: "could not load 'txt' mesh: file_type 'txt' not supported" }) }),
    );
    await page.getByTestId('mesh-file-input').setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('hi') });
    await expect(page.getByTestId('notice-text')).toHaveText('Upload failed: top-op opens STL, STEP, 3MF, OBJ and PLY files; ".txt" is not one of them.');
  });

  test('validation messages name the user\'s items and fields, in words', async ({ page }) => {
    await page.goto('/');
    const out = await page.evaluate(async () => {
      const m = (await import('/src/api/errors.ts' as string)) as typeof import('../src/api/errors');
      const names = { loads: ['push'], supports: ['base', ''] };
      return {
        rigid: m.explainServerText(422, 'project is not runnable: supports leave 4 rigid-body mode(s) free (rank 2/6): fix more directions or a second region', names).text,
        zero: m.explainServerText(422, 'project is not runnable: load 0 resolves to zero nodes; support 1 fixes no DOF', names).text,
        pyd: m.explainValidation([
          { type: 'less_than', loc: ['body', 'params', 'volfrac'], msg: 'Input should be less than 1', ctx: { lt: 1 } },
          { type: 'extra_forbidden', loc: ['body', 'loads', 0, 'selection', 'bogus'], msg: 'Extra inputs are not permitted' },
          { type: 'missing', loc: ['body', 'key'], msg: 'Field required' },
        ]),
      };
    });
    expect(out.rigid).toBe(
      'The study is not ready to run. The fixtures do not hold the part still: it can still slide or spin (4 free motions). Tick more directions (X / Y / Z) on a fixture, or add a second fixture somewhere else.',
    );
    expect(out.zero).toContain('Force 1 "push" touches no grid nodes');
    expect(out.zero).toContain('Fixture 2 blocks no direction: tick X, Y and/or Z on it');
    expect(out.pyd.text).toBe(
      'Volume to keep (volume fraction) must be less than 1; Force 1: selection: bogus is not a setting this version of top-op knows (remove it, or update top-op); Licence key is required.',
    );
    expect(out.pyd.details).toContain('body.params.volfrac: Input should be less than 1 [less_than]');
  });

  test('an unrunnable study names the fixture to fix (the Job monitor and Details)', async ({ page }) => {
    await page.goto('/');
    await page.route('**/api/runs', (r) =>
      r.request().method() === 'POST'
        ? r.fulfill({ status: 422, contentType: 'application/json', body: JSON.stringify({ detail: 'project is not runnable: support 0 fixes no DOF' }) })
        : r.fallback(),
    );
    await page.getByTestId('welcome-sample-cantilever').click();
    await expect.poll(() => state(page, (s) => s.project.supports.length)).toBe(1);
    await page.getByTestId('run-start').click();
    await expect(page.getByTestId('run-error')).toHaveText('The study is not ready to run. Fixture 1 "fixed end x=0" blocks no direction: tick X, Y and/or Z on it.');
    await page.getByTestId('run-error-details-toggle').click();
    await expect(page.getByTestId('run-error-details')).toHaveText('project is not runnable: support 0 fixes no DOF');
  });
});

test.describe('material presets and units (labels only)', () => {
  test('a preset sets E and nu in the chosen unit system; a safety factor sets the stress limit', async ({ page }) => {
    await importBracket(page);
    await openPage(page, 'material');
    await expect(page.getByTestId('m-preset')).toHaveValue(''); // E = 1: custom
    await page.getByTestId('m-preset').selectOption('s235');
    expect(await state(page, (s) => s.project.material)).toEqual({ E: 210000, nu: 0.3 });
    await expect(page.getByTestId('m-preset')).toHaveValue('s235');
    await expect(page.getByTestId('m-preset-info')).toContainText('yield 235 MPa');
    await page.getByTestId('m-units').selectOption('m-N-Pa');
    await expect(page.getByTestId('status-bar')).toContainText('units: m · N · Pa');
    await expect(page.getByTestId('m-preset')).toHaveValue(''); // nothing is converted: 210000 Pa is not steel
    await page.getByTestId('m-preset').selectOption('al6061');
    expect(await state(page, (s) => s.project.material.E)).toBeCloseTo(68.9e9, -3);
    await page.getByTestId('m-units').selectOption('mm-N-MPa');
    await page.getByTestId('m-preset').selectOption('s355');

    await openPage(page, 'study');
    await page.getByTestId('p-safety-factor').fill('2');
    expect(await state(page, (s) => s.project.params.stress_limit)).toBeCloseTo(177.5, 6);
    await expect(page.getByTestId('p-stress-yield')).toContainText('Limit = 50 % of the Steel S355 yield strength (355 MPa)');
    await page.getByTestId('p-stress-limit').fill('');
    expect(await state(page, (s) => s.project.params.stress_limit)).toBeNull();
    // the unit system is a per-browser choice
    await page.reload();
    await page.getByTestId('mesh-file-input').setInputFiles(BRACKET);
    await expect(page.getByTestId('status-bar')).toContainText('units: mm · N · MPa');
  });
});
