// MCP Apps mode: the same single-file viewer inside a (fake) chat host. The host speaks the spec's postMessage
// JSON-RPC; tools/call is forwarded to the real server, so the selection really lands in the data dir.
import { expect, type Frame, type Page, test } from '@playwright/test';
import { openHost, SANDBOX, showModelResult } from './fake-host';
import { anchorPoint, openExample, serverSelection, startSmallRun, visibleLabels, waitReady, waitRunDone } from './helpers';

test.use({ viewport: { width: 900, height: 760 } });

async function viewerFrame(page: Page): Promise<Frame> {
  await expect.poll(() => page.frames().some((f) => f.url().startsWith(SANDBOX))).toBe(true);
  const f = page.frames().find((x) => x.url().startsWith(SANDBOX))!;
  await waitReady(f);
  return f;
}

test('renders show_model through the host: handshake, tools/call, no network of its own', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  const host = await openHost(page, request, { toolResult: showModelResult(p) });
  const f = await viewerFrame(page);
  expect(await f.evaluate(() => window.__topopViewer!.transport)).toBe('host');

  const msgs = await host.messages();
  const init = msgs.find((m) => m.method === 'ui/initialize');
  expect(init?.params?.protocolVersion).toBe('2026-01-26');
  expect((init?.params?.appInfo as { name: string }).name).toBe('top-op viewer');
  expect((init?.params?.appCapabilities as { availableDisplayModes: string[] }).availableDisplayModes).toEqual(['inline', 'fullscreen']);
  expect(msgs.findIndex((m) => m.method === 'ui/notifications/initialized')).toBeGreaterThan(msgs.indexOf(init!));

  // geometry came through the host, within the inline budget
  const state = host.calls.find((c) => c.name === 'viewer_state');
  expect(state?.arguments.project_id).toBe(p.id);
  expect(Number(state?.arguments.max_bytes)).toBeLessThanOrEqual(150_000);
  await expect(f.locator('#title')).toHaveText('· L-bracket');
  expect((await visibleLabels(f)).filter((l) => l.startsWith('S')).length).toBeGreaterThanOrEqual(3);
  // it reported its size to the host
  expect(msgs.some((m) => m.method === 'ui/notifications/size-changed')).toBe(true);
  // self-contained under connect-src 'none': no request besides the page itself
  expect(host.stray).toEqual([]);
});

test('clicking selects: set_selection on the server, model context updated, "Tell Claude" sends one message', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  const host = await openHost(page, request, {
    toolResult: showModelResult(p),
    hostCapabilities: { serverTools: {}, updateModelContext: { text: {}, structuredContent: {} }, message: { text: {} } },
  });
  const f = await viewerFrame(page);
  const chips = f.locator('#chips .chip');

  await f.getByRole('button', { name: 'Labels' }).click();
  const s2 = await anchorPoint(page, f, 'S2');
  await page.mouse.click(s2.x, s2.y);
  await expect(chips).toHaveText(['S2×']);
  await expect.poll(() => host.calls.filter((c) => c.name === 'set_selection').map((c) => c.arguments.labels)).toContainEqual(['S2']);
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['S2']);
  await expect
    .poll(async () => (await host.messages()).filter((m) => m.method === 'ui/update-model-context').map((m) => JSON.stringify(m.params)))
    .toContainEqual(expect.stringContaining('the user selected S2'));
  const ctx = (await host.messages()).filter((m) => m.method === 'ui/update-model-context').pop()!;
  expect(ctx.params?.structuredContent).toEqual({ project_id: p.id, run_id: null, selection: ['S2'] });

  // nothing is sent as a chat message until the user asks for it
  expect((await host.messages()).some((m) => m.method === 'ui/message')).toBe(false);
  const tell = f.getByRole('button', { name: 'Tell Claude' });
  await expect(tell).toBeVisible();
  await tell.click();
  await expect.poll(async () => (await host.messages()).filter((m) => m.method === 'ui/message').length).toBe(1);
  const sent = (await host.messages()).find((m) => m.method === 'ui/message')!;
  expect(sent.params).toEqual({ role: 'user', content: [{ type: 'text', text: 'In the top-op viewer I selected S2.' }] });
  expect(host.stray).toEqual([]);
});

