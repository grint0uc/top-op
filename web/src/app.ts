// The viewer controller: loads the viewer payload through the transport, owns the selection (shared with the AI
// through set_selection, and pushed into the model context where the host supports it), the hover state, the
// entity list, the chip row and the live-run polling.
import { compressLabels, KIND_NAMES, KIND_ORDER, kindOf, num, sortLabels, toggleLabel } from './labels';
import { Scene3D, type StandardView } from './scene/Scene3D';
import type { DisplayMode, HostContextLite, Transport } from './transport/types';
import { ACTIVE_RUN, type RunProgress, type ShowModel, type ViewerState } from './types';
import { brief, describe, indexEntities, type Row } from './ui/info';
import { LabelLayer } from './ui/LabelLayer';

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

/** Payload budgets. Inline, tool results travel through the chat host, which may cap their size (Claude documents
 *  ~150k characters for model-visible results); standalone they come straight from localhost. */
const BUDGET = {
  host: { state: 140_000, cells: 20_000 },
  standalone: { state: 3_000_000, cells: 60_000 },
};
const INLINE_H = 480;
const POLL_MS = 900;

export interface ViewerDebug {
  ready: boolean;
  transport: string;
  state: ViewerState | null;
  selection: () => string[];
  /** client-space point of a label's 3D anchor (and whether its overlay label is drawn) */
  point: (label: string) => { x: number; y: number; drawn: boolean } | null;
  visibleLabels: () => string[];
  /** the entity under a client-space point */
  pick: (x: number, y: number) => string | null;
  renderCount: () => number;
  densityCells: () => number;
  loads: number;
}

declare global {
  interface Window {
    __topopViewer?: ViewerDebug;
  }
}

export class ViewerApp {
  private readonly scene: Scene3D;
  private readonly labels: LabelLayer;
  private model: ShowModel | null = null;
  private state: ViewerState | null = null;
  private rows = new Map<string, Row>();
  private selection: string[] = [];
  private hovered: string | null = null;
  private showLabels = true;
  private sendTimer = 0;
  private sendSeq = 0;
  private pollTimer = 0;
  private liveRun: string | null = null;
  private lastSelStamp: string | null = null;
  private loading: Promise<void> | null = null;
  private displayMode: DisplayMode = 'inline';
  private readonly budget: { state: number; cells: number };
  private readonly debug: ViewerDebug;

  constructor(private readonly transport: Transport) {
    this.budget = BUDGET[transport.kind === 'host' ? 'host' : 'standalone'];
    this.scene = new Scene3D($<HTMLCanvasElement>('canvas'));
    this.labels = new LabelLayer($('labels'), this.scene, (l, add) => this.toggle(l, add), (l, at) => this.hover(l, at));
    this.scene.onFrame = () =>
      this.labels.update({
        selected: new Set(this.selection),
        hovered: this.hovered,
        showAll: this.showLabels,
        shown: (l) => this.labelShown(l),
      });
    this.debug = {
      ready: false,
      transport: transport.kind,
      state: null,
      selection: () => [...this.selection],
      point: (label) => {
        const a = this.scene.anchors.get(label);
        if (!a) return null;
        const p = this.scene.project(a.pos);
        const r = this.scene.canvas.getBoundingClientRect();
        return { x: r.left + p.x, y: r.top + p.y, drawn: this.labels.visible.has(label) };
      },
      visibleLabels: () => [...this.labels.visible].sort(),
      pick: (x, y) => this.scene.pick(x, y),
      renderCount: () => this.scene.renderCount,
      densityCells: () => this.scene.densityCount(),
      loads: 0,
    };
    window.__topopViewer = this.debug;
    this.bindUi();
  }

