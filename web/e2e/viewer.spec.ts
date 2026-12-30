// The single-file viewer served by `topop serve` at /viewer, talking to its REST API. Everything here hits the real
// server (fresh data dir).
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { contrastIssues, focusInfo } from './a11y-helpers';
import { anchorPoint, openExample, serverSelection, startSmallRun, visibleLabels, waitReady, waitRunDone } from './helpers';

test.use({ viewport: { width: 1100, height: 700 } });

test('/ redirects to the viewer, which opens the newest project', async ({ page, request }) => {
  await openExample(request, 'bracket');
  await page.goto('/');
  await expect(page).toHaveURL(/\/viewer$/);
  await waitReady(page);
  await expect(page.locator('#title')).toHaveText(/^\S/);
  expect(await page.evaluate(() => window.__topopViewer!.state!.project_id)).toMatch(/^[0-9a-f]+$/);
});

test('numbered entities: labels, list, bodies, loads and supports', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  const labels = await visibleLabels(page);
  expect(labels.filter((l) => l.startsWith('S')).length).toBeGreaterThanOrEqual(3);
  // loads and supports are always labelled (dimmed when behind the part)
  expect(labels).toEqual(expect.arrayContaining(['L1', 'F1']));
  await expect(page.locator('.lbl[data-label="S2"]')).toBeVisible();
  // the list (open at this width) has every kind the project has
  const list = page.getByRole('navigation', { name: 'Numbered entities' });
  await expect(list.getByRole('heading', { name: /^Surfaces \(\d+\)$/ })).toBeVisible();
  await expect(list.getByRole('button', { name: /^B2 Keep-out zone/ })).toBeVisible();
  await expect(list.getByRole('button', { name: /^L1 / })).toBeVisible();
  await expect(list.getByRole('button', { name: /^F1 Fixed/ })).toBeVisible();
  // a feature tree on the left: Parts > B1 + Surfaces, collapsible
  expect((await list.boundingBox())!.x).toBeLessThan((await page.locator('#view').boundingBox())!.x);
  await expect(list.getByRole('heading', { name: 'Parts (1)' })).toBeVisible();
  const surfaces = list.getByRole('button', { name: /^Surfaces \(\d+\)$/ });
  await surfaces.click();
  await expect(surfaces).toHaveAttribute('aria-expanded', 'false');
  await expect(list.getByRole('button', { name: /^S1 / })).toBeHidden();
  await surfaces.click();
  await expect(list.getByRole('button', { name: /^S1 / })).toBeVisible();
  // reference tags sit beside their anchor on a leader line, not on top of it
  await expect(page.locator('#labels .ld[data-label="L1"]')).toBeVisible();
  const tag = (await page.locator('.lbl[data-label="L1"]').boundingBox())!;
  const l1 = await anchorPoint(page, 'L1');
  const covers = l1.x >= tag.x && l1.x <= tag.x + tag.width && l1.y >= tag.y && l1.y <= tag.y + tag.height;
  expect(covers).toBe(false);
  // hover shows a tooltip with the entity's description
  await page.getByRole('button', { name: 'Labels' }).click(); // labels off: the anchor point is the canvas itself
  const s2 = await anchorPoint(page, 'S2');
  await page.mouse.move(s2.x, s2.y);
  await expect(page.getByRole('tooltip')).toContainText('S2');
  await expect(page.getByRole('tooltip')).toContainText('Plane · area');
});

test('clicking selects: canvas pick, shift-add, chips, clear; the server has the selection', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  const chips = page.locator('#chips .chip');

  // a click on the surface itself (labels off so nothing covers the anchor)
  await page.getByRole('button', { name: 'Labels' }).click();
  const s2 = await anchorPoint(page, 'S2');
  await page.mouse.click(s2.x, s2.y);
  await expect(chips).toHaveText(['S2×']);
  await expect(page.locator('#live')).toHaveText('Selected S2');
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['S2']);
  await page.getByRole('button', { name: 'Labels' }).click();

  // shift-click on a number label adds
  await page.locator('.lbl[data-label="L1"]').click({ modifiers: ['Shift'] });
  await expect(chips).toHaveText(['S2×', 'L1×']);
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['S2', 'L1']);

  // a plain click on another one replaces the selection; clicking it again deselects it
  await page.locator('.lbl[data-label="F1"]').click();
  await expect(chips).toHaveText(['F1×']);
  await page.locator('.lbl[data-label="F1"]').click();
  await expect(chips).toHaveCount(0);
  await expect.poll(() => serverSelection(request, p.id)).toEqual([]);

  // chip remove and Clear
  await page.locator('.lbl[data-label="L1"]').click();
  await page.locator('.lbl[data-label="F1"]').click({ modifiers: ['Shift'] });
  await page.getByRole('button', { name: 'Remove L1' }).click();
  await expect(chips).toHaveText(['F1×']);
  await page.getByRole('button', { name: 'Clear' }).click();
  await expect(chips).toHaveCount(0);
  await expect.poll(() => serverSelection(request, p.id)).toEqual([]);
});