test('a host without message / model-context support: selection still reaches the server, no Tell button', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  const host = await openHost(page, request, { toolResult: showModelResult(p), hostName: 'Some Client' });
  const f = await viewerFrame(page);
  // 640 px wide: the entity list is a drawer behind the List button
  await f.getByRole('button', { name: 'List' }).click();
  await f.getByRole('button', { name: /^L1 / }).click();
  await expect(f.locator('#chips .chip')).toHaveText(['L1×']);
  await expect.poll(() => serverSelection(request, p.id)).toEqual(['L1']);
  await expect(f.locator('#b-tell')).toBeHidden();
  const methods = (await host.messages()).map((m) => m.method);
  expect(methods).not.toContain('ui/update-model-context');
  expect(methods).not.toContain('ui/message');
});

test('host theme, selection from the tool result, expand to fullscreen', async ({ page, request }) => {
  const p = await openExample(request, 'bracket');
  const host = await openHost(page, request, { toolResult: showModelResult(p, { selection: ['S3', 'F1'] }), theme: 'dark' });
  const f = await viewerFrame(page);
  await expect(f.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(f.locator('#chips .chip')).toHaveText(['S3×', 'F1×']);
  const expand = f.getByRole('button', { name: 'Expand' });
  await expect(expand).toBeVisible();
  await expand.click();
  await expect.poll(async () => (await host.messages()).find((m) => m.method === 'ui/request-display-mode')?.params).toEqual({ mode: 'fullscreen' });
  await expect(f.locator('html')).toHaveClass(/mode-fullscreen/);
  await expect(f.getByRole('button', { name: 'Collapse' })).toBeVisible();
});

test('a tool error result shows as a notice', async ({ page, request }) => {
  await openHost(page, request, { toolResult: { isError: true, content: [{ type: 'text', text: 'unknown project nope' }] } });
  await expect.poll(() => page.frames().some((f) => f.url().startsWith(SANDBOX))).toBe(true);
  const f = page.frames().find((x) => x.url().startsWith(SANDBOX))!;
  await expect(f.getByRole('status').filter({ hasText: 'unknown project nope' })).toBeVisible();
});

test('a run: run_progress through the host, then R# labels', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  const run = await startSmallRun(request, p, 40);
  const host = await openHost(page, request, { toolResult: showModelResult(p, { run_id: run }) });
  const f = await viewerFrame(page);
  await waitRunDone(request, run);
  await expect.poll(() => f.evaluate(() => window.__topopViewer!.state?.run_id), { timeout: 20_000 }).toBe(run);
  expect(host.calls.some((c) => c.name === 'run_progress' && c.arguments.run_id === run)).toBe(true);
  await expect.poll(async () => (await visibleLabels(f)).some((l) => l.startsWith('R'))).toBe(true);
  expect(host.stray).toEqual([]);
});

test('live run preview: progress and density voxels while running, then the result', async ({ page, request }) => {
  const p = await openExample(request, 'cantilever');
  const run = await startSmallRun(request, p, 20);
  await waitRunDone(request, run);
  // the host answers the first three run_progress calls as if the run were still going
  await openHost(page, request, { toolResult: showModelResult(p, { run_id: run }), fakeRunning: 3 });
  await expect.poll(() => page.frames().some((x) => x.url().startsWith(SANDBOX))).toBe(true);
  const f = page.frames().find((x) => x.url().startsWith(SANDBOX))!;
  await expect(f.getByRole('status').filter({ hasText: /Optimizing · iteration \d+\/10 · compliance 12\.5/ })).toBeVisible();
  await expect.poll(() => f.evaluate(() => window.__topopViewer?.densityCells() ?? 0)).toBeGreaterThan(0);
  await expect(f.getByRole('button', { name: 'Density' })).toHaveAttribute('aria-pressed', 'true');
  await expect(f.getByRole('button', { name: 'Ghost' })).toHaveAttribute('aria-pressed', 'true');
  // then the real progress says done: the result with its regions replaces the preview
  await expect.poll(() => f.evaluate(() => window.__topopViewer!.state?.run_id), { timeout: 15_000 }).toBe(run);
  await expect(f.getByRole('button', { name: 'Result' })).toHaveAttribute('aria-pressed', 'true');
  await expect(f.locator('#progress')).toBeHidden();
  await expect.poll(async () => (await visibleLabels(f)).some((l) => l.startsWith('R'))).toBe(true);
});