  async start(): Promise<void> {
    try {
      await this.transport.start({
        onModel: (m) => void this.show(m),
        onHostContext: (c) => this.applyHostContext(c),
        onNotice: (t) => this.notice(t, this.state ? 'info' : 'empty'),
      });
    } catch (e) {
      this.notice(`Could not connect to the chat host: ${errText(e)}`, 'empty');
      return;
    }
    if (this.transport.kind === 'standalone') this.watchStandalone();
    const tell = $('b-tell');
    const host = this.transport.hostName();
    tell.textContent = host && /claude/i.test(host) ? 'Tell Claude' : 'Tell the AI';
    $('b-full').hidden = !this.transport.canFullscreen();
    if (!this.model) this.notice('Waiting for the model…', 'loading');
  }

  // ------------------------------------------------------------------ loading
  private async show(m: ShowModel): Promise<void> {
    const sameProject = this.model?.project_id === m.project_id;
    this.model = m;
    if (m.project_name) $('title').textContent = `· ${m.project_name}`;
    await this.reload(m.run_id ?? null);
    // the selection the AI passed to show_model (select=...) wins over a stale stored one
    if (m.selection && (m.selection.length || sameProject)) this.applySelection(m.selection.filter((l) => this.rows.has(l)));
  }

  private reload(runId: string | null = this.state?.run_id ?? this.model?.run_id ?? null): Promise<void> {
    const m = this.model;
    if (!m) return Promise.resolve();
    const run = async () => {
      this.setBusy(true);
      try {
        // a run still going has no result yet: show the part now, follow the run, load the result when it is done
        let progress: RunProgress | null = null;
        if (runId) progress = await this.transport.runProgress(runId, this.budget.cells).catch(() => null);
        const live = !!progress && ACTIVE_RUN.has(progress.status);
        const st = await this.transport.viewerState(m.project_id, live ? null : runId, this.budget.state);
        this.applyState(st);
        if (live && runId) this.followRun(runId, progress!);
      } catch (e) {
        this.notice(`Could not load the model: ${errText(e)}`, this.state ? 'info' : 'empty');
      } finally {
        this.setBusy(false);
      }
    };
    this.loading = (this.loading ?? Promise.resolve()).then(run);
    return this.loading;
  }

  private applyState(st: ViewerState): void {
    const first = !this.state;
    this.state = st;
    this.debug.state = st;
    this.debug.loads++;
    this.rows = indexEntities(st.entities);
    this.scene.load(st);
    this.labels.sync(this.rows.keys());
    if (!$('title').textContent) $('title').textContent = `· ${st.project_id}`;
    const hasResult = !!st.result;
    const resultBtn = $('t-result');
    resultBtn.hidden = !hasResult;
    this.press(resultBtn, hasResult);
    this.scene.setLayer('result', hasResult);
    $('t-density').hidden = !st.run_id;
    this.press($('t-density'), false);
    this.scene.setLayer('density', false);
    this.scene.clearDensity();
    $('density').hidden = true;
    // with a result on screen, see through the design part
    this.setGhost(hasResult);
    this.buildList();
    this.lastSelStamp = st.selection.updated_at;
    this.applySelection(st.selection.labels.filter((l) => this.rows.has(l)));
    const notes = st.budget.notes.filter((n) => !n.startsWith('bodies decimated'));
    if (st.meshes.length === 0) this.notice('This project has no design part yet.', 'empty');
    else if (notes.length) this.notice(`Simplified for display: ${notes.join('; ')}`, 'info', 6000);
    else this.clearNotice();
    $('app').dataset.state = 'ready';
    if (first) this.scene.setView('iso', false);
    this.debug.ready = true;
  }

  private setBusy(on: boolean): void {
    $('b-refresh').setAttribute('aria-busy', String(on));
  }

