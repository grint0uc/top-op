// The 3D side of the viewer: one vanilla three.js scene with the design part (B1) split into numbered surface
// patches (S#), reference bodies and keep-in / keep-out zones (B2..), load arrows (L#) and support pins (F#), the
// optimized result coloured by region (R#) and a live density preview. Renders on demand (only when dirty).
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { b64bytes, b64f32, b64u32, kindOf, numOf } from '../labels';
import type { DensityPreview, LoadRow, MeshPart, SupportRow, SurfaceRow, Vec3, ViewerState } from '../types';
import { PALETTE, type Palette, densityColor, mix, regionColor, surfaceColor } from './colors';

export type StandardView = 'iso' | 'top' | 'front' | 'right';
export type DesignMode = 'solid' | 'ghost' | 'hidden';

/** Camera direction (target -> camera) and up vector; Z is up (the engineering convention the GUI used). */
const VIEWS: Record<StandardView, { dir: Vec3; up: Vec3 }> = {
  iso: { dir: [1, -1.2, 0.8], up: [0, 0, 1] },
  front: { dir: [0, -1, 0], up: [0, 0, 1] },
  right: { dir: [1, 0, 0], up: [0, 0, 1] },
  top: { dir: [0, -1e-4, 1], up: [0, 0, 1] }, // a hair off vertical so OrbitControls keeps orbiting about Z
};

const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;

export interface AnchorPoint {
  pos: THREE.Vector3;
  /** outward normal for the facing test (surfaces / regions), null = always facing */
  normal: THREE.Vector3 | null;
}

export interface Anchor extends AnchorPoint {
  label: string;
  /** places the label may sit, best first; the first one facing the camera and not hidden wins (pos/normal) */
  candidates?: AnchorPoint[];
}

/** How many places on an entity the label may move between (the occlusion pass tries them in order). */
const ANCHOR_CANDIDATES = 8;

interface PickTarget {
  object: THREE.Object3D;
  /** marker: a load / support glyph (drawn on top); zone: a B# body; solid / clear: the part, the result */
  slot: 'marker' | 'zone' | 'solid' | 'clear';
  label: (faceIndex: number | undefined) => string | null;
  /** markers: how far behind a surface they still win (world units) */
  reach?: number;
}

/** How far behind the surface in front a glyph still takes the click (fraction of the model diagonal): its x-ray
 *  copy is what the user sees there, e.g. a fixture inside a bolt bore, an arrow pulling inside a pin eye. Farther
 *  back (a glyph on the far side of the part) the surface wins. */
const MARKER_REACH = { L: 0.25, F: 0.08 };
/** A zone hugging the part (a keep-in ring round a boss, a cap on a face) wins within this of the part's hit. */
const ZONE_REACH = 0.005;

const HATCH_VERT = /* glsl */ `
  #include <common>
  #include <logdepthbuf_pars_vertex>
  void main() {
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    #include <logdepthbuf_vertex>
  }`;
// screen-space diagonal stripes: keep-in / keep-out zones read as "zones", not as parts
const HATCH_FRAG = /* glsl */ `
  uniform vec3 color;
  uniform float opacity;
  #include <logdepthbuf_pars_fragment>
  void main() {
    #include <logdepthbuf_fragment>
    float s = mod(gl_FragCoord.x + gl_FragCoord.y, 9.0);
    float a = s < 3.0 ? opacity * 2.2 : opacity * 0.6;
    gl_FragColor = vec4(color, min(a, 0.85));
    #include <colorspace_fragment>
  }`;

function hatchMaterial(hex: number): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    uniforms: { color: { value: new THREE.Color(hex) }, opacity: { value: 0.22 } },
    vertexShader: HATCH_VERT,
    fragmentShader: HATCH_FRAG,
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
}

/** Indexed geometry from a viewer-state mesh part. */
function indexedGeometry(part: MeshPart): THREE.BufferGeometry {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(b64f32(part.positions), 3));
  g.setIndex(new THREE.BufferAttribute(b64u32(part.indices), 1));
  return g;
}

/** Non-indexed copy (one vertex triple per triangle) so each face can carry its own colour; flat normals. */
function faceGeometry(indexed: THREE.BufferGeometry): THREE.BufferGeometry {
  const g = indexed.toNonIndexed();
  g.computeVertexNormals();
  g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(g.attributes.position!.count * 3), 3));
  return g;
}

/**
 * Per label number: candidate label anchors on the entity's own triangles. The first is the triangle whose centre is
 * closest to `target(n)`; the rest spread over the entity (farthest-point sampling of triangle centres), so a hole,
 * a long member or a surface whose middle is hidden still has a visible place for its number.
 */
function anchorsFromTriangles(
  g: THREE.BufferGeometry,
  labelOf: Uint32Array,
  target: (n: number) => Vec3 | null,
  offset: number,
): Map<number, AnchorPoint[]> {
  const pos = g.attributes.position!.array as Float32Array;
  const nrm = g.attributes.normal!.array as Float32Array;
  const tris = new Map<number, number[]>();
  for (let t = 0; t < labelOf.length; t++) {
    const n = labelOf[t]!;
    if (!n) continue;
    let list = tris.get(n);
    if (!list) tris.set(n, (list = []));
    list.push(t);
  }
  const centre = (t: number, k: number) => (pos[t * 9 + k]! + pos[t * 9 + 3 + k]! + pos[t * 9 + 6 + k]!) / 3;
  const d2 = (t: number, c: Vec3) => (centre(t, 0) - c[0]) ** 2 + (centre(t, 1) - c[1]) ** 2 + (centre(t, 2) - c[2]) ** 2;
  const out = new Map<number, AnchorPoint[]>();
  for (const [n, list] of tris) {
    const c = target(n);
    if (!c) continue;
    let first = list[0]!;
    let bestD = Infinity;
    for (const t of list) {
      const d = d2(t, c);
      if (d < bestD) [bestD, first] = [d, t];
    }
    const picked = [first];
    const minD = new Float64Array(list.length).fill(Infinity);
    while (picked.length < Math.min(ANCHOR_CANDIDATES, list.length)) {
      const last = picked[picked.length - 1]!;
      const lc: Vec3 = [centre(last, 0), centre(last, 1), centre(last, 2)];
      let far = -1;
      let farD = 0;
      for (let i = 0; i < list.length; i++) {
        minD[i] = Math.min(minD[i]!, d2(list[i]!, lc));
        if (minD[i]! > farD) [farD, far] = [minD[i]!, i];
      }
      if (far < 0 || farD < offset * offset) break; // the rest is within a hair of what we have
      picked.push(list[far]!);
    }
    out.set(
      n,
      picked.map((t) => {
        const o = t * 9;
        const normal = new THREE.Vector3(nrm[o]!, nrm[o + 1]!, nrm[o + 2]!).normalize();
        const p = new THREE.Vector3(centre(t, 0), centre(t, 1), centre(t, 2)).addScaledVector(normal, offset);
        return { pos: p, normal };
      }),
    );
  }
  return out;
}

