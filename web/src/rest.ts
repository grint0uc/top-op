// The viewer's only channel: the REST API of the server that serves the page at /viewer (`topop serve`, or the
// in-process server `show_model` starts in the MCP server). Routes: topop/server/routes_entities.py, plus the
// project and run lists.
import type { Revision, RunProgress, Selection, ViewerState } from './types';

export interface ProjectInfo {
  id: string;
  name: string;
  updated_at: string;
}

export class ApiError extends Error {}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') detail = body.detail;
    } catch {
      // not JSON: keep the status line
    }
    throw new ApiError(detail);
  }
  return (await res.json()) as T;
}

export class Api {
  constructor(private readonly base = '') {}

  private get<T>(path: string): Promise<T> {
    return fetch(`${this.base}${path}`).then((r) => json<T>(r));
  }

  async projectName(projectId: string): Promise<string> {
    return (await this.get<{ name: string }>(`/api/projects/${encodeURIComponent(projectId)}`)).name;
  }

  viewerState(projectId: string, runId: string | null, maxBytes: number): Promise<ViewerState> {
    const q = new URLSearchParams({ max_bytes: String(maxBytes) });
    if (runId) q.set('run_id', runId);
    return this.get<ViewerState>(`/api/projects/${encodeURIComponent(projectId)}/viewer-state?${q}`);
  }

  /** Cheap: the project's change stamp and the selection's. */
  revision(projectId: string): Promise<Revision> {
    return this.get<Revision>(`/api/projects/${encodeURIComponent(projectId)}/revision`);
  }

  getSelection(projectId: string): Promise<Selection> {
    return this.get<Selection>(`/api/projects/${encodeURIComponent(projectId)}/selection`);
  }

  setSelection(projectId: string, labels: string[], runId: string | null): Promise<Selection> {
    return fetch(`${this.base}/api/projects/${encodeURIComponent(projectId)}/selection`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ labels, ...(runId ? { run_id: runId } : {}) }),
    }).then((r) => json<Selection>(r));
  }

  runProgress(runId: string, maxCells: number): Promise<RunProgress> {
    return this.get<RunProgress>(`/api/runs/${encodeURIComponent(runId)}/progress?max_cells=${maxCells}`);
  }

  /** The newest run of a project (to pick up runs the AI starts). */
  async latestRun(projectId: string): Promise<{ id: string; status: string } | null> {
    const runs = await this.get<{ id: string; project_id: string; status: string; created_at: string }[]>('/api/runs');
    const mine = runs.filter((r) => r.project_id === projectId).sort((a, b) => (a.created_at < b.created_at ? 1 : -1));
    return mine[0] ? { id: mine[0].id, status: mine[0].status } : null;
  }

  /** Projects, most recently changed first. */
  async listProjects(): Promise<ProjectInfo[]> {
    const list = await this.get<ProjectInfo[]>('/api/projects');
    return [...list].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1));
  }
}