  // ------------------------------------------------------------------ live runs
  private followRun(runId: string, first?: RunProgress): void {
    this.liveRun = runId;
    clearTimeout(this.pollTimer);
    this.scene.setLayer('result', false);
    this.press($('t-result'), false);
    this.setGhost(true); // the voxels grow inside the part
    $('t-density').hidden = false;
    void this.setDensityOn(true, false);
    const tick = async (p?: RunProgress) => {
      if (this.liveRun !== runId) return;
      try {
        p ??= await this.transport.runProgress(runId, this.budget.cells);
      } catch (e) {
        this.progress(`Run ${runId}: ${errText(e)}`);
        this.pollTimer = window.setTimeout(() => void tick(), POLL_MS * 3);
        return;
      }
      if (p.density) this.scene.setDensity(p.density);
      const c = p.last ? ` · compliance ${num(p.last.compliance)}` : '';
      this.progress(`${p.status === 'queued' ? 'Queued' : 'Optimizing'} · iteration ${p.iteration}/${p.max_iter}${c}`);
      if (ACTIVE_RUN.has(p.status)) {
        this.pollTimer = window.setTimeout(() => void tick(), POLL_MS);
        return;
      }
      this.liveRun = null;
      this.progress(null);
      this.announce(p.message ?? `Run ${p.status}`);
      if (p.status === 'done') await this.reload(runId);
      else this.notice(p.message ?? `Run ${p.status}.`, 'info', 6000);
    };
    void tick(first);
  }

  private progress(text: string | null): void {
    const el = $('progress');
    el.hidden = !text;
    el.textContent = text ?? '';
  }

  /** Standalone only: follow runs the AI starts and selections it sets (two processes share the data dir). */
  private watchStandalone(): void {
    const t = this.transport;
    const tick = async () => {
      const m = this.model;
      if (m && document.visibilityState === 'visible') {
        try {
          if (t.latestRun && !this.liveRun) {
            const r = await t.latestRun(m.project_id);
            if (r && r.id !== this.state?.run_id) {
              if (ACTIVE_RUN.has(r.status)) this.followRun(r.id);
              else if (r.status === 'done') await this.reload(r.id);
            }
          }
          if (t.getSelection) {
            const s = await t.getSelection(m.project_id);
            if (s.updated_at && s.updated_at !== this.lastSelStamp) {
              this.lastSelStamp = s.updated_at;
              if (s.source === 'ai') this.applySelection(s.labels.filter((l) => this.rows.has(l)));
            }
          }
        } catch {
          // server restarting: try again next tick
        }
      }
      window.setTimeout(() => void tick(), 2500);
    };
    window.setTimeout(() => void tick(), 2500);
  }

  // ------------------------------------------------------------------ selection
  private toggle(label: string, add: boolean): void {
    this.setSelection(toggleLabel(this.selection, label, add));
  }

  /** A user change: draw it, then tell the server (and the host's model context) shortly after. */
  private setSelection(labels: string[]): void {
    this.applySelection(labels);
    clearTimeout(this.sendTimer);
    this.sendTimer = window.setTimeout(() => void this.sendSelection(), 200);
  }

  /** Draw a selection without sending it anywhere (initial state, or one the AI set). */
  private applySelection(labels: string[]): void {
    const next = sortLabels(labels);
    const changed = next.join() !== this.selection.join();
    this.selection = next;
    this.scene.setSelection(next);
    this.renderChips();
    for (const el of $('list').querySelectorAll<HTMLButtonElement>('.ent')) {
      el.setAttribute('aria-pressed', String(next.includes(el.dataset.label ?? '')));
    }
    if (changed) this.announce(next.length ? `Selected ${compressLabels(next)}` : 'Selection cleared');
  }

  private async sendSelection(): Promise<void> {
    const m = this.model;
    if (!m) return;
    const seq = ++this.sendSeq;
    const labels = [...this.selection];
    const run = this.state?.run_id ?? null;
    try {
      const s = await this.transport.setSelection(m.project_id, labels, run);
      if (seq === this.sendSeq) this.lastSelStamp = s.updated_at;
    } catch (e) {
      this.notice(`Could not share the selection: ${errText(e)}`, 'info', 6000);
    }
    if (this.transport.canPushContext()) {
      try {
        await this.transport.pushContext(this.contextText(labels), { project_id: m.project_id, run_id: run, selection: labels });
      } catch {
        // optional channel; the AI still reads the selection with get_selection
      }
    }
  }

