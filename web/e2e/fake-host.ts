// A minimal MCP Apps host for the bridge e2e. It does what a chat host does (spec 2026-01-26): iframes the ui://
// resource on its own origin with sandbox="allow-scripts allow-same-origin" under the default CSP, answers
// ui/initialize, sends tool-input and tool-result after ui/notifications/initialized, proxies tools/call to the
// "MCP server" (here: the test, which forwards to the real top-op REST mirror) and records everything.
import { readFileSync } from 'node:fs';
import type { APIRequestContext, Page } from '@playwright/test';
import { API, VIEWER_HTML } from './helpers';

export const HOST = 'http://host.test';
export const SANDBOX = 'http://sandbox.test';
// the spec's default when the resource declares no csp (it declares none), plus object-src 'none'
export const DEFAULT_CSP =
  "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' data:; connect-src 'none'; object-src 'none'";

export interface HostOptions {
  toolResult: Record<string, unknown>;
  hostCapabilities?: Record<string, unknown>;
  theme?: 'light' | 'dark';
  hostName?: string;
  width?: number;
  height?: number;
  /** answer the first N run_progress calls with a synthetic running run (live preview without timing races) */
  fakeRunning?: number;
}

export interface ToolCall {
  name: string;
  arguments: Record<string, unknown>;
}

export interface FakeHost {
  calls: ToolCall[];
  /** requests the view made other than loading itself (must stay empty: everything goes through the host) */
  stray: string[];
  /** JSON-RPC messages the view posted to the host */
  messages: () => Promise<{ method?: string; params?: Record<string, unknown> }[]>;
}

const HOST_PAGE = `<!doctype html><html><head><meta charset="utf-8"><title>fake host</title></head>
<body style="margin:0;background:#888">
<script>
const cfg = window.__hostCfg;
const log = (window.__log = []);
const frame = document.createElement('iframe');
frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
frame.title = 'top-op viewer';
frame.style.cssText = 'border:0;display:block;width:' + cfg.width + 'px;height:' + cfg.height + 'px';
frame.src = '${SANDBOX}/viewer.html';
document.body.appendChild(frame);
const post = (m) => frame.contentWindow.postMessage({ jsonrpc: '2.0', ...m }, '*');
let mode = 'inline';
window.addEventListener('message', async (e) => {
  if (e.source !== frame.contentWindow) return;
  const msg = e.data;
  log.push(msg);
  const reply = (result) => post({ id: msg.id, result });
  switch (msg.method) {
    case 'ui/initialize':
      reply({
        protocolVersion: msg.params.protocolVersion,
        hostInfo: { name: cfg.hostName, version: 'e2e' },
        hostCapabilities: cfg.caps,
        hostContext: {
          theme: cfg.theme,
          displayMode: 'inline',
          availableDisplayModes: ['inline', 'fullscreen'],
          containerDimensions: { maxHeight: cfg.height, width: cfg.width },
          platform: 'web',
          locale: 'en-GB',
        },
      });
      break;
    case 'ui/notifications/initialized':
      post({ method: 'ui/notifications/tool-input', params: { arguments: { project_id: cfg.toolResult.structuredContent?.project_id } } });
      post({ method: 'ui/notifications/tool-result', params: cfg.toolResult });
      break;
    case 'tools/call':
      try {
        reply(await window.__callTool(msg.params.name, msg.params.arguments || {}));
      } catch (err) {
        post({ id: msg.id, error: { code: -32603, message: String(err) } });
      }
      break;
    case 'ui/update-model-context':
    case 'ui/message':
      reply({});
      break;
    case 'ui/request-display-mode':
      mode = msg.params.mode;
      if (mode === 'fullscreen') frame.style.height = '700px';
      reply({ mode });
      post({ method: 'ui/notifications/host-context-changed', params: { displayMode: mode } });
      break;
    case 'ui/notifications/size-changed':
      if (mode === 'inline' && msg.params.height) frame.style.height = Math.min(msg.params.height, cfg.height) + 'px';
      break;
    default:
      if (msg.id !== undefined && msg.method) post({ id: msg.id, error: { code: -32601, message: 'Method not found' } });
  }
});
</script></body></html>`;

const asResult = (summary: string, structured: unknown) => ({ content: [{ type: 'text', text: summary }], structuredContent: structured });