test('keyboard: Tab through the entity list, Enter toggles, the change is announced', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  const s3 = page.getByRole('button', { name: /^S3 / });
  for (let i = 0; i < 40 && !(await s3.evaluate((el) => el === document.activeElement)); i++) await page.keyboard.press('Tab');
  await expect(s3).toBeFocused();
  const focus = await focusInfo(page);
  expect(focus?.visible).toBe(true);
  await page.keyboard.press('Enter');
  await expect(s3).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#live')).toHaveText('Selected S3');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter'); // S4 joins (the list works like checkboxes)
  await expect(page.locator('#chips .chip')).toHaveText(['S3×', 'S4×']);
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['S3', 'S4']);
  await page.keyboard.press('Escape');
  await expect(page.locator('#chips .chip')).toHaveCount(0);
  // arrow keys walk the tree; Left on a row goes to its group heading
  await page.keyboard.press('ArrowUp');
  await expect(s3).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(page.getByRole('button', { name: /^Surfaces \(\d+\)$/ })).toBeFocused();
});

test('a selection made by the AI (show_model select=...) shows up', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  // what topop.entities.write_selection(source="ai") writes; `topop mcp` and `topop serve` share the data dir
  const file = join(process.env.TOPOP_E2E_DATA_DIR!, 'selections', `${p.id}.json`);
  writeFileSync(file, JSON.stringify({ labels: ['S3', 'L1'], run_id: null, updated_at: new Date().toISOString(), source: 'ai' }));
  await expect(page.locator('#chips .chip')).toHaveText(['S3×', 'L1×'], { timeout: 10_000 });
});

test('an explicit ?run= stays on that run; only a run started later takes over', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  const older = await startSmallRun(request, p, 6);
  await waitRunDone(request, older);
  const newer = await startSmallRun(request, p, 2);
  await waitRunDone(request, newer);
  await page.goto(`/viewer?project=${p.id}&run=${older}`);
  await waitReady(page);
  await page.waitForTimeout(6000); // two watch ticks (2.5 s each)
  expect(await page.evaluate(() => window.__topopViewer!.state?.run_id)).toBe(older);
  expect(page.url()).toContain(`run=${older}`);
  const next = await startSmallRun(request, p, 2);
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.state?.run_id), { timeout: 60_000 }).toBe(next);
  await expect.poll(() => page.url()).toContain(`run=${next}`);
});

test('live run: density preview while it runs, then the result with R# regions and a density slider', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  const run = await startSmallRun(request, p, 40);
  await page.goto(`/viewer?project=${p.id}&run=${run}`);
  await page.waitForFunction(() => (window.__topopViewer?.loads ?? 0) >= 1);
  // either we caught it running (progress + voxels) or it already finished; both end with the result
  await waitRunDone(request, run);
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.state?.run_id), { timeout: 20_000 }).toBe(run);
  await expect.poll(async () => (await visibleLabels(page)).filter((l) => l.startsWith('R')).length).toBeGreaterThan(0);
  await expect(page.getByRole('button', { name: 'Result' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: 'Ghost' })).toHaveAttribute('aria-pressed', 'true');
  const list = page.getByRole('navigation', { name: 'Numbered entities' });
  await expect(list.getByRole('heading', { name: /^Regions \(\d+\)$/ })).toBeVisible();

  // R# selectable like everything else
  const r1 = list.getByRole('button', { name: /^R1 / });
  await r1.click();
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['R1']);

  // density voxels of the stored result, threshold slider
  await page.getByRole('button', { name: 'Density' }).click();
  await expect(page.getByLabel(/Density ≥/)).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.densityCells())).toBeGreaterThan(0);
  const before = await page.evaluate(() => window.__topopViewer!.densityCells());
  await page.getByLabel(/Density ≥/).fill('0.9');
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.densityCells())).not.toBe(before);
});