/**
 * Corner -> shared vertex id for a non-indexed geometry (positions quantised to `q`), so triangles that touch can be
 * found whatever the source mesh's indexing.
 */
function weld(g: THREE.BufferGeometry, q: number): { corner: Uint32Array; n: number } {
  const pos = g.attributes.position!.array as Float32Array;
  const ids = new Map<string, number>();
  const corner = new Uint32Array(pos.length / 3);
  for (let i = 0; i < corner.length; i++) {
    const k = `${Math.round(pos[3 * i]! / q)},${Math.round(pos[3 * i + 1]! / q)},${Math.round(pos[3 * i + 2]! / q)}`;
    let id = ids.get(k);
    if (id === undefined) ids.set(k, (id = ids.size));
    corner[i] = id;
  }
  return { corner, n: ids.size };
}

/**
 * Display-only clean-up of per-triangle region ids: the server assigns them from voxels, which leaves saw-tooth
 * borders on the smooth result surface. A few passes of vertex-majority voting round them off; a region that would
 * vanish keeps its original triangles.
 */
function smoothRegions(region: Uint32Array, corner: Uint32Array, nv: number, passes = 6): Uint32Array {
  const start = new Uint32Array(nv + 1);
  for (const v of corner) start[v + 1]!++;
  for (let i = 0; i < nv; i++) start[i + 1]! += start[i]!;
  const fill = start.slice(0, nv);
  const tri = new Uint32Array(corner.length);
  for (let c = 0; c < corner.length; c++) tri[fill[corner[c]!]!++] = (c / 3) | 0;
  let cur = region.slice();
  const vreg = new Uint32Array(nv);
  const count = new Map<number, number>();
  for (let p = 0; p < passes; p++) {
    for (let v = 0; v < nv; v++) {
      count.clear();
      let best = 0;
      let bn = 0;
      for (let j = start[v]!; j < start[v + 1]!; j++) {
        const r = cur[tri[j]!]!;
        const n = (count.get(r) ?? 0) + 1;
        count.set(r, n);
        if (n > bn) [bn, best] = [n, r];
      }
      vreg[v] = best;
    }
    const next = cur.slice();
    let changed = 0;
    for (let t = 0; t < cur.length; t++) {
      const a = vreg[corner[3 * t]!]!;
      const b = vreg[corner[3 * t + 1]!]!;
      const c = vreg[corner[3 * t + 2]!]!;
      const m = a === b || a === c ? a : b === c ? b : cur[t]!;
      if (m !== cur[t]) {
        next[t] = m;
        changed++;
      }
    }
    cur = next;
    if (!changed) break;
  }
  const left = new Set(cur);
  for (let t = 0; t < cur.length; t++) if (!left.has(region[t]!)) cur[t] = region[t]!;
  return cur;
}

/** Per label number: the corner pairs of the edges where it meets another label (or the open mesh border). */
function boundaryEdges(labelOf: Uint32Array, corner: Uint32Array, nv: number): Map<number, number[]> {
  const first = new Map<number, number>(); // edge key -> 3 * triangle + local edge
  const out = new Map<number, number[]>();
  const add = (n: number, c0: number, c1: number) => {
    if (!n) return;
    let l = out.get(n);
    if (!l) out.set(n, (l = []));
    l.push(c0, c1);
  };
  for (let t = 0; t < labelOf.length; t++) {
    for (let e = 0; e < 3; e++) {
      const c0 = 3 * t + e;
      const c1 = 3 * t + ((e + 1) % 3);
      const a = corner[c0]!;
      const b = corner[c1]!;
      const key = a < b ? a * nv + b : b * nv + a;
      const o = first.get(key);
      if (o === undefined) {
        first.set(key, c0);
        continue;
      }
      first.delete(key);
      const u = (o / 3) | 0;
      if (labelOf[u] !== labelOf[t]) {
        add(labelOf[t]!, c0, c1);
        add(labelOf[u]!, o, 3 * u + (((o % 3) + 1) % 3));
      }
    }
  }
  for (const c0 of first.values()) {
    const t = (c0 / 3) | 0;
    add(labelOf[t]!, c0, 3 * t + (((c0 % 3) + 1) % 3));
  }
  return out;
}

/** Where to draw a load / support: one point per connected patch of its nodes (older servers: the one anchor). */
function anchorPoints(row: LoadRow | SupportRow): THREE.Vector3[] {
  const pts = row.anchors?.length ? row.anchors : row.anchor ? [row.anchor] : [];
  return pts.map((p) => new THREE.Vector3(...p));
}

