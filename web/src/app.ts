// The viewer controller: loads the viewer payload over the REST API, owns the selection (shared with the AI through
// PUT /api/projects/{id}/selection; the AI reads it with get_selection), the hover state, the feature tree, the
// selection field in the status bar and the live-run polling.
import * as THREE from 'three';
import { compressLabels, KIND_NAMES, kindOf, num, sortLabels, toggleLabel } from './labels';
import type { Api } from './rest';
import { Scene3D, type StandardView } from './scene/Scene3D';
import { ACTIVE_RUN, type BodyRow, type Kind, type ModelRef, type RunProgress, type Selection, type SurfaceRow, type ViewerState } from './types';
import { icon, mountIcons } from './ui/icons';
import { cols, describe, iconFor, indexEntities, type Row } from './ui/info';
import { LabelLayer } from './ui/LabelLayer';
import { Triad } from './ui/Triad';

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

/** Payload budgets (everything comes straight from localhost). */
const BUDGET = { state: 3_000_000, cells: 60_000 };
const POLL_MS = 900;
const WATCH_MS = 2500;
/** viewer-state errors of a ?run= that is not this project's (any more) */
const RUN_GONE = /^run \S+ (not found|belongs to)/;
const NOUN: Record<Kind, [string, string]> = {
  S: ['surface', 'surfaces'],
  B: ['body', 'bodies'],
  L: ['load', 'loads'],
  F: ['support', 'supports'],
  R: ['region', 'regions'],
};

export interface ViewerDebug {
  ready: boolean;
  state: ViewerState | null;
  selection: () => string[];
  /** client-space point of a label's 3D anchor (and whether its overlay label is drawn) */
  point: (label: string) => { x: number; y: number; drawn: boolean } | null;
  visibleLabels: () => string[];
  /** a load's / support's glyphs (one per patch of its nodes): world and client-space points */
  glyphs: (label: string) => { world: [number, number, number]; x: number; y: number }[];
  /** the entity under a client-space point */
  pick: (x: number, y: number) => string | null;
  /** client-space point of a world point */
  toClient: (world: [number, number, number]) => { x: number; y: number };
  /** camera position and orbit target */
  camera: () => number[];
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
  private readonly triad: Triad;
  /** feature-tree sections the user opened (true) or closed (false), kept across reloads */
  private readonly expanded = new Map<string, boolean>();
  private model: ModelRef | null = null;
  private state: ViewerState | null = null;
  private rows = new Map<string, Row>();
  private selection: string[] = [];
  private hovered: string | null = null;
  private showLabels = true;
  private sendTimer = 0;
  private sendSeq = 0;
  private pollTimer = 0;
  private liveRun: string | null = null;
  /** The page was opened on an explicit ?run=: stay on it until a run starts after the page loaded. */
  private pinnedRun = false;
  /** Id of the project's newest run at the last watch tick (undefined before the first). */
  private newestSeen: string | null | undefined = undefined;
  private lastSelStamp: string | null = null;
  /** The last project revision the watch reloaded for: a viewer-state that keeps failing is not re-fetched every tick. */
  private triedRevision: string | null = null;
  private loading: Promise<void> | null = null;
  private readonly budget = BUDGET;
  private readonly debug: ViewerDebug;

  constructor(private readonly api: Api) {
    this.scene = new Scene3D($<HTMLCanvasElement>('canvas'));
    this.labels = new LabelLayer($('labels'), this.scene, (l, add) => this.toggle(l, add), (l, at) => this.hover(l, at));
    this.triad = new Triad(document.querySelector<SVGSVGElement>('#triad')!);
    this.scene.onFrame = () => {
      this.labels.update({
        selected: new Set(this.selection),
        hovered: this.hovered,
        showAll: this.showLabels,
        shown: (l) => this.labelShown(l),
      });
      this.triad.update(this.scene.camera);
    };
    this.debug = {
      ready: false,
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
      glyphs: (label) => {
        const r = this.scene.canvas.getBoundingClientRect();
        return this.scene.glyphPositions(label).map((w) => {
          const p = this.scene.project(w);
          return { world: [w.x, w.y, w.z], x: r.left + p.x, y: r.top + p.y };
        });
      },
      pick: (x, y) => this.scene.pick(x, y),
      camera: () => [...this.scene.camera.position.toArray(), ...this.scene.controls.target.toArray()],
      toClient: (w) => {
        const p = this.scene.project(new THREE.Vector3(...w));
        const r = this.scene.canvas.getBoundingClientRect();
        return { x: r.left + p.x, y: r.top + p.y };
      },
      renderCount: () => this.scene.renderCount,
      densityCells: () => this.scene.densityCount(),
      loads: 0,
    };
    window.__topopViewer = this.debug;
    this.bindUi();
  }

