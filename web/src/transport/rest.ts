// Standalone fallback: the viewer opened at http://127.0.0.1:<port>/viewer?project=<id>[&run=<id>] by `topop serve`,
// for MCP clients that cannot render MCP Apps (e.g. a terminal). Same payloads, from the REST mirror of the tools.
import type { RunProgress, Selection, ViewerState } from '../types';
import { type DisplayMode, type ProjectInfo, type Transport, TransportError, type TransportHandlers } from './types';

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') detail = body.detail;
    } catch {
      // not JSON: keep the status line
    }
    throw new TransportError(detail);
  }
  return (await res.json()) as T;
}

export class RestTransport implements Transport {
  readonly kind = 'standalone' as const;

  constructor(private readonly base = '') {}

  async start(h: TransportHandlers): Promise<void> {
    const q = new URLSearchParams(location.search);
    let project = q.get('project');
    const run = q.get('run');
    if (!project) {
      const list = await this.listProjects();
      project = list[0]?.id ?? null;
    }
    if (project) {
      let name: string | undefined;
      try {
        name = (await fetch(`${this.base}/api/projects/${encodeURIComponent(project)}`).then((r) => json<{ name: string }>(r))).name;
      } catch {
        // the viewer-state request reports a missing project properly
      }
      h.onModel({ project_id: project, run_id: run, ...(name ? { project_name: name } : {}) });
    }
    else h.onNotice('No projects yet. Ask the AI to load a model (e.g. "load the cantilever example"), then reload.');
    const dark = matchMedia('(prefers-color-scheme: dark)');
    h.onHostContext({ theme: dark.matches ? 'dark' : 'light', displayMode: 'fullscreen' });
    dark.addEventListener('change', (e) => h.onHostContext({ theme: e.matches ? 'dark' : 'light' }));
  }

  viewerState(projectId: string, runId: string | null, maxBytes: number): Promise<ViewerState> {
    const q = new URLSearchParams({ max_bytes: String(maxBytes) });
    if (runId) q.set('run_id', runId);
    return fetch(`${this.base}/api/projects/${encodeURIComponent(projectId)}/viewer-state?${q}`).then((r) => json<ViewerState>(r));
  }

  setSelection(projectId: string, labels: string[], runId: string | null): Promise<Selection> {
    return fetch(`${this.base}/api/projects/${encodeURIComponent(projectId)}/selection`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ labels, ...(runId ? { run_id: runId } : {}) }),
    }).then((r) => json<Selection>(r));
  }

  runProgress(runId: string, maxCells: number): Promise<RunProgress> {
    return fetch(`${this.base}/api/runs/${encodeURIComponent(runId)}/progress?max_cells=${maxCells}`).then((r) => json<RunProgress>(r));
  }

  getSelection(projectId: string): Promise<Selection> {
    return fetch(`${this.base}/api/projects/${encodeURIComponent(projectId)}/selection`).then((r) => json<Selection>(r));
  }

  async latestRun(projectId: string): Promise<{ id: string; status: string } | null> {
    const runs = await fetch(`${this.base}/api/runs`).then((r) => json<{ id: string; project_id: string; status: string; created_at: string }[]>(r));
    const mine = runs.filter((r) => r.project_id === projectId).sort((a, b) => (a.created_at < b.created_at ? 1 : -1));
    return mine[0] ? { id: mine[0].id, status: mine[0].status } : null;
  }

  async listProjects(): Promise<ProjectInfo[]> {
    const list = await fetch(`${this.base}/api/projects`).then((r) => json<ProjectInfo[]>(r));
    return [...list].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1));
  }

  canPushContext(): boolean {
    return false;
  }

  async pushContext(): Promise<void> {}

  canTell(): boolean {
    return false;
  }

  async tell(): Promise<void> {}

  canFullscreen(): boolean {
    return false;
  }

  async requestDisplayMode(_mode: DisplayMode): Promise<DisplayMode | null> {
    return null;
  }

  hostName(): string | null {
    return null;
  }
}

/** Inline in a chat host (an iframe) unless the page was opened directly or `?standalone=1` forces it. */
export function isStandalone(): boolean {
  if (new URLSearchParams(location.search).get('standalone') === '1') return true;
  try {
    return window.self === window.top;
  } catch {
    return false; // cross-origin parent: inside a host
  }
}