/** The MCP server side: the viewer-only tools, answered from the real REST mirror. */
function fakeProgress(runId: string, it: number) {
  const n = 6;
  const q = new Uint8Array(n * n * n);
  for (let i = 0; i < q.length; i++) q[i] = i % 3 === 0 ? 230 : 40; // every third cell solid
  return asResult('progress', {
    run_id: runId,
    project_id: '',
    status: 'running',
    outcome: null,
    message: null,
    iteration: it,
    max_iter: 10,
    last: { it, compliance: 12.5, volume: 0.3, change: 0.1 },
    compliance: [14, 12.5],
    density: { it, shape: [n, n, n], factor: 1, origin: [0, 0, 0], h: 5, data: Buffer.from(q).toString('base64') },
  });
}

async function callTool(request: APIRequestContext, name: string, a: Record<string, unknown>) {
  const pid = encodeURIComponent(String(a.project_id ?? ''));
  if (name === 'viewer_state') {
    const q = new URLSearchParams({ max_bytes: String(a.max_bytes ?? 1_500_000) });
    if (a.run_id) q.set('run_id', String(a.run_id));
    const r = await request.get(`${API}/api/projects/${pid}/viewer-state?${q}`);
    return r.ok() ? asResult('viewer state', await r.json()) : { isError: true, content: [{ type: 'text', text: await r.text() }] };
  }
  if (name === 'set_selection') {
    const r = await request.put(`${API}/api/projects/${pid}/selection`, { data: { labels: a.labels, ...(a.run_id ? { run_id: a.run_id } : {}) } });
    return r.ok() ? asResult('selection set', await r.json()) : { isError: true, content: [{ type: 'text', text: await r.text() }] };
  }
  if (name === 'run_progress') {
    const r = await request.get(`${API}/api/runs/${encodeURIComponent(String(a.run_id))}/progress?max_cells=${a.max_cells ?? 20000}`);
    return r.ok() ? asResult('progress', await r.json()) : { isError: true, content: [{ type: 'text', text: await r.text() }] };
  }
  return { isError: true, content: [{ type: 'text', text: `unknown tool ${name}` }] };
}

export async function openHost(page: Page, request: APIRequestContext, o: HostOptions): Promise<FakeHost> {
  const calls: ToolCall[] = [];
  const stray: string[] = [];
  const viewer = readFileSync(VIEWER_HTML, 'utf8');
  await page.route(`${HOST}/**`, (route) => route.fulfill({ contentType: 'text/html', body: HOST_PAGE }));
  await page.route(`${SANDBOX}/**`, (route) => {
    const url = new URL(route.request().url());
    if (url.pathname !== '/viewer.html') {
      stray.push(url.href);
      return route.abort();
    }
    return route.fulfill({ contentType: 'text/html;charset=utf-8', headers: { 'Content-Security-Policy': DEFAULT_CSP }, body: viewer });
  });
  // anything else the view might try (a CDN, the REST API) is recorded and refused
  await page.route(/^https?:\/\/(?!host\.test|sandbox\.test)/, (route) => {
    stray.push(route.request().url());
    return route.abort();
  });
  let fake = o.fakeRunning ?? 0;
  let it = 0;
  await page.exposeFunction('__callTool', async (name: string, args: Record<string, unknown>) => {
    calls.push({ name, arguments: args });
    if (name === 'run_progress' && fake > 0) {
      fake--;
      return fakeProgress(String(args.run_id), ++it);
    }
    return callTool(request, name, args);
  });
  await page.addInitScript((cfg) => {
    (window as unknown as { __hostCfg: unknown }).__hostCfg = cfg;
  }, {
    toolResult: o.toolResult,
    caps: o.hostCapabilities ?? { serverTools: {} },
    theme: o.theme ?? 'light',
    hostName: o.hostName ?? 'Claude',
    width: o.width ?? 640,
    height: o.height ?? 480,
  });
  await page.goto(`${HOST}/`);
  return {
    calls,
    stray,
    messages: () => page.evaluate(() => (window as unknown as { __log: { method?: string; params?: Record<string, unknown> }[] }).__log),
  };
}

/** structuredContent of show_model for a project (what topop/mcp_server.py returns). */
export function showModelResult(project: { id: string; name: string }, extra: Record<string, unknown> = {}) {
  const structured = {
    project_id: project.id,
    run_id: null,
    project_name: project.name,
    counts: {},
    selection: [],
    standalone: { standalone_url: `http://127.0.0.1:8765/viewer?project=${project.id}`, serve_running: true },
    tools: { state: 'viewer_state', select: 'set_selection', progress: 'run_progress' },
    ...extra,
  };
  return { content: [{ type: 'text', text: `Project ${project.name}: S1..` }], structuredContent: structured };
}