test('a run started elsewhere (by the AI) is picked up', async ({ page, request }) => {
  const p = await openExample(request, 'beam');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  expect(await page.evaluate(() => window.__topopViewer!.state!.run_id)).toBeNull();
  const run = await startSmallRun(request, p, 30);
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.state?.run_id), { timeout: 90_000 }).toBe(run);
  await expect.poll(async () => (await visibleLabels(page)).some((l) => l.startsWith('R'))).toBe(true);
});

for (const scheme of ['light', 'dark'] as const) {
  test(`accessibility (${scheme}): axe, contrast`, async ({ page, request }) => {
    await page.emulateMedia({ colorScheme: scheme });
    const p = await openExample(request, 'bracket');
    await page.goto(`/viewer?project=${p.id}`);
    await waitReady(page);
    // one light theme whatever the OS says: white page and viewport, no gradient
    const bg = await page.evaluate(() => [document.body, document.querySelector('.view')!].map((e) => getComputedStyle(e)).map((c) => c.backgroundColor + c.backgroundImage));
    expect(bg).toEqual(['rgb(255, 255, 255)none', 'rgb(255, 255, 255)none']);
    await page.locator('.lbl[data-label="L1"]').click(); // a chip and a selected label in the scan
    const axe = await new AxeBuilder({ page }).analyze();
    expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([]);
    expect(await contrastIssues(page)).toEqual([]);
    // flat CAD tags: no shadow, no pill radius
    expect(
      await page.evaluate(() =>
        [...document.querySelectorAll('.lbl')].every((e) => getComputedStyle(e).boxShadow === 'none' && parseFloat(getComputedStyle(e).borderTopLeftRadius) <= 3),
      ),
    ).toBe(true);
  });
}

test('compact size (600 x 450): list becomes a drawer, nothing overflows', async ({ page, request }) => {
  await page.setViewportSize({ width: 600, height: 450 });
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  await expect(page.getByRole('navigation', { name: 'Numbered entities' })).toBeHidden();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(overflow).toBe(false);
  // a live run fills the status bar (selection, density slider, run text): it still fits
  await page.locator('.lbl[data-label="L1"]').click();
  const footerOverflow = await page.evaluate(() => {
    document.getElementById('density')!.hidden = false;
    const pr = document.getElementById('progress')!;
    pr.hidden = false;
    pr.textContent = 'Optimizing 40/100 · C 1234';
    const f = document.querySelector('footer')!;
    return f.scrollWidth > f.clientWidth;
  });
  expect(footerOverflow).toBe(false);
  await page.getByRole('button', { name: 'List' }).click();
  await expect(page.getByRole('navigation', { name: 'Numbered entities' })).toBeVisible();
  expect((await visibleLabels(page)).length).toBeGreaterThan(2);
});

test('labels move to a visible part of their entity: bolt holes from the top, long members in iso', async ({ page, request }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  // the vertical holes of the base plate: their centroid is on the axis, inside the hole
  const holes = await page.evaluate(() =>
    window.__topopViewer!.state!.entities.surfaces
      .filter((s) => s.kind === 'cylinder' && !!s.axis && Math.abs(s.axis[2]) > 0.99)
      .map((s) => s.label),
  );
  expect(holes.length).toBeGreaterThanOrEqual(4);
  await page.locator('[data-view="top"]').click();
  const missing = async (labels: string[]) => {
    const seen = new Set(await visibleLabels(page));
    return labels.filter((l) => !seen.has(l));
  };
  await expect.poll(() => missing(holes), { timeout: 10_000 }).toEqual([]);

  // after a run: the longest members (R1-R3: the legs to the bolt bosses and the arm to the pin eye; the
  // keep-ins are B# bodies, not regions) are labelled in the default iso view
  const run = await startSmallRun(request, p, 40);
  await waitRunDone(request, run);
  await page.goto(`/viewer?project=${p.id}&run=${run}`);
  await waitReady(page);
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.state?.run_id), { timeout: 20_000 }).toBe(run);
  const longest = await page.evaluate(() => window.__topopViewer!.state!.entities.regions.slice(0, 3).map((r) => r.label));
  expect(longest).toEqual(['R1', 'R2', 'R3']);
  await expect.poll(() => missing(longest), { timeout: 10_000 }).toEqual([]);
});

