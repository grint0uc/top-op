// MCP Apps bridge (extension io.modelcontextprotocol/ui, spec 2026-01-26) through the official app-side SDK.
// The host renders this page in a sandboxed iframe and proxies tools/call to the top-op MCP server. Nothing here
// touches the network: the host's default CSP (connect-src 'none') applies.
import { App, applyHostFonts, applyHostStyleVariables } from '@modelcontextprotocol/ext-apps';
import type { RunProgress, Selection, ShowModel, ViewerState } from '../types';
import { type DisplayMode, type HostContextLite, type Transport, TransportError, type TransportHandlers } from './types';

export const APP_VERSION = '0.3.0';

interface ToolResultLike {
  content?: unknown[];
  structuredContent?: Record<string, unknown>;
  isError?: boolean;
}

function textOf(r: ToolResultLike): string {
  for (const c of r.content ?? []) {
    const block = c as { type?: string; text?: string };
    if (block.type === 'text' && typeof block.text === 'string') return block.text;
  }
  return '';
}

export class HostTransport implements Transport {
  readonly kind = 'host' as const;
  private readonly app = new App(
    { name: 'top-op viewer', version: APP_VERSION },
    { availableDisplayModes: ['inline', 'fullscreen'] },
    { autoResize: true, webMcpBridge: false },
  );
  private tools = { state: 'viewer_state', select: 'set_selection', progress: 'run_progress' };

  async start(h: TransportHandlers): Promise<void> {
    // the one-shot notifications (tool-input, tool-result) may arrive right after the handshake:
    // register every handler before connect()
    this.app.ontoolresult = (r) => {
      const res = r as ToolResultLike;
      if (res.isError) {
        h.onNotice(textOf(res) || 'The tool reported an error.');
        return;
      }
      const sc = res.structuredContent as Partial<ShowModel> | undefined;
      if (sc && typeof sc.project_id === 'string') {
        if (sc.tools) this.tools = { ...this.tools, ...sc.tools } as typeof this.tools;
        h.onModel({ ...sc, project_id: sc.project_id, run_id: sc.run_id ?? null });
      } else {
        h.onNotice(textOf(res) || 'No model to show yet.');
      }
    };
    this.app.ontoolinput = () => {};
    this.app.ontoolcancelled = (p) => h.onNotice(`Cancelled${p.reason ? `: ${p.reason}` : ''}.`);
    const context = (ctx: HostContextLite) => {
      const vars = ctx.styles?.variables;
      if (vars) applyHostStyleVariables(vars as Parameters<typeof applyHostStyleVariables>[0]);
      if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
      h.onHostContext(ctx);
    };
    this.app.onhostcontextchanged = (ctx) => context(ctx as HostContextLite);
    this.app.onteardown = async () => ({});
    await this.app.connect();
    const ctx = this.app.getHostContext();
    if (ctx) context(ctx as HostContextLite);
  }

  private async call<T>(name: string, args: Record<string, unknown>): Promise<T> {
    const r = (await this.app.callServerTool({ name, arguments: args })) as ToolResultLike;
    if (r.isError) throw new TransportError(textOf(r) || `${name} failed`);
    // the viewer tools put their payload only in structuredContent (the text is a one-line summary)
    if (!r.structuredContent) throw new TransportError(`${name}: the chat host did not pass the structured result`);
    return r.structuredContent as T;
  }

  viewerState(projectId: string, runId: string | null, maxBytes: number): Promise<ViewerState> {
    return this.call(this.tools.state, { project_id: projectId, ...(runId ? { run_id: runId } : {}), max_bytes: maxBytes });
  }

  setSelection(projectId: string, labels: string[], runId: string | null): Promise<Selection> {
    return this.call(this.tools.select, { project_id: projectId, labels, ...(runId ? { run_id: runId } : {}) });
  }

  runProgress(runId: string, maxCells: number): Promise<RunProgress> {
    return this.call(this.tools.progress, { run_id: runId, max_cells: maxCells });
  }

  canPushContext(): boolean {
    return !!this.app.getHostCapabilities()?.updateModelContext;
  }

  async pushContext(text: string, data: Record<string, unknown>): Promise<void> {
    const caps = this.app.getHostCapabilities()?.updateModelContext;
    if (!caps) return;
    await this.app.updateModelContext({
      content: [{ type: 'text', text }],
      ...(caps.structuredContent ? { structuredContent: data } : {}),
    });
  }

  canTell(): boolean {
    return !!this.app.getHostCapabilities()?.message;
  }

  async tell(text: string): Promise<void> {
    const r = await this.app.sendMessage({ role: 'user', content: [{ type: 'text', text }] });
    if (r.isError) throw new TransportError('The host did not accept the message.');
  }

  canFullscreen(): boolean {
    const modes = this.app.getHostContext()?.availableDisplayModes;
    return !!modes?.includes('fullscreen');
  }

  async requestDisplayMode(mode: DisplayMode): Promise<DisplayMode | null> {
    const r = await this.app.requestDisplayMode({ mode });
    return (r.mode as DisplayMode | undefined) ?? null;
  }

  hostName(): string | null {
    return this.app.getHostVersion()?.name ?? null;
  }
}