  /** /viewer?project=<id>[&run=<id>] (show_model opens that URL); no project: the most recently changed one. */
  async start(): Promise<void> {
    this.notice('Loading…', 'loading');
    const q = new URLSearchParams(location.search);
    let project = q.get('project');
    try {
      project ??= (await this.api.listProjects())[0]?.id ?? null;
    } catch (e) {
      this.notice(`Cannot reach the top-op server: ${errText(e)}`, 'empty');
      return;
    }
    if (!project) {
      this.notice('No project loaded.', 'empty');
      return;
    }
    let name: string | undefined;
    try {
      name = await this.api.projectName(project);
    } catch {
      // the viewer-state request reports a missing project properly
    }
    this.pinnedRun = !!q.get('run');
    this.watch();
    await this.show({ project_id: project, run_id: q.get('run'), ...(name ? { project_name: name } : {}) });
  }

  // ------------------------------------------------------------------ loading
  private async show(m: ModelRef): Promise<void> {
    this.model = m;
    if (m.project_name) this.setTitle(m.project_name);
    await this.reload(m.run_id ?? null);
  }

  private reload(runId: string | null = this.state?.run_id ?? this.model?.run_id ?? null): Promise<void> {
    const m = this.model;
    if (!m) return Promise.resolve();
    const run = async () => {
      this.setBusy(true);
      try {
        // a run still going has no result yet: show the part now, follow the run, load the result when it is done
        let progress: RunProgress | null = null;
        if (runId) progress = await this.api.runProgress(runId, this.budget.cells).catch(() => null);
        const live = !!progress && ACTIVE_RUN.has(progress.status);
        let st: ViewerState;
        let missing = '';
        try {
          st = await this.api.viewerState(m.project_id, live ? null : runId, this.budget.state);
        } catch (e) {
          // a stale ?run= link (run gone, other data dir): show the part and follow the latest run instead
          if (!runId || !RUN_GONE.test(errText(e))) throw e;
          missing = errText(e);
          st = await this.api.viewerState(m.project_id, null, this.budget.state);
          this.pinnedRun = false;
          this.newestSeen = undefined;
          this.model = { ...m, run_id: null };
          this.setRunParam(st.run_id);
        }
        this.applyState(st);
        if (missing) this.notice(`${cap(missing)}: showing the part.`, 'info', 8000);
        if (live && runId) this.followRun(runId, progress!);
      } catch (e) {
        this.notice(`Model not loaded: ${errText(e)}`, this.state ? 'info' : 'empty');
      } finally {
        this.setBusy(false);
      }
    };
    this.loading = (this.loading ?? Promise.resolve()).then(run);
    return this.loading;
  }

  private applyState(st: ViewerState): void {
    const prev = this.state;
    const first = !prev;
    // an edit made elsewhere (a load, a zone) on the run shown: Result / Density / Ghost stay as the user left them
    const sameView = !!prev && prev.run_id === st.run_id && !!prev.result === !!st.result;
    this.state = st;
    this.debug.state = st;
    this.debug.loads++;
    this.rows = indexEntities(st.entities);
    this.scene.load(st);
    this.labels.sync(this.rows.keys(), (l) => {
      const role = kindOf(l) === 'B' ? (this.rows.get(l) as BodyRow).role : '';
      return role === 'keep_in' ? 'keep-in' : role === 'keep_out' ? 'keep-out' : '';
    });
    if (!$('title').textContent) this.setTitle(st.project_id);
    const hasResult = !!st.result;
    const resultBtn = $('t-result');
    resultBtn.hidden = !hasResult;
    $('t-density').hidden = !st.run_id;
    if (sameView) {
      this.scene.setLayer('result', resultBtn.matches('[aria-pressed="true"]'));
    } else {
      this.press(resultBtn, hasResult);
      this.scene.setLayer('result', hasResult);
      this.press($('t-density'), false);
      this.scene.setLayer('density', false);
      this.scene.clearDensity();
      $('density').hidden = true;
      // with a result on screen, see through the design part
      this.setGhost(hasResult);
    }
    this.buildTree();
    this.lastSelStamp = st.selection.updated_at;
    this.applySelection(this.known(st.selection));
    const notes = st.budget.notes;
    if (st.meshes.length === 0) this.notice('No design part.', 'empty');
    else if (notes.length) this.notice(`Display simplified: ${notes.join('; ')}`, 'info', 12000);
    else this.clearNotice();
    $('app').dataset.state = 'ready';
    if (first) this.scene.setView('iso', false);
    this.debug.ready = true;
  }