/** The face a load sits on near `a`: its target surfaces, else the plane surface through the point. */
function loadFace(l: LoadRow, a: THREE.Vector3, surfaces: SurfaceRow[], tol: number): { n: THREE.Vector3; p: THREE.Vector3 } | null {
  const targets = new Set(l.targets);
  const pool = surfaces.filter((s) => s.normal && (targets.size ? targets.has(s.label) : s.kind === 'plane'));
  let best: { n: THREE.Vector3; p: THREE.Vector3; d: number } | null = null;
  for (const s of pool) {
    const n = new THREE.Vector3(...s.normal!).normalize();
    const d = a.clone().sub(new THREE.Vector3(...s.centroid)).dot(n);
    if (!targets.size) {
      const [lo, hi] = s.bbox;
      const inside = [0, 1, 2].every((k) => a.getComponent(k) >= lo[k]! - tol && a.getComponent(k) <= hi[k]! + tol);
      if (Math.abs(d) > tol || !inside) continue;
    }
    // several target faces (e.g. one per bolt hole): the one nearest the point
    const [lo, hi] = s.bbox;
    const gap = Math.hypot(...[0, 1, 2].map((k) => Math.max(lo[k]! - a.getComponent(k), 0, a.getComponent(k) - hi[k]!)));
    const score = Math.abs(d) + gap;
    if (!best || score < best.d) best = { n, p: a.clone().addScaledVector(n, -d), d: score };
  }
  return best && { n: best.n, p: best.p };
}

/** Faint always-on-top copies of a marker's meshes: the hidden part of a glyph shows through the part. */
function addXray(group: THREE.Object3D): void {
  const meshes: THREE.Mesh[] = [];
  group.traverse((o) => {
    if ((o as THREE.Mesh).isMesh) meshes.push(o as THREE.Mesh);
  });
  for (const m of meshes) {
    const mat = new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.4, depthTest: false, depthWrite: false });
    const x = new THREE.Mesh(m.geometry, mat);
    x.renderOrder = 4;
    x.position.copy(m.position);
    x.quaternion.copy(m.quaternion);
    x.scale.copy(m.scale);
    x.userData.label = m.userData.label;
    m.parent!.add(x);
  }
}

function disposeTree(obj: THREE.Object3D): void {
  obj.traverse((o) => {
    const m = o as THREE.Mesh;
    m.geometry?.dispose();
    const mat = m.material as THREE.Material | THREE.Material[] | undefined;
    if (Array.isArray(mat)) mat.forEach((x) => x.dispose());
    else mat?.dispose();
  });
}

function visibleInTree(o: THREE.Object3D | null): boolean {
  for (let x = o; x; x = x.parent) if (!x.visible) return false;
  return true;
}

export class Scene3D {
  readonly renderer: THREE.WebGLRenderer;
  readonly scene = new THREE.Scene();
  readonly camera = new THREE.PerspectiveCamera(38, 1, 0.1, 5000);
  readonly controls: OrbitControls;
  readonly anchors = new Map<string, Anchor>();
  /** called after every render (the label overlay re-projects) */
  onFrame: () => void = () => {};
  renderCount = 0;

  private readonly root = new THREE.Group();
  private readonly designGroup = new THREE.Group();
  private readonly bodyGroup = new THREE.Group();
  private readonly markerGroup = new THREE.Group();
  private readonly resultGroup = new THREE.Group();
  private readonly densityGroup = new THREE.Group();
  private readonly raycaster = new THREE.Raycaster();
  private readonly ro: ResizeObserver;
  private pal: Palette = PALETTE;
  private surfRole = new Map<string, number>();
  private dirty = true;
  private raf = 0;
  private tween = 0;
  private disposed = false;
  private diag = 100;
  private box = new THREE.Box3(new THREE.Vector3(-50, -50, -50), new THREE.Vector3(50, 50, 50));

  private design: {
    mesh: THREE.Mesh;
    edges: THREE.LineSegments;
    surf: Uint32Array;
    corner: Uint32Array;
    nv: number;
    /** surface number -> corner pairs of its border edges (built on the first selection) */
    bounds: Map<number, number[]> | null;
  } | null = null;
  private result: { mesh: THREE.Mesh; region: Uint32Array } | null = null;
  private bodies = new Map<string, { mesh: THREE.Mesh; edges: THREE.LineSegments; role: string }>();
  private markers = new Map<string, { group: THREE.Group; kind: 'L' | 'F' }>();
  /** where load arrows were put this build (co-located ones step aside) */
  private loadSpots: THREE.Vector3[] = [];
  private density: { inst: THREE.InstancedMesh; preview: DensityPreview; q: Uint8Array } | null = null;
  private threshold = 0.5;
  private designMode: DesignMode = 'solid';
  private selected = new Set<string>();
  private hovered: string | null = null;
  private occluded = new Set<string>();
  /** the yellow fill and outline of picked surfaces / regions */
  private overlay: THREE.Object3D[] = [];
  private overlayKey = '';
  private occlusionTimer = 0;

