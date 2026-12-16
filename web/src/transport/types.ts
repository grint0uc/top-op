// One interface, two implementations: the MCP Apps host bridge (the viewer rendered inline in a chat) and the
// standalone page served by `topop serve` at /viewer, which talks to the REST mirror of the same tools.
import type { RunProgress, Selection, ShowModel, ViewerState } from '../types';

export type DisplayMode = 'inline' | 'fullscreen' | 'pip';

/** The part of the MCP Apps host context the viewer uses (all optional: hosts send what they have). */
export interface HostContextLite {
  theme?: 'light' | 'dark';
  displayMode?: DisplayMode;
  availableDisplayModes?: DisplayMode[];
  containerDimensions?: { height?: number; maxHeight?: number; width?: number; maxWidth?: number };
  styles?: { variables?: Record<string, string | undefined>; css?: { fonts?: string } };
}

export interface TransportHandlers {
  /** show_model's structuredContent (host) or the URL / picked project (standalone). */
  onModel(model: ShowModel): void;
  onHostContext(ctx: HostContextLite): void;
  /** the host cancelled the tool call or reported a tool error */
  onNotice(text: string): void;
}

export interface ProjectInfo {
  id: string;
  name: string;
  updated_at: string;
}

export interface Transport {
  readonly kind: 'host' | 'standalone';
  start(h: TransportHandlers): Promise<void>;
  viewerState(projectId: string, runId: string | null, maxBytes: number): Promise<ViewerState>;
  setSelection(projectId: string, labels: string[], runId: string | null): Promise<Selection>;
  runProgress(runId: string, maxCells: number): Promise<RunProgress>;
  /** standalone only: the selection as stored server-side (the AI may change it via show_model(select=...)) */
  getSelection?(projectId: string): Promise<Selection>;
  /** standalone only: the newest run of a project (to pick up runs the AI starts) */
  latestRun?(projectId: string): Promise<{ id: string; status: string } | null>;
  /** standalone only: projects to choose from */
  listProjects?(): Promise<ProjectInfo[]>;
  /** host: ui/update-model-context is available (context without starting a turn) */
  canPushContext(): boolean;
  pushContext(text: string, data: Record<string, unknown>): Promise<void>;
  /** host: ui/message is available (adds a user message; only on an explicit click) */
  canTell(): boolean;
  tell(text: string): Promise<void>;
  /** host display modes the viewer may switch to */
  canFullscreen(): boolean;
  requestDisplayMode(mode: DisplayMode): Promise<DisplayMode | null>;
  /** e.g. "Claude" when the host says so, for the "Tell Claude" button */
  hostName(): string | null;
}

export class TransportError extends Error {}