test('a support on two bolt holes draws a fixture on each hole, not one between them', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  const { f1, holes } = await page.evaluate(() => {
    const e = window.__topopViewer!.state!.entities;
    const f = e.supports.find((s) => s.label === 'F1')!;
    return { f1: f, holes: e.surfaces.filter((s) => f.targets.includes(s.label)) };
  });
  expect(holes).toHaveLength(2);
  expect(f1.anchors).toHaveLength(2);
  const glyphs = await page.evaluate(() => window.__topopViewer!.glyphs('F1'));
  expect(glyphs).toHaveLength(2);
  // each fixture triangle stands in one of the two bores (within a grid cell of its bbox)
  const inBox = (w: number[], b: number[][]) => w.every((v, k) => v >= b[0]![k]! - 2 && v <= b[1]![k]! + 2);
  for (const h of holes) expect(glyphs.some((g) => inBox(g.world, h.bbox))).toBe(true);
  // one tag for the support, on its first fixture
  await expect(page.locator('.lbl[data-label="F1"]')).toHaveCount(1);
  // the load on the single pin bore keeps a single arrow
  expect(await page.evaluate(() => window.__topopViewer!.glyphs('L1').length)).toBe(1);
});

test('loads and supports added while the page is open appear without a reload; the camera stays', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  const list = page.getByRole('navigation', { name: 'Numbered entities' });
  await expect(list.getByRole('button', { name: /^L1 / })).toBeVisible();
  const camera = () => page.evaluate(() => window.__topopViewer!.camera());
  const iso = await camera();
  await page.locator('[data-view="top"]').click();
  const settled = async () => {
    const a = await camera();
    await page.waitForTimeout(300);
    return JSON.stringify(a) !== JSON.stringify(iso) && JSON.stringify(a) === JSON.stringify(await camera());
  };
  await expect.poll(settled).toBe(true); // the view animation has ended
  const before = await camera();
  const loads = await page.evaluate(() => window.__topopViewer!.loads);
  // what add_load / add_support do from `topop mcp`: a new project revision
  const cur = (await (await request.get(`/api/projects/${p.id}`)).json()) as { loads: { id: string }[]; supports: { id: string }[] };
  const body = {
    ...cur,
    loads: [...cur.loads, { ...cur.loads[0]!, id: 'load-extra', name: 'extra' }],
    supports: [...cur.supports, { ...cur.supports[0]!, id: 'support-extra', name: 'extra' }],
  };
  expect((await request.put(`/api/projects/${p.id}`, { data: body })).ok()).toBeTruthy();
  await expect(list.getByRole('button', { name: /^L2 / })).toBeVisible({ timeout: 6_000 });
  await expect(list.getByRole('button', { name: /^F2 / })).toBeVisible();
  expect(await page.evaluate(() => window.__topopViewer!.loads)).toBe(loads + 1);
  expect(await camera()).toEqual(before); // same view
  // no change: no reload on later ticks
  await page.waitForTimeout(3000);
  expect(await page.evaluate(() => window.__topopViewer!.loads)).toBe(loads + 1);
});

test('add_load then show_model(select=) in the same watch tick: the page reloads, then shows the pick', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  const cur = (await (await request.get(`/api/projects/${p.id}`)).json()) as { loads: { id: string }[] };
  const body = { ...cur, loads: [...cur.loads, { ...cur.loads[0]!, id: 'load-ai', name: 'ai' }] };
  // show_model(select="L2") right after add_load: the project and the selection change in the same tick
  expect((await request.put(`/api/projects/${p.id}`, { data: body })).ok()).toBeTruthy();
  const file = join(process.env.TOPOP_E2E_DATA_DIR!, 'selections', `${p.id}.json`);
  writeFileSync(file, JSON.stringify({ labels: ['L2'], keys: { L2: 'L:load-ai' }, run_id: null, updated_at: new Date().toISOString(), source: 'ai' }));
  await expect(page.locator('#chips .chip')).toHaveText(['L2×'], { timeout: 8_000 });
});