  private contextText(labels: string[]): string {
    const m = this.model!;
    if (!labels.length) return `top-op viewer (project ${m.project_id}): nothing selected.`;
    const lines = labels.slice(0, 20).map((l) => {
      const r = this.rows.get(l);
      return `${l}: ${r ? describe(r) : 'unknown'}`;
    });
    if (labels.length > 20) lines.push(`… and ${labels.length - 20} more`);
    return `top-op viewer (project ${m.project_id}${this.state?.run_id ? `, run ${this.state.run_id}` : ''}): the user selected ${compressLabels(labels)}.\n${lines.join('\n')}`;
  }

  private async tell(): Promise<void> {
    if (!this.selection.length) return;
    clearTimeout(this.sendTimer);
    await this.sendSelection(); // the AI can look the labels up with get_selection
    try {
      await this.transport.tell(`In the top-op viewer I selected ${compressLabels(this.selection)}.`);
    } catch (e) {
      this.notice(errText(e), 'info', 5000);
    }
  }

  // ------------------------------------------------------------------ hover
  private hover(label: string | null, at: { x: number; y: number } | null): void {
    if (label !== this.hovered) {
      this.hovered = label;
      this.scene.setHover(label);
      for (const el of $('list').querySelectorAll<HTMLElement>('.ent.hov')) el.classList.remove('hov');
      if (label) $('list').querySelector(`.ent[data-label="${label}"]`)?.classList.add('hov');
    }
    const tip = $('tip');
    const row = label ? this.rows.get(label) : undefined;
    if (!row || !at) {
      tip.hidden = true;
      return;
    }
    tip.replaceChildren();
    const b = document.createElement('b');
    b.textContent = row.label;
    tip.append(b, describe(row));
    tip.hidden = false;
    const view = $('view');
    const vw = view.clientWidth;
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    let x = at.x + 14;
    let y = at.y + 14;
    if (x + tw > vw - 4) x = Math.max(4, at.x - tw - 10);
    if (y + th > view.clientHeight - 4) y = Math.max(4, at.y - th - 10);
    tip.style.left = `${x}px`;
    tip.style.top = `${y}px`;
  }

  private labelShown(label: string): boolean {
    switch (kindOf(label)) {
      case 'S':
        return this.scene.layerVisible('design') && !$('t-ghost').matches('[aria-pressed="true"]');
      case 'B':
        return label === 'B1' ? this.scene.layerVisible('design') : this.scene.layerVisible('bodies');
      case 'L':
      case 'F':
        return this.scene.layerVisible('markers');
      case 'R':
        return this.scene.layerVisible('result');
      default:
        return false;
    }
  }

