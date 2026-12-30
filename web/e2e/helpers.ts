import { join } from 'node:path';
import { type APIRequestContext, expect, type Page } from '@playwright/test';

export const API = `http://127.0.0.1:${process.env.TOPOP_E2E_PORT ?? 8765}`;
export const VIEWER_HTML = join(import.meta.dirname, '..', '..', 'topop', 'server', 'viewer', 'index.html');

export interface ProjectLite {
  id: string;
  name: string;
  params: { max_iter: number } & Record<string, unknown>;
  grid: { elements_along_longest: number } & Record<string, unknown>;
  [k: string]: unknown;
}

export async function openExample(request: APIRequestContext, id: 'bracket' | 'cantilever' | 'beam'): Promise<ProjectLite> {
  const res = await request.post(`${API}/api/examples/${id}/project`);
  expect(res.ok()).toBeTruthy();
  return (await res.json()) as ProjectLite;
}

/** A small, quick run (coarse grid, few iterations); returns the run id. */
export async function startSmallRun(request: APIRequestContext, p: ProjectLite, maxIter = 12): Promise<string> {
  const body = { ...p, grid: { ...p.grid, elements_along_longest: 24 }, params: { ...p.params, max_iter: maxIter } };
  const put = await request.put(`${API}/api/projects/${p.id}`, { data: body });
  expect(put.ok(), await put.text()).toBeTruthy();
  const res = await request.post(`${API}/api/runs`, { data: { project_id: p.id } });
  expect(res.ok(), await res.text()).toBeTruthy();
  return ((await res.json()) as { id: string }).id;
}

export async function waitRunDone(request: APIRequestContext, runId: string): Promise<void> {
  await expect
    .poll(async () => ((await (await request.get(`${API}/api/runs/${runId}`)).json()) as { status: string }).status, { timeout: 90_000 })
    .toBe('done');
}

export async function serverSelection(request: APIRequestContext, projectId: string): Promise<string[]> {
  const res = await request.get(`${API}/api/projects/${projectId}/selection`);
  return ((await res.json()) as { labels: string[] }).labels;
}

export async function waitReady(page: Page): Promise<void> {
  await page.waitForFunction(() => window.__topopViewer?.ready === true, null, { timeout: 30_000 });
}

/** Page-space point of a label's 3D anchor. */
export async function anchorPoint(page: Page, label: string): Promise<{ x: number; y: number }> {
  const p = await page.evaluate((l) => window.__topopViewer!.point(l), label);
  if (!p) throw new Error(`no anchor for ${label}`);
  return { x: p.x, y: p.y };
}

export const visibleLabels = (page: Page) => page.evaluate(() => window.__topopViewer!.visibleLabels());