test('an AI pick of a load added during a live run keeps the forming density; the load shows when the run ends', async ({ page, request }) => {
  test.setTimeout(90_000);
  const p = await openExample(request, 'cantilever');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  // a run that cannot converge within the test: it is cancelled below
  // (grid 48 + heaviside: the plateau stop comes after 100+ s, not ~15 s as at grid 32 without projection)
  const long = { ...p, grid: { ...p.grid, elements_along_longest: 48 }, params: { ...p.params, max_iter: 2000, tol: 1e-12, heaviside: true } };
  expect((await request.put(`/api/projects/${p.id}`, { data: long })).ok()).toBeTruthy();
  const res = await request.post('/api/runs', { data: { project_id: p.id } });
  expect(res.ok(), await res.text()).toBeTruthy();
  const run = ((await res.json()) as { id: string }).id;
  const density = page.getByRole('button', { name: 'Density' });
  await expect(density).toHaveAttribute('aria-pressed', 'true', { timeout: 15_000 });
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.densityCells()), { timeout: 30_000 }).toBeGreaterThan(0);
  const loads = await page.evaluate(() => window.__topopViewer!.loads);
  // add_load + show_model(select="L2") from `topop mcp` while the run goes on: the page does not know L2 yet
  const cur = (await (await request.get(`/api/projects/${p.id}`)).json()) as { loads: { id: string }[] };
  const body = { ...cur, loads: [...cur.loads, { ...cur.loads[0]!, id: 'load-live', name: 'live' }] };
  expect((await request.put(`/api/projects/${p.id}`, { data: body })).ok()).toBeTruthy();
  const file = join(process.env.TOPOP_E2E_DATA_DIR!, 'selections', `${p.id}.json`);
  writeFileSync(file, JSON.stringify({ labels: ['L2'], keys: { L2: 'L:load-live' }, run_id: null, updated_at: new Date().toISOString(), source: 'ai' }));
  await page.waitForTimeout(3 * 2500); // a few watch ticks
  const status = ((await (await request.get(`/api/runs/${run}`)).json()) as { status: string }).status;
  expect(status).toBe('running'); // the run outlived the ticks, so the page had to hold back
  expect(await page.evaluate(() => window.__topopViewer!.loads)).toBe(loads); // no reload mid-run
  await expect(density).toHaveAttribute('aria-pressed', 'true');
  expect(await page.evaluate(() => window.__topopViewer!.densityCells())).toBeGreaterThan(0);
  await expect(page.locator('#progress')).toContainText('Optimizing');
  // the run ends: the page catches up with the edit and draws the pick
  expect((await request.post(`/api/runs/${run}/cancel`)).ok()).toBeTruthy();
  await expect(page.locator('#chips .chip')).toHaveText(['L2×'], { timeout: 15_000 });
});

test('a pick whose entity was removed is not shown on another one', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  const cur = (await (await request.get(`/api/projects/${p.id}`)).json()) as { loads: { id: string }[] };
  const two = { ...cur, loads: [...cur.loads, { ...cur.loads[0]!, id: 'load-b', name: 'b' }] };
  expect((await request.put(`/api/projects/${p.id}`, { data: two })).ok()).toBeTruthy();
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  await page.getByRole('navigation', { name: 'Numbered entities' }).getByRole('button', { name: /^L1 / }).click();
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['L1']);
  // L1 removed elsewhere: "b" becomes L1, but the pick was the other load
  const now = (await (await request.get(`/api/projects/${p.id}`)).json()) as { loads: { id: string }[] };
  expect((await request.put(`/api/projects/${p.id}`, { data: { ...now, loads: now.loads.slice(1) } })).ok()).toBeTruthy();
  await expect(page.locator('#chips .chip')).toHaveCount(0, { timeout: 8_000 });
  const sel = (await (await request.get(`/api/projects/${p.id}/selection`)).json()) as { labels: string[]; stale: string[] };
  expect(sel).toMatchObject({ labels: [], stale: ['L1'] });
});