  constructor(readonly canvas: HTMLCanvasElement) {
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x000000, 0);
    this.camera.up.set(0, 0, 1);
    this.scene.add(this.camera);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x9aa4b2, 1.7));
    const sun = new THREE.DirectionalLight(0xffffff, 2.0);
    sun.position.set(0.6, 0.8, 1.2);
    this.camera.add(sun); // the light follows the camera: every side is lit
    this.root.add(this.designGroup, this.bodyGroup, this.resultGroup, this.densityGroup, this.markerGroup);
    this.scene.add(this.root);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = false;
    this.controls.addEventListener('change', () => {
      this.requestRender();
      this.scheduleOcclusion();
    });
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(canvas.parentElement ?? canvas);
    this.resize();
    const loop = () => {
      this.raf = requestAnimationFrame(loop);
      if (!this.dirty || this.disposed) return;
      this.dirty = false;
      this.renderer.render(this.scene, this.camera);
      this.renderCount++;
      this.onFrame();
    };
    loop();
  }

  readonly requestRender = (): void => {
    this.dirty = true;
  };

  // ------------------------------------------------------------------ state
  load(state: ViewerState): void {
    for (const g of [this.designGroup, this.bodyGroup, this.markerGroup, this.resultGroup]) {
      disposeTree(g);
      g.clear();
    }
    this.design = null;
    this.result = null;
    this.overlay = [];
    this.overlayKey = '';
    this.bodies.clear();
    this.markers.clear();
    this.loadSpots = [];
    this.anchors.clear();

    const bb = state.bbox;
    this.box = bb
      ? new THREE.Box3(new THREE.Vector3(...bb[0]), new THREE.Vector3(...bb[1]))
      : new THREE.Box3(new THREE.Vector3(-50, -50, -50), new THREE.Vector3(50, 50, 50));
    this.diag = Math.max(this.box.getSize(new THREE.Vector3()).length(), 1e-6);
    const off = this.diag * 0.004;
    const ents = state.entities;

    for (const part of state.meshes) {
      const indexed = indexedGeometry(part);
      if (part.role === 'design') {
        const g = faceGeometry(indexed);
        const surf = part.surface_of_triangle ? b64u32(part.surface_of_triangle) : new Uint32Array(part.n_triangles);
        const mat = new THREE.MeshStandardMaterial({
          vertexColors: true,
          roughness: 0.85,
          metalness: 0,
          side: THREE.DoubleSide,
          polygonOffset: true,
          polygonOffsetFactor: 1,
          polygonOffsetUnits: 1,
        });
        const mesh = new THREE.Mesh(g, mat);
        const edges = new THREE.LineSegments(new THREE.EdgesGeometry(indexed, 28), new THREE.LineBasicMaterial({ transparent: true }));
        this.designGroup.add(mesh, edges);
        const w = weld(g, this.diag * 1e-5);
        this.design = { mesh, edges, surf, corner: w.corner, nv: w.n, bounds: null };
        const rows = new Map(ents.surfaces.map((s) => [numOf(s.label), s]));
        const anchors = anchorsFromTriangles(g, surf, (n) => rows.get(n)?.centroid ?? null, off);
        for (const s of ents.surfaces) {
          const a = anchors.get(numOf(s.label));
          if (a?.length) this.anchors.set(s.label, { label: s.label, pos: a[0]!.pos, normal: a[0]!.normal, candidates: a });
          else this.anchors.set(s.label, { label: s.label, pos: new THREE.Vector3(...s.centroid), normal: s.normal ? new THREE.Vector3(...s.normal) : null });
        }
        const b1 = ents.bodies.find((b) => b.role === 'design');
        if (b1) this.anchors.set(b1.label, { label: b1.label, pos: new THREE.Vector3(this.box.min.x, this.box.min.y, this.box.max.z), normal: null });
      } else {
        const hex = part.role === 'keep_in' ? this.pal.keepIn : part.role === 'keep_out' ? this.pal.keepOut : this.pal.refBody;
        const mesh = new THREE.Mesh(indexed, hatchMaterial(hex));
        mesh.renderOrder = 2;
        const edges = new THREE.LineSegments(new THREE.EdgesGeometry(indexed, 28), new THREE.LineBasicMaterial({ color: hex }));
        this.bodyGroup.add(mesh, edges);
        this.bodies.set(part.id, { mesh, edges, role: part.role });
        indexed.computeBoundingBox();
        const b = indexed.boundingBox!;
        this.anchors.set(part.id, { label: part.id, pos: new THREE.Vector3(b.max.x, b.min.y, b.max.z), normal: null });
      }
    }

    if (state.result) {
      const g = faceGeometry(indexedGeometry(state.result));
      const raw = state.result.region_of_triangle ? b64u32(state.result.region_of_triangle) : new Uint32Array(state.result.n_triangles);
      const w = weld(g, this.diag * 1e-5);
      const region = smoothRegions(raw, w.corner, w.n);
      const mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.6, metalness: 0.05, side: THREE.DoubleSide }));
      this.resultGroup.add(mesh);
      this.result = { mesh, region };
      const rows = new Map(ents.regions.map((r) => [numOf(r.label), r]));
      const target = (n: number): Vec3 | null => {
        const r = rows.get(n);
        if (!r) return null;
        const pl = r.polyline;
        // a member's tag near the middle of its centre line (a plate's polyline is its outline)
        return r.kind !== 'plate' && pl && pl.length ? pl[Math.floor(pl.length / 2)]! : r.centroid;
      };
      const anchors = anchorsFromTriangles(g, region, target, off);
      for (const r of ents.regions) {
        const a = anchors.get(numOf(r.label));
        this.anchors.set(
          r.label,
          a?.length
            ? { label: r.label, pos: a[0]!.pos, normal: a[0]!.normal, candidates: a }
            : { label: r.label, pos: new THREE.Vector3(...r.centroid), normal: null },
        );
      }
    }

    for (const l of ents.loads) this.addLoad(l, ents.surfaces);
    for (const f of ents.supports) this.addSupport(f);
    // the surfaces a load / support sits on are painted in its colour (supports win over loads)
    this.surfRole.clear();
    for (const l of ents.loads) for (const t of l.targets) this.surfRole.set(t, this.pal.load);
    for (const f of ents.supports) for (const t of f.targets) this.surfRole.set(t, this.pal.support);

    this.applyColors();
    this.applyDesignMode();
    this.scheduleOcclusion(0);
    this.requestRender();
  }

  private addLoad(l: LoadRow, surfaces: SurfaceRow[]): void {
    const points = anchorPoints(l);
    if (!points.length) return;
    const dir = new THREE.Vector3(...l.direction);
    if (dir.lengthSq() < 1e-12) dir.set(0, 0, -1);
    dir.normalize();
    const len = this.diag * 0.12;
    const head = this.diag * 0.035;
    const r = this.diag * 0.005;
    const coneR = r * 3.2;
    const group = new THREE.Group();
    const mat = new THREE.MeshBasicMaterial({ color: this.pal.load }); // flat, unlit: reads as a CAD glyph
    const moment = l.moment && Math.hypot(...l.moment) > 0 ? new THREE.Vector3(...l.moment) : null;
    const remote = l.point ? new THREE.Vector3(...l.point) : null;
    // a pure torque has no force arrow, only the moment glyph
    if (l.magnitude > 0 || !moment) points.forEach((anchor, i) => {
      // the arrow always stands outside its face: a push ends on the face, a pull starts on it, an in-plane load
      // lies just above it (without a face: ends on the anchor)
      const face = loadFace(l, anchor, surfaces, this.diag * 0.02);
      const on = face ? face.p : anchor.clone();
      // loads drawn at the same spot (two loads on one bore) step aside so each arrow stays visible
      const near = this.loadSpots.filter((p) => p.distanceTo(on) < this.diag * 0.02).length;
      this.loadSpots.push(on.clone());
      if (near) {
        const side = new THREE.Vector3().crossVectors(dir, face ? face.n : new THREE.Vector3(0, 0, 1));
        if (side.lengthSq() < 1e-9) side.crossVectors(dir, new THREE.Vector3(1, 0, 0));
        on.addScaledVector(side.normalize(), near * coneR * 2.6);
      }
      const dn = face ? dir.dot(face.n) : -1;
      let tip: THREE.Vector3;
      if (face && dn > 0.3) tip = on.clone().addScaledVector(face.n, this.diag * 0.004).addScaledVector(dir, len);
      else if (face && dn > -0.3) tip = on.clone().addScaledVector(face.n, coneR * 1.3);
      else tip = on.clone().addScaledVector(face ? face.n : dir, (face ? 1 : -1) * this.diag * 0.004);
      // local frame: the tip at the origin, the arrow extending along +Y (mapped to -dir below)
      const shaft = new THREE.Mesh(new THREE.CylinderGeometry(r, r, len - head, 12), mat);
      shaft.position.y = head + (len - head) / 2;
      const cone = new THREE.Mesh(new THREE.ConeGeometry(coneR, head, 16), mat);
      cone.rotation.x = Math.PI; // apex towards -Y, i.e. along the force
      cone.position.y = head / 2;
      const arrow = new THREE.Group();
      arrow.add(shaft, cone);
      arrow.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.clone().negate());
      arrow.position.copy(tip);
      arrow.traverse((o) => (o.userData.label = l.label));
      addXray(arrow);
      group.add(arrow);
      // the tag hangs off the free end of the first arrow (the head of a pull, the tail otherwise)
      if (i === 0) {
        const free = face && dn > 0.3 ? tip.clone() : tip.clone().addScaledVector(dir, -len * 1.04);
        this.anchors.set(l.label, { label: l.label, pos: free, normal: null });
      }
    });
    // a remote load: a dashed lever from the part to the point where force and moment act
    if (remote) {
      const geo = new THREE.BufferGeometry().setFromPoints([points[0]!, remote]);
      const lever = new THREE.Line(geo, new THREE.LineDashedMaterial({ color: this.pal.load, dashSize: this.diag * 0.02, gapSize: this.diag * 0.012 }));
      lever.computeLineDistances();
      lever.userData.label = l.label;
      const dot = new THREE.Mesh(new THREE.SphereGeometry(this.diag * 0.008, 12, 8), mat);
      dot.position.copy(remote);
      dot.userData.label = l.label;
      group.add(lever, dot);
    }
    if (moment) {
      const glyph = this.momentGlyph(moment, mat);
      glyph.position.copy(remote ?? points[0]!);
      glyph.traverse((o) => (o.userData.label = l.label));
      addXray(glyph);
      group.add(glyph);
      if (!this.anchors.has(l.label) || !(l.magnitude > 0)) {
        this.anchors.set(l.label, { label: l.label, pos: glyph.position.clone(), normal: null });
      }
    }
    group.userData.label = l.label;
    this.markerGroup.add(group);
    this.markers.set(l.label, { group, kind: 'L' });
  }

  /** A curved arrow (3/4 turn, right-hand rule) about the moment's axis, centred on the origin. */
  private momentGlyph(moment: THREE.Vector3, mat: THREE.Material): THREE.Group {
    const R = this.diag * 0.05;
    const r = this.diag * 0.005;
    const arc = new THREE.Mesh(new THREE.TorusGeometry(R, r, 8, 40, 1.5 * Math.PI), mat);
    const head = new THREE.Mesh(new THREE.ConeGeometry(r * 3.2, this.diag * 0.03, 16), mat);
    head.position.set(0, -R, 0); // the arc's end (angle 3/2 pi), pointing on along +x (counter-clockwise)
    head.rotation.z = -Math.PI / 2;
    const axis = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.6, r * 0.6, R * 1.4, 8), mat);
    axis.rotation.x = Math.PI / 2; // along local z, the moment vector
    const g = new THREE.Group();
    g.add(arc, head, axis);
    g.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), moment.clone().normalize());
    return g;
  }

  private addSupport(f: SupportRow): void {
    const points = anchorPoints(f);
    if (!points.length) return;
    const n = new THREE.Vector3(...(f.normal ?? [0, 0, 1]));
    if (n.lengthSq() < 1e-12) n.set(0, 0, 1);
    n.normalize();
    const h = this.diag * 0.045;
    const r = this.diag * 0.018;
    const mat = new THREE.MeshBasicMaterial({ color: this.pal.support }); // flat: the CAD fixture triangle
    const group = new THREE.Group();
    // one fixture triangle per patch of the support's nodes (each bolt hole its own), the tag on the first
    for (const p of points) {
      const pin = new THREE.Group();
      const cone = new THREE.Mesh(new THREE.ConeGeometry(r, h, 16), mat);
      cone.rotation.x = Math.PI; // tip at -Y
      cone.position.y = h / 2;
      // the ground bar on top of the triangle
      const cap = new THREE.Mesh(new THREE.BoxGeometry(r * 3, h * 0.08, r * 3), mat);
      cap.position.y = h * 1.04;
      pin.add(cone, cap);
      pin.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), n); // stands on the surface, tip touching it
      pin.position.copy(p);
      pin.traverse((o) => (o.userData.label = f.label));
      addXray(pin);
      group.add(pin);
    }
    group.userData.label = f.label;
    this.markerGroup.add(group);
    this.markers.set(f.label, { group, kind: 'F' });
    this.anchors.set(f.label, { label: f.label, pos: points[0]!.clone().addScaledVector(n, h * 1.5), normal: null });
  }

  /** World positions of a load's arrows (their tips) / a support's triangles (their points): one per node patch. */
  glyphPositions(label: string): THREE.Vector3[] {
    const m = this.markers.get(label);
    return m ? m.group.children.map((g) => g.getWorldPosition(new THREE.Vector3())) : [];
  }

  setSelection(labels: Iterable<string>): void {
    this.selected = new Set(labels);
    this.applyColors();
  }

  setHover(label: string | null): void {
    if (label === this.hovered) return;
    this.hovered = label;
    this.applyColors();
  }

  setDesignMode(mode: DesignMode): void {
    this.designMode = mode;
    this.applyDesignMode();
  }

  setLayer(layer: 'bodies' | 'markers' | 'result' | 'density', on: boolean): void {
    const g = { bodies: this.bodyGroup, markers: this.markerGroup, result: this.resultGroup, density: this.densityGroup }[layer];
    g.visible = on;
    this.scheduleOcclusion(0);
    this.requestRender();
  }

  layerVisible(layer: 'bodies' | 'markers' | 'result' | 'density' | 'design'): boolean {
    if (layer === 'design') return this.designMode !== 'hidden' && !!this.design;
    const g = { bodies: this.bodyGroup, markers: this.markerGroup, result: this.resultGroup, density: this.densityGroup }[layer];
    return g.visible && g.children.length > 0;
  }

  hasResult(): boolean {
    return !!this.result;
  }

  private applyDesignMode(): void {
    const d = this.design;
    if (!d) return;
    const m = d.mesh.material as THREE.MeshStandardMaterial;
    const ghost = this.designMode === 'ghost';
    m.transparent = ghost;
    m.opacity = ghost ? 0.14 : 1;
    m.depthWrite = !ghost;
    m.needsUpdate = true;
    d.mesh.visible = this.designMode !== 'hidden';
    d.edges.visible = this.designMode !== 'hidden';
    this.applyColors();
    this.scheduleOcclusion(0);
  }

  private applyColors(): void {
    const p = this.pal;
    const c = new THREE.Color();
    const d = this.design;
    if (d) {
      const col = d.mesh.geometry.attributes.color as THREE.BufferAttribute;
      const arr = col.array as Float32Array;
      const allSel = this.selected.has('B1');
      const allHover = this.hovered === 'B1';
      for (let t = 0; t < d.surf.length; t++) {
        const lab = d.surf[t] ? `S${d.surf[t]}` : '';
        const role = lab ? this.surfRole.get(lab) : undefined;
        if (role !== undefined) c.set(role);
        else surfaceColor(d.surf[t]!, c);
        if (lab && this.selected.has(lab)) c.set(p.accent);
        else if (lab && lab === this.hovered) mix(c, p.hover, 0.55);
        else if (allSel) mix(c, p.accent, 0.35);
        else if (allHover) mix(c, p.hover, 0.3);
        for (let k = 0; k < 3; k++) arr.set([c.r, c.g, c.b], (t * 3 + k) * 3);
      }
      col.needsUpdate = true;
      const em = d.edges.material as THREE.LineBasicMaterial;
      const ghost = this.designMode === 'ghost';
      em.color.set(allSel ? p.accent : ghost ? p.ghostEdge : p.edge);
      em.opacity = ghost ? 0.55 : 0.8;
    }
    const r = this.result;
    if (r) {
      const col = r.mesh.geometry.attributes.color as THREE.BufferAttribute;
      const arr = col.array as Float32Array;
      for (let t = 0; t < r.region.length; t++) {
        const lab = r.region[t] ? `R${r.region[t]}` : '';
        regionColor(r.region[t]!, c);
        if (lab && this.selected.has(lab)) c.set(p.accent);
        else if (lab && lab === this.hovered) mix(c, 0xffffff, 0.45);
        for (let k = 0; k < 3; k++) arr.set([c.r, c.g, c.b], (t * 3 + k) * 3);
      }
      col.needsUpdate = true;
    }
    for (const [id, b] of this.bodies) {
      const base = b.role === 'keep_in' ? p.keepIn : b.role === 'keep_out' ? p.keepOut : p.refBody;
      const hex = this.selected.has(id) ? p.accent : id === this.hovered ? p.hover : base;
      const u = (b.mesh.material as THREE.ShaderMaterial).uniforms;
      u.color!.value.set(hex);
      const hot = this.selected.has(id) || id === this.hovered;
      // with a result shown, keep-in material is visible as the result itself: the zone keeps only its outline
      u.opacity!.value = hot ? 0.32 : this.result && b.role === 'keep_in' ? 0 : 0.2;
      (b.edges.material as THREE.LineBasicMaterial).color.set(hex);
    }
    for (const [label, m] of this.markers) {
      const base = m.kind === 'L' ? p.load : p.support;
      const hex = this.selected.has(label) ? p.accent : label === this.hovered ? p.hover : base;
      m.group.traverse((o) => {
        const mat = (o as THREE.Mesh).material as THREE.MeshBasicMaterial | undefined;
        mat?.color?.set(hex);
      });
    }
    this.updateOverlay();
    this.requestRender();
  }

  /** Picked surfaces and regions: an evenly lit yellow fill, and for surfaces a border that shows through the part
   *  dashed (a picked face on the far side is still visible). Rebuilt only when the selection changes. */
  private updateOverlay(): void {
    const key = `${this.designMode}|${[...this.selected].sort().join()}`;
    if (key === this.overlayKey) return;
    this.overlayKey = key;
    for (const o of this.overlay) {
      o.removeFromParent();
      disposeTree(o);
    }
    this.overlay = [];
    const nums = (k: string) => new Set([...this.selected].filter((l) => kindOf(l) === k).map(numOf));
    const d = this.design;
    const s = nums('S');
    if (d && s.size) {
      const fill = this.fillMesh(d.mesh.geometry, d.surf, s, this.designMode === 'ghost');
      d.bounds ??= boundaryEdges(d.surf, d.corner, d.nv);
      const pos = d.mesh.geometry.attributes.position!.array as Float32Array;
      const pts: number[] = [];
      for (const n of s) for (const c of d.bounds.get(n) ?? []) pts.push(pos[3 * c]!, pos[3 * c + 1]!, pos[3 * c + 2]!);
      const geo = new THREE.BufferGeometry();
      geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pts), 3));
      const solid = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ color: this.pal.pickLine }));
      solid.renderOrder = 3;
      const dashed = new THREE.LineSegments(
        geo,
        new THREE.LineDashedMaterial({
          color: this.pal.pickLine,
          dashSize: this.diag * 0.008,
          gapSize: this.diag * 0.006,
          depthTest: false,
          depthWrite: false,
          transparent: true,
        }),
      );
      dashed.computeLineDistances();
      dashed.renderOrder = 5;
      this.designGroup.add(fill, solid, dashed);
      this.overlay.push(fill, solid, dashed);
    }
    const r = this.result;
    const rs = nums('R');
    if (r && rs.size) {
      const fill = this.fillMesh(r.mesh.geometry, r.region, rs, false);
      this.resultGroup.add(fill);
      this.overlay.push(fill);
    }
  }

  private fillMesh(g: THREE.BufferGeometry, labelOf: Uint32Array, nums: Set<number>, translucent: boolean): THREE.Mesh {
    const pos = g.attributes.position!.array as Float32Array;
    const nrm = g.attributes.normal!.array as Float32Array;
    let n = 0;
    for (let t = 0; t < labelOf.length; t++) if (nums.has(labelOf[t]!)) n++;
    const p = new Float32Array(n * 9);
    const q = new Float32Array(n * 9);
    let o = 0;
    for (let t = 0; t < labelOf.length; t++) {
      if (!nums.has(labelOf[t]!)) continue;
      p.set(pos.subarray(t * 9, t * 9 + 9), o);
      q.set(nrm.subarray(t * 9, t * 9 + 9), o);
      o += 9;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(p, 3));
    geo.setAttribute('normal', new THREE.BufferAttribute(q, 3));
    const mat = new THREE.MeshStandardMaterial({
      color: this.pal.accent,
      emissive: this.pal.accent,
      emissiveIntensity: 0.55, // reads as the flat pick yellow on lit and shaded sides alike
      roughness: 0.9,
      metalness: 0,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
      transparent: translucent,
      opacity: translucent ? 0.45 : 1,
      depthWrite: !translucent,
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.renderOrder = translucent ? 1 : 0;
    return mesh;
  }

  // ------------------------------------------------------------------ density preview
  setDensity(preview: DensityPreview | null): void {
    if (!preview || !preview.origin || !preview.h) {
      this.clearDensity();
      return;
    }
    const q = b64bytes(preview.data);
    if (this.density) this.density.preview = preview;
    this.density = { inst: this.density?.inst ?? this.makeInstanced(4096), preview, q };
    this.rebuildDensity();
  }

  clearDensity(): void {
    if (this.density) {
      disposeTree(this.density.inst);
      this.densityGroup.clear();
    }
    this.density = null;
    this.requestRender();
  }

  hasDensity(): boolean {
    return !!this.density;
  }

  setThreshold(t: number): void {
    this.threshold = t;
    if (this.density) this.rebuildDensity();
  }

  private makeInstanced(cap: number): THREE.InstancedMesh {
    const inst = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshStandardMaterial({ roughness: 0.7 }), cap);
    inst.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    inst.count = 0;
    inst.frustumCulled = false;
    this.densityGroup.add(inst);
    return inst;
  }

  private rebuildDensity(): void {
    const d = this.density!;
    const [nx, ny, nz] = d.preview.shape;
    const q = d.q;
    const thr = Math.max(1, Math.round(this.threshold * 255));
    const at = (i: number, j: number, k: number) => (i < 0 || j < 0 || k < 0 || i >= nx || j >= ny || k >= nz ? 0 : q[(i * ny + j) * nz + k]!);
    const cells: number[] = [];
    for (let i = 0; i < nx; i++)
      for (let j = 0; j < ny; j++)
        for (let k = 0; k < nz; k++) {
          if (at(i, j, k) < thr) continue;
          // fully enclosed cells are invisible: skip them
          if (at(i - 1, j, k) >= thr && at(i + 1, j, k) >= thr && at(i, j - 1, k) >= thr && at(i, j + 1, k) >= thr && at(i, j, k - 1) >= thr && at(i, j, k + 1) >= thr) continue;
          cells.push(i, j, k);
        }
    const n = cells.length / 3;
    if (n > d.inst.instanceMatrix.count) {
      disposeTree(d.inst);
      this.densityGroup.remove(d.inst);
      d.inst = this.makeInstanced(Math.ceil(n * 1.5));
    }
    const h = d.preview.h!;
    const o = d.preview.origin!;
    const m = new THREE.Matrix4();
    const c = new THREE.Color();
    for (let s = 0; s < n; s++) {
      const i = cells[3 * s]!;
      const j = cells[3 * s + 1]!;
      const k = cells[3 * s + 2]!;
      m.makeScale(h * 0.96, h * 0.96, h * 0.96).setPosition(o[0] + h * (i + 0.5), o[1] + h * (j + 0.5), o[2] + h * (k + 0.5));
      d.inst.setMatrixAt(s, m);
      d.inst.setColorAt(s, densityColor(at(i, j, k) / 255, c));
    }
    d.inst.count = n;
    d.inst.instanceMatrix.needsUpdate = true;
    if (d.inst.instanceColor) d.inst.instanceColor.needsUpdate = true;
    this.requestRender();
  }

  densityCount(): number {
    return this.density?.inst.count ?? 0;
  }

  // ------------------------------------------------------------------ picking
  private pickTargets(): PickTarget[] {
    const out: PickTarget[] = [];
    for (const [, m] of this.markers) {
      out.push({ object: m.group, slot: 'marker', reach: this.diag * MARKER_REACH[m.kind], label: () => (m.group.userData.label as string) ?? null });
    }
    const r = this.result;
    if (r) out.push({ object: r.mesh, slot: 'solid', label: (f) => (f !== undefined && r.region[f] ? `R${r.region[f]}` : null) });
    const d = this.design;
    if (d) out.push({ object: d.mesh, slot: this.designMode === 'ghost' ? 'clear' : 'solid', label: (f) => (f !== undefined && d.surf[f] ? `S${d.surf[f]}` : 'B1') });
    for (const [id, b] of this.bodies) out.push({ object: b.mesh, slot: 'zone', label: () => id });
    return out.filter((t) => visibleInTree(t.object));
  }

  /** The entity under a client-space point, as drawn: a glyph (on top) unless a surface is well in front of it; a
   *  zone when it is in front of (or hugs) the surface under it; then the solid part / result; then the ghost. */
  pick(clientX: number, clientY: number): string | null {
    const rect = this.canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    this.raycaster.setFromCamera(ndc, this.camera);
    const near: Partial<Record<PickTarget['slot'], { d: number; label: string | null; reach: number }>> = {};
    for (const t of this.pickTargets()) {
      const hit = this.raycaster.intersectObject(t.object, true)[0];
      if (!hit) continue;
      const cur = near[t.slot];
      if (!cur || hit.distance < cur.d) near[t.slot] = { d: hit.distance, label: t.label(hit.faceIndex ?? undefined), reach: t.reach ?? 0 };
    }
    const { marker, zone, solid, clear } = near;
    if (marker && (!solid || marker.d <= solid.d + marker.reach)) return marker.label;
    const front = solid ?? clear;
    if (zone && (!front || zone.d <= front.d + this.diag * ZONE_REACH)) return zone.label;
    return (solid ?? zone ?? clear)?.label ?? null;
  }

  // ------------------------------------------------------------------ labels support
  /** Canvas-relative CSS pixel position of a world point; `front` false when behind the camera. */
  project(p: THREE.Vector3): { x: number; y: number; front: boolean } {
    const v = p.clone().project(this.camera);
    const w = this.canvas.clientWidth;
    const h = this.canvas.clientHeight;
    return { x: ((v.x + 1) / 2) * w, y: ((1 - v.y) / 2) * h, front: v.z < 1 && v.z > -1 };
  }

  isOccluded(label: string): boolean {
    return this.occluded.has(label);
  }

  /** Recomputed once the camera rests (raycasts are too slow to run on every orbit frame for big meshes). */
  private scheduleOcclusion(delay = 140): void {
    clearTimeout(this.occlusionTimer);
    this.occlusionTimer = window.setTimeout(() => this.updateOcclusion(), delay);
  }

  private updateOcclusion(): void {
    const occluders: THREE.Object3D[] = [];
    if (this.design && this.designMode === 'solid') occluders.push(this.design.mesh);
    if (this.result && visibleInTree(this.result.mesh)) occluders.push(this.result.mesh);
    const cam = this.camera.position;
    const next = new Set<string>();
    const dir = new THREE.Vector3();
    const hidden = (pt: AnchorPoint): boolean => {
      if (pt.normal && dir.subVectors(cam, pt.pos).dot(pt.normal) < 0) return true;
      dir.subVectors(pt.pos, cam);
      const dist = dir.length();
      this.raycaster.set(cam, dir.normalize());
      this.raycaster.far = dist;
      for (const o of occluders) {
        const hit = this.raycaster.intersectObject(o, false)[0];
        if (hit && hit.distance < dist - this.diag * 0.003) return true;
      }
      return false;
    };
    for (const a of this.anchors.values()) {
      const k = kindOf(a.label);
      if (k === 'R' && !visibleInTree(this.resultGroup)) continue;
      const options = a.candidates?.length ? a.candidates : [a];
      const seen = options.find((pt) => !hidden(pt));
      if (!seen) {
        next.add(a.label);
        continue;
      }
      a.pos = seen.pos;
      a.normal = seen.normal;
    }
    this.raycaster.far = Infinity;
    this.occluded = next;
    this.requestRender();
  }

  // ------------------------------------------------------------------ camera
  private resize(): void {
    const el = this.canvas.parentElement ?? this.canvas;
    const w = Math.max(1, el.clientWidth);
    const h = Math.max(1, el.clientHeight);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.requestRender();
  }

  fit(): void {
    const dir = this.camera.position.clone().sub(this.controls.target);
    if (dir.lengthSq() < 1e-12) dir.set(...VIEWS.iso.dir);
    this.fitView(dir.normalize(), this.camera.up.clone(), false);
  }

  setView(view: StandardView, animate = !reducedMotion()): void {
    const v = VIEWS[view];
    this.fitView(new THREE.Vector3(...v.dir).normalize(), new THREE.Vector3(...v.up), animate);
  }

  private fitView(dir: THREE.Vector3, up: THREE.Vector3, animate: boolean): void {
    if (this.tween) cancelAnimationFrame(this.tween);
    this.tween = 0;
    this.resize();
    const target = this.box.getCenter(new THREE.Vector3());
    const radius = Math.max(this.box.getSize(new THREE.Vector3()).length() / 2, 1e-6);
    const halfFov = THREE.MathUtils.degToRad(this.camera.fov / 2);
    const fitHalf = Math.atan(Math.tan(halfFov) * Math.min(1, this.camera.aspect));
    const dist = (radius / Math.sin(fitHalf)) * 1.02;
    const fromTarget = this.controls.target.clone();
    const fromOffset = this.camera.position.clone().sub(fromTarget);
    const fromDist = fromOffset.length() || dist;
    const fromDir = fromOffset.normalize();
    const place = (k: number) => {
      const t = k * k * (3 - 2 * k);
      const d = fromDir.clone().lerp(dir, t);
      if (d.lengthSq() < 1e-8) d.copy(dir);
      d.normalize();
      const dd = fromDist + (dist - fromDist) * t;
      const tg = fromTarget.clone().lerp(target, t);
      this.camera.up.copy(up);
      this.camera.position.copy(tg).addScaledVector(d, dd);
      this.camera.near = Math.max(dd / 1000, 1e-4);
      this.camera.far = dd + radius * 20;
      this.camera.lookAt(tg);
      this.camera.updateProjectionMatrix();
      this.controls.target.copy(tg);
      this.controls.update();
      this.requestRender();
    };
    if (!animate) {
      place(1);
      this.scheduleOcclusion(0);
      return;
    }
    const t0 = performance.now();
    const step = () => {
      const k = Math.min(1, (performance.now() - t0) / 260);
      place(k);
      this.tween = k < 1 ? requestAnimationFrame(step) : 0;
    };
    this.tween = requestAnimationFrame(step);
  }

  dispose(): void {
    this.disposed = true;
    cancelAnimationFrame(this.raf);
    clearTimeout(this.occlusionTimer);
    this.ro.disconnect();
    this.controls.dispose();
    disposeTree(this.root);
    this.renderer.dispose();
  }
}