  private setTitle(name: string): void {
    $('title').textContent = name;
    document.title = `${name} - top-op`;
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
        p ??= await this.api.runProgress(runId, this.budget.cells);
      } catch (e) {
        this.progress(`Run ${runId}: ${errText(e)}`); // the progress line keeps its last length
        this.pollTimer = window.setTimeout(() => void tick(), POLL_MS * 3);
        return;
      }
      if (p.density) this.scene.setDensity(p.density);
      const c = p.last ? ` · C ${num(p.last.compliance)}` : '';
      const frac = p.max_iter ? p.iteration / p.max_iter : 0;
      this.progress(p.status === 'queued' ? 'Queued' : `Optimizing ${p.iteration}/${p.max_iter}${c}`, frac);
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

  /** Status-bar run text and the red progress line under the top bar (`frac` 0..1; omitted: unchanged). */
  private progress(text: string | null, frac?: number): void {
    const el = $('progress');
    el.hidden = !text;
    el.textContent = text ?? '';
    const bar = $('runbar');
    bar.hidden = !text;
    const fill = bar.firstElementChild as HTMLElement;
    if (!text) fill.style.width = '0%';
    else if (frac !== undefined) fill.style.width = `${Math.round(Math.min(1, Math.max(0, frac)) * 1000) / 10}%`;
  }

  /** Selection labels this page can draw: picks whose entity is gone are dropped (the server says which). */
  private known(s: Selection): string[] {
    const stale = new Set(s.stale ?? []);
    return s.labels.filter((l) => !stale.has(l) && this.rows.has(l));
  }