test('an unknown ?run= shows the part with a notice and follows the latest run', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}&run=nope`);
  await waitReady(page);
  await expect(page.locator('#notice')).toContainText('Run nope not found: showing the part');
  expect(await page.evaluate(() => window.__topopViewer!.state!.meshes.length)).toBeGreaterThan(0);
  expect(page.url()).not.toContain('run=');
  await expect(page.getByRole('navigation', { name: 'Numbered entities' }).getByRole('button', { name: /^L1 / })).toBeVisible();
});

test('clicking a drawn glyph or zone picks it, not the wall behind', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  await page.goto(`/viewer?project=${p.id}`);
  await waitReady(page);
  await page.getByRole('button', { name: 'Labels' }).click(); // nothing over the canvas
  // a few pixels round the middle of each glyph (the arrow shaft, the fixture triangle)
  const around = async (label: string) =>
    page.evaluate((l) => {
      const v = window.__topopViewer!;
      const e = v.state!.entities;
      const [lo, hi] = v.state!.bbox!;
      const diag = Math.hypot(...[0, 1, 2].map((k) => hi[k]! - lo[k]!));
      const load = e.loads.find((x) => x.label === l);
      const sup = e.supports.find((x) => x.label === l);
      // half way up the glyph: back along the force from an arrow's tip, out along the normal from a fixture's point
      const dir = load ? load.direction.map((c) => -c * diag * 0.06) : (sup!.normal ?? [0, 0, 1]).map((c) => c * diag * 0.02); // the viewer's default
      const out: string[] = [];
      for (const g of v.glyphs(l)) {
        const c = v.toClient(g.world.map((w, k) => w + dir[k]!) as [number, number, number]);
        for (const dx of [-2, 0, 2]) for (const dy of [-2, 0, 2]) out.push(v.pick(c.x + dx, c.y + dy) ?? '');
      }
      return out;
    }, label);
  for (const l of ['L1', 'F1']) {
    const hits = await around(l);
    expect(hits.filter((h) => h === l).length, `${l}: ${hits.join(' ')}`).toBeGreaterThan(hits.length / 2);
  }
  // the keep-out slot B2 runs through the plate: where it sticks out it is drawn in front of the plate, and wins
  const b2 = await page.evaluate(() => {
    const v = window.__topopViewer!;
    const [lo, hi] = v.state!.entities.bodies.find((x) => x.label === 'B2')!.bbox!;
    const pts = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => v.toClient([(i & 1 ? hi : lo)[0]!, (i & 2 ? hi : lo)[1]!, (i & 4 ? hi : lo)[2]!]));
    const [x0, x1] = [Math.min(...pts.map((p) => p.x)), Math.max(...pts.map((p) => p.x))];
    const [y0, y1] = [Math.min(...pts.map((p) => p.y)), Math.max(...pts.map((p) => p.y))];
    const hits: { x: number; y: number }[] = [];
    for (let i = 0; i <= 16; i++)
      for (let j = 0; j <= 16; j++) {
        const x = x0 + ((x1 - x0) * i) / 16;
        const y = y0 + ((y1 - y0) * j) / 16;
        if (v.pick(x, y) === 'B2') hits.push({ x, y });
      }
    return hits;
  });
  expect(b2.length).toBeGreaterThan(5);
  const at = b2[Math.floor(b2.length / 2)]!;
  await page.mouse.click(at.x, at.y);
  await expect(page.locator('#chips .chip')).toHaveText(['B2×']);
});

test('density view: replaces the result (one threshold on screen) and never uses the support colour', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  const run = await startSmallRun(request, p, 8);
  await waitRunDone(request, run);
  await page.goto(`/viewer?project=${p.id}&run=${run}`);
  await waitReady(page);
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.state?.result != null)).toBe(true);
  const result = page.getByRole('button', { name: 'Result' });
  const density = page.getByRole('button', { name: 'Density' });
  await expect(result).toHaveAttribute('aria-pressed', 'true');
  await density.click();
  await expect(density).toHaveAttribute('aria-pressed', 'true');
  await expect(result).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('#density')).toHaveAttribute('title', /export.*0\.50/);
  // an edit made elsewhere (add_load from `topop mcp`) redraws the part but keeps the density view and its voxels
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.densityCells())).toBeGreaterThan(0);
  const loads = await page.evaluate(() => window.__topopViewer!.loads);
  const cur = (await (await request.get(`/api/projects/${p.id}`)).json()) as { loads: { id: string }[] };
  const body = { ...cur, loads: [...cur.loads, { ...cur.loads[0]!, id: 'load-more', name: 'more' }] };
  expect((await request.put(`/api/projects/${p.id}`, { data: body })).ok()).toBeTruthy();
  await expect.poll(() => page.evaluate(() => window.__topopViewer!.loads), { timeout: 8_000 }).toBe(loads + 1);
  await expect(density).toHaveAttribute('aria-pressed', 'true');
  await expect(result).toHaveAttribute('aria-pressed', 'false');
  expect(await page.evaluate(() => window.__topopViewer!.densityCells())).toBeGreaterThan(0);
  await result.click();
  await expect(density).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('#density')).toBeHidden();
});