  // ------------------------------------------------------------------ UI
  private bindUi(): void {
    const canvas = this.scene.canvas;
    let down: { x: number; y: number } | null = null;
    canvas.addEventListener('pointerdown', (e) => {
      if (e.button === 0) down = { x: e.clientX, y: e.clientY };
    });
    canvas.addEventListener('pointerup', (e) => {
      const d = down;
      down = null;
      if (!d || e.button !== 0 || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 4) return; // a drag orbits
      const label = this.scene.pick(e.clientX, e.clientY);
      const add = e.shiftKey || e.metaKey || e.ctrlKey;
      if (label) this.toggle(label, add);
      else if (!add && this.selection.length) this.setSelection([]);
    });
    let pending: PointerEvent | null = null;
    canvas.addEventListener('pointermove', (e) => {
      if (e.buttons) return;
      if (!pending) {
        requestAnimationFrame(() => {
          const ev = pending!;
          pending = null;
          const r = $('view').getBoundingClientRect();
          this.hover(this.scene.pick(ev.clientX, ev.clientY), { x: ev.clientX - r.left, y: ev.clientY - r.top });
        });
      }
      pending = e;
    });
    canvas.addEventListener('pointerleave', () => this.hover(null, null));

    for (const b of document.querySelectorAll<HTMLButtonElement>('[data-view]')) {
      b.addEventListener('click', () => this.scene.setView(b.dataset.view as StandardView));
    }
    $('b-fit').addEventListener('click', () => this.scene.fit());
    $('t-labels').addEventListener('click', (e) => {
      this.showLabels = !this.showLabels;
      this.press(e.currentTarget as HTMLElement, this.showLabels);
      this.scene.requestRender();
    });
    // the result sits inside the part and pokes through its voxel-stepped walls: a solid part and the result are
    // never shown together (Ghost off hides the result, Result on ghosts the part)
    $('t-ghost').addEventListener('click', (e) => {
      const on = !(e.currentTarget as HTMLElement).matches('[aria-pressed="true"]');
      this.setGhost(on);
      if (!on && $('t-result').matches('[aria-pressed="true"]')) {
        this.press($('t-result'), false);
        this.scene.setLayer('result', false);
      }
    });
    $('t-result').addEventListener('click', (e) => {
      const on = !(e.currentTarget as HTMLElement).matches('[aria-pressed="true"]');
      this.press(e.currentTarget as HTMLElement, on);
      this.scene.setLayer('result', on);
      if (on) this.setGhost(true);
    });
    $('t-density').addEventListener('click', (e) => void this.setDensityOn(!(e.currentTarget as HTMLElement).matches('[aria-pressed="true"]'), true));
    const thr = $<HTMLInputElement>('thr');
    thr.addEventListener('input', () => {
      const v = Number(thr.value);
      $('thr-out').textContent = v.toFixed(2);
      this.scene.setThreshold(v);
    });
    $('b-refresh').addEventListener('click', () => void this.reload(null));
    $('b-list').addEventListener('click', () => this.setList($('list').hidden));
    $('b-clear').addEventListener('click', () => this.setSelection([]));
    $('b-tell').addEventListener('click', () => void this.tell());
    $('b-full').addEventListener('click', async () => {
      const want: DisplayMode = this.displayMode === 'fullscreen' ? 'inline' : 'fullscreen';
      try {
        const got = await this.transport.requestDisplayMode(want);
        if (got) this.setDisplayMode(got);
      } catch (e) {
        this.notice(errText(e), 'info', 4000);
      }
    });
    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.selection.length && !(e.target instanceof HTMLInputElement)) this.setSelection([]);
    });
    this.setList(window.innerWidth >= 760);
  }

  private press(el: HTMLElement, on: boolean): void {
    el.setAttribute('aria-pressed', String(on));
  }

  private setGhost(on: boolean): void {
    this.press($('t-ghost'), on);
    this.scene.setDesignMode(on ? 'ghost' : 'solid');
  }

  private async setDensityOn(on: boolean, fetch: boolean): Promise<void> {
    this.press($('t-density'), on);
    $('density').hidden = !on;
    this.scene.setLayer('density', on);
    const run = this.state?.run_id;
    if (on && fetch && run && !this.liveRun) {
      try {
        const p = await this.transport.runProgress(run, this.budget.cells);
        this.scene.setDensity(p.density);
        if (!p.density) this.notice('No density field stored for this run.', 'info', 4000);
      } catch (e) {
        this.notice(`Could not load the density: ${errText(e)}`, 'info', 5000);
      }
    }
  }

  private setList(open: boolean): void {
    $('list').hidden = !open;
    this.press($('b-list'), open);
  }

  private buildList(): void {
    const st = this.state!;
    const nav = $('list');
    nav.replaceChildren();
    const byKind = { S: st.entities.surfaces, B: st.entities.bodies, L: st.entities.loads, F: st.entities.supports, R: st.entities.regions };
    for (const k of KIND_ORDER) {
      const rows = byKind[k] as Row[];
      if (!rows.length) continue;
      const h = document.createElement('h2');
      h.id = `h-${k}`;
      h.textContent = `${KIND_NAMES[k]} (${rows.length})`;
      const ul = document.createElement('ul');
      ul.setAttribute('aria-labelledby', h.id);
      for (const r of rows) {
        const li = document.createElement('li');
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'ent';
        b.dataset.label = r.label;
        b.setAttribute('aria-pressed', String(this.selection.includes(r.label)));
        b.title = describe(r);
        const tag = document.createElement('span');
        tag.className = 'tag';
        tag.textContent = r.label;
        const txt = document.createElement('span');
        txt.className = 'txt';
        txt.textContent = brief(r);
        b.append(tag, txt);
        b.addEventListener('click', () => this.toggle(r.label, true)); // the list works like checkboxes
        b.addEventListener('pointerenter', () => this.hover(r.label, null));
        b.addEventListener('pointerleave', () => this.hover(null, null));
        b.addEventListener('focus', () => this.hover(r.label, null));
        b.addEventListener('blur', () => this.hover(null, null));
        li.append(b);
        ul.append(li);
      }
      nav.append(h, ul);
    }
  }

  private renderChips(): void {
    const ul = $('chips');
    ul.replaceChildren();
    const max = 8;
    for (const l of this.selection.slice(0, max)) {
      const li = document.createElement('li');
      li.className = 'chip';
      li.dataset.label = l;
      const t = document.createElement('span');
      t.textContent = l;
      const x = document.createElement('button');
      x.type = 'button';
      x.textContent = '×';
      x.setAttribute('aria-label', `Remove ${l}`);
      x.addEventListener('click', () => this.setSelection(this.selection.filter((s) => s !== l)));
      li.append(t, x);
      ul.append(li);
    }
    if (this.selection.length > max) {
      const li = document.createElement('li');
      li.className = 'chip';
      li.textContent = `+${this.selection.length - max}`;
      ul.append(li);
    }
    const any = this.selection.length > 0;
    $('sel-empty').hidden = any;
    $('b-clear').hidden = !any;
    $('b-tell').hidden = !any || !this.transport.canTell();
  }

  private announce(text: string): void {
    $('live').textContent = text;
  }

  private noticeTimer = 0;

  private notice(text: string, state: 'info' | 'empty' | 'loading', ms = 0): void {
    const el = $('notice');
    el.textContent = text;
    el.hidden = false;
    if (state !== 'info') $('app').dataset.state = state;
    clearTimeout(this.noticeTimer);
    if (ms) this.noticeTimer = window.setTimeout(() => this.clearNotice(), ms);
  }

  private clearNotice(): void {
    $('notice').hidden = true;
  }

  // ------------------------------------------------------------------ host context
  private applyHostContext(c: HostContextLite): void {
    if (c.theme) {
      document.documentElement.dataset.theme = c.theme;
      this.scene.setTheme(c.theme === 'dark');
    }
    if (c.displayMode) this.setDisplayMode(c.displayMode);
    if (c.availableDisplayModes) $('b-full').hidden = !c.availableDisplayModes.includes('fullscreen') || this.transport.kind !== 'host';
    const dim = c.containerDimensions;
    if (dim) {
      const h = dim.height ?? Math.min(INLINE_H, dim.maxHeight ?? INLINE_H);
      document.documentElement.style.setProperty('--app-h', `${Math.max(300, Math.round(h))}px`);
    }
  }

  private setDisplayMode(mode: DisplayMode): void {
    this.displayMode = mode;
    document.documentElement.classList.toggle('mode-fullscreen', mode === 'fullscreen');
    $('b-full').textContent = mode === 'fullscreen' ? 'Collapse' : 'Expand';
    if (mode === 'fullscreen' && window.innerWidth >= 760) this.setList(true);
  }
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