  /** Follow edits, runs and selections made elsewhere (by the AI through `topop mcp`, which may share the data
   *  dir with `topop serve`): loads, supports and zones added after the page opened appear within a tick. */
  private watch(): void {
    let timer = 0;
    let busy = false;
    const tick = async () => {
      const m = this.model;
      if (m && !busy && document.visibilityState === 'visible') {
        busy = true;
        try {
          const rev = await this.api.revision(m.project_id);
          // the project changed (a load, support, zone or mesh): redraw it, the camera stays (during a live run the
          // reload at its end picks the change up)
          if (this.state && !this.liveRun && rev.revision !== this.state.revision && rev.revision !== this.triedRevision) {
            this.triedRevision = rev.revision;
            await this.reload();
          }
          if (!this.liveRun) {
            const r = await this.api.latestRun(m.project_id);
            const first = this.newestSeen === undefined;
            const fresh = !first && !!r && r.id !== this.newestSeen; // started since the last tick
            this.newestSeen = r?.id ?? null;
            // an explicitly requested run (show_model run_id=...) stays until a new run starts
            if (r && r.id !== this.state?.run_id && (fresh || (first && !this.pinnedRun))) {
              const live = ACTIVE_RUN.has(r.status);
              if (live) this.followRun(r.id);
              else if (r.status === 'done') await this.reload(r.id);
              if (live || r.status === 'done') this.setRunParam(r.id);
            }
          }
          if (rev.selection_updated_at && rev.selection_updated_at !== this.lastSelStamp) {
            const s = await this.api.getSelection(m.project_id);
            this.lastSelStamp = s.updated_at;
            if (s.source === 'ai') {
              // labels this page does not know yet (show_model select= on a newer project): reload first; during a live
              // run the reload at its end draws them (a reload now would replace the forming density)
              if (!this.liveRun && s.labels.some((l) => !this.rows.has(l))) await this.reload();
              this.applySelection(this.known(s));
            }
          }
        } catch {
          // server restarting: try again next tick
        } finally {
          busy = false;
        }
      }
      clearTimeout(timer);
      timer = window.setTimeout(() => void tick(), WATCH_MS);
    };
    timer = window.setTimeout(() => void tick(), WATCH_MS);
    // back to a hidden tab: catch up at once
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'visible') return;
      clearTimeout(timer);
      timer = window.setTimeout(() => void tick(), 50);
    });
  }

  /** Keep ?run= in the address bar in step with the run shown (null: no run, drop it). */
  private setRunParam(runId: string | null): void {
    const url = new URL(location.href);
    if (url.searchParams.get('run') === runId || !url.searchParams.has('project')) return;
    if (runId) url.searchParams.set('run', runId);
    else url.searchParams.delete('run');
    history.replaceState(history.state, '', url);
  }

  // ------------------------------------------------------------------ selection
  private toggle(label: string, add: boolean): void {
    this.setSelection(toggleLabel(this.selection, label, add));
  }

  /** A user change: draw it, then tell the server shortly after. */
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
      const s = await this.api.setSelection(m.project_id, labels, run);
      if (seq === this.sendSeq) this.lastSelStamp = s.updated_at;
    } catch (e) {
      this.notice(`Selection not sent: ${errText(e)}`, 'info', 6000);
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
    mountIcons(document);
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
          const label = this.scene.pick(ev.clientX, ev.clientY);
          canvas.style.cursor = label ? 'pointer' : '';
          this.hover(label, { x: ev.clientX - r.left, y: ev.clientY - r.top });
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
      if (on) {
        this.setGhost(true);
        // the 0.50 surface and the voxels of another threshold are never drawn inside each other
        if ($('t-density').matches('[aria-pressed="true"]')) void this.setDensityOn(false, false);
      }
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
    $('list').addEventListener('keydown', (e) => this.treeKey(e));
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
    if (on && $('t-result').matches('[aria-pressed="true"]')) {
      // the voxels replace the result surface, so the slider changes everything drawn
      this.press($('t-result'), false);
      this.scene.setLayer('result', false);
      this.setGhost(true);
    }
    const run = this.state?.run_id;
    if (on && fetch && run && !this.liveRun) {
      try {
        const p = await this.api.runProgress(run, this.budget.cells);
        this.scene.setDensity(p.density);
        if (!p.density) this.notice('No density field for this run.', 'info', 4000);
      } catch (e) {
        this.notice(`Density not loaded: ${errText(e)}`, 'info', 5000);
      }
    }
  }

  private setList(open: boolean): void {
    $('list').hidden = !open;
    this.press($('b-list'), open);
  }

  /** The feature tree: Parts (B1 with its Surfaces), Bodies, Loads, Supports, Regions; empty groups omitted. */
  private buildTree(): void {
    const st = this.state!;
    const nav = $('list');
    nav.replaceChildren();
    const e = st.entities;
    const b1 = e.bodies.find((b) => b.label === 'B1');
    const surfaces = this.section('S', KIND_NAMES.S, e.surfaces, b1 ? 1 : 0, b1 ? 'h3' : 'h2');
    if (b1) {
      const [h, ul] = this.section('P', 'Parts', [b1], 0, 'h2')!;
      if (surfaces) {
        const li = document.createElement('li');
        li.append(...surfaces);
        ul.append(li);
      }
      nav.append(h, ul);
    } else if (surfaces) {
      nav.append(...surfaces);
    }
    const rest: [Kind, Row[]][] = [
      ['B', e.bodies.filter((b) => b.label !== 'B1')],
      ['L', e.loads],
      ['F', e.supports],
      ['R', e.regions],
    ];
    for (const [k, rows] of rest) {
      const sec = this.section(k, KIND_NAMES[k], rows, 0, 'h2');
      if (sec) nav.append(...sec);
    }
  }

  /** A collapsible group: heading with a caret button, then the list of rows one level deeper. */
  private section(key: string, title: string, rows: Row[], level: number, tag: 'h2' | 'h3'): [HTMLElement, HTMLUListElement] | null {
    if (!rows.length) return null;
    // with a result on screen the surfaces start folded, so the regions are in view
    const open = this.expanded.get(key) ?? !(key === 'S' && !!this.state?.result);
    const h = document.createElement(tag);
    h.id = `h-${key}`;
    h.className = 'sec';
    h.style.setProperty('--lvl', String(level));
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.setAttribute('aria-expanded', String(open));
    btn.setAttribute('aria-controls', `g-${key}`);
    const t = document.createElement('span');
    t.className = 't';
    const n = document.createElement('span');
    n.className = 'n';
    n.textContent = `(${rows.length})`;
    t.append(`${title} `, n);
    btn.append(icon('caret'), t);
    btn.addEventListener('click', () => this.setExpanded(btn, btn.getAttribute('aria-expanded') !== 'true'));
    h.append(btn);
    const ul = document.createElement('ul');
    ul.id = `g-${key}`;
    ul.setAttribute('aria-labelledby', h.id);
    ul.hidden = !open;
    for (const r of rows) {
      const li = document.createElement('li');
      li.append(this.row(r, level + 1));
      ul.append(li);
    }
    return [h, ul];
  }

  private row(r: Row, level: number): HTMLButtonElement {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ent';
    b.dataset.label = r.label;
    b.setAttribute('aria-pressed', String(this.selection.includes(r.label)));
    b.style.setProperty('--lvl', String(level));
    b.title = describe(r);
    const ic = iconFor(r);
    const tag = document.createElement('span');
    tag.className = 'tag';
    tag.textContent = r.label;
    const { name, value } = cols(r);
    const nm = document.createElement('span');
    nm.className = 'name';
    nm.textContent = name;
    b.append(icon(ic.name, ic.cls), tag, nm);
    if (value) {
      const v = document.createElement('span');
      v.className = 'val';
      v.textContent = value;
      b.append(v);
    }
    b.addEventListener('click', () => this.toggle(r.label, true)); // the tree works like checkboxes
    b.addEventListener('pointerenter', () => this.hover(r.label, null));
    b.addEventListener('pointerleave', () => this.hover(null, null));
    b.addEventListener('focus', () => this.hover(r.label, null));
    b.addEventListener('blur', () => this.hover(null, null));
    return b;
  }

  private setExpanded(btn: HTMLElement, open: boolean): void {
    const id = btn.getAttribute('aria-controls')!;
    btn.setAttribute('aria-expanded', String(open));
    $(id).hidden = !open;
    this.expanded.set(id.slice(2), open);
  }

  /** Arrow keys in the tree (Tab still visits every row). */
  private treeKey(e: KeyboardEvent): void {
    const nav = $('list');
    const cur = document.activeElement;
    if (!(cur instanceof HTMLButtonElement) || !nav.contains(cur)) return;
    const all = [...nav.querySelectorAll<HTMLButtonElement>('button')].filter((b) => b.offsetParent !== null);
    const i = all.indexOf(cur);
    const isSec = cur.hasAttribute('aria-expanded');
    let to: HTMLButtonElement | undefined;
    switch (e.key) {
      case 'ArrowDown':
        to = all[i + 1];
        break;
      case 'ArrowUp':
        to = all[i - 1];
        break;
      case 'Home':
        to = all[0];
        break;
      case 'End':
        to = all[all.length - 1];
        break;
      case 'ArrowLeft':
        if (isSec && cur.getAttribute('aria-expanded') === 'true') this.setExpanded(cur, false);
        else {
          // to the heading of the group this row (or collapsed group) sits in
          const ul = cur.closest('li')?.closest('ul');
          to = ul ? (nav.querySelector<HTMLButtonElement>(`[aria-controls="${ul.id}"]`) ?? undefined) : undefined;
        }
        break;
      case 'ArrowRight':
        if (isSec && cur.getAttribute('aria-expanded') !== 'true') this.setExpanded(cur, true);
        break;
      default:
        return;
    }
    e.preventDefault();
    to?.focus();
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
    $('field').classList.toggle('has', any);
    $('measure').textContent = this.measure();
  }

  /** Status-bar summary of the selection: "2 surfaces · area 7574", "1 surface, 1 load". */
  private measure(): string {
    if (!this.selection.length) return 'Shift+click add · Esc clear';
    const count = new Map<Kind, number>();
    for (const l of this.selection) {
      const k = kindOf(l);
      if (k) count.set(k, (count.get(k) ?? 0) + 1);
    }
    const parts = [...count].map(([k, n]) => `${n} ${NOUN[k][n === 1 ? 0 : 1]}`);
    if (count.size === 1 && count.has('S')) {
      const area = this.selection.reduce((a, l) => a + ((this.rows.get(l) as SurfaceRow | undefined)?.area ?? 0), 0);
      return `${parts[0]} · area ${num(area)}`;
    }
    return parts.join(', ');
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

}

const cap = (t: string) => t.charAt(0).toUpperCase() + t.slice(1);

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
