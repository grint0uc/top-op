// Payload shapes of the numbered-entity REST routes (topop/server/routes_entities.py, built in topop/entities.py).

export type Vec3 = [number, number, number];
export type BBox = [Vec3, Vec3];
export type Kind = 'S' | 'B' | 'L' | 'F' | 'R';

export interface SurfaceRow {
  label: string;
  facet_id: number;
  kind: 'plane' | 'cylinder' | 'sphere' | 'other' | string;
  area: number;
  centroid: Vec3;
  bbox: BBox;
  n_triangles: number;
  normal?: Vec3;
  axis?: Vec3;
  radius?: number;
  brep_face?: number;
}

export interface BodyRow {
  label: string;
  role: 'design' | 'keep_in' | 'keep_out' | string;
  name: string;
  mesh_id?: string;
  bbox?: BBox | null;
  ref_id?: string;
  visible?: boolean;
}

export interface LoadRow {
  label: string;
  id: string;
  name: string;
  force: Vec3;
  magnitude: number;
  direction: Vec3;
  case: number;
  selection: string;
  targets: string[];
  n_nodes?: number;
  anchor?: Vec3 | null;
  /** one point per connected patch of resolved nodes (anchor = the first, largest) */
  anchors?: Vec3[];
  bbox?: BBox | null;
  /** total moment (absent: none); with `point`, force and moment act there (a remote load) */
  moment?: Vec3;
  point?: Vec3;
  /** absent: uniform */
  distribution?: 'area' | 'bearing';
  /** nodes that carry force (fewer than n_nodes for a bearing load); weighted centroid; the moment the part gets there */
  n_loaded?: number;
  centroid?: Vec3;
  moment_at_centroid?: Vec3;
}

export interface SupportRow {
  label: string;
  id: string;
  name: string;
  fix: [boolean, boolean, boolean];
  selection: string;
  targets: string[];
  normal: Vec3 | null;
  n_nodes?: number;
  anchor?: Vec3 | null;
  /** one point per connected patch of resolved nodes (anchor = the first, largest) */
  anchors?: Vec3[];
  bbox?: BBox | null;
}

export interface RegionRow {
  label: string;
  region_id: number;
  kind: 'member' | 'node' | 'plate' | 'blob' | string;
  length: number;
  thickness_mean: number;
  thickness_min: number;
  thickness_p10?: number;
  /** plates: extent across `length`, and the unit normal */
  width?: number;
  normal?: Vec3;
  volume: number;
  centroid: Vec3;
  n_voxels: number;
  neighbors: string[];
  polyline?: Vec3[];
}

export interface Entities {
  project_id: string;
  run_id: string | null;
  surfaces: SurfaceRow[];
  bodies: BodyRow[];
  loads: LoadRow[];
  supports: SupportRow[];
  regions: RegionRow[];
  counts?: Record<string, number>;
  warnings?: string[];
}

export interface Selection {
  project_id: string;
  labels: string[];
  run_id: string | null;
  updated_at: string | null;
  source: 'viewer' | 'ai' | null;
  /** picks whose entity is gone (left out of `labels`) */
  stale?: string[];
  /** picks whose label shifted after a removal: old -> new (`labels` has the new ones) */
  renamed?: Record<string, string>;
}

/** GET /api/projects/{id}/revision: what the viewer polls to notice edits made elsewhere. */
export interface Revision {
  project_id: string;
  revision: string;
  selection_updated_at: string | null;
}

export interface MeshPart {
  id: string;
  role: string;
  n_vertices: number;
  n_triangles: number;
  positions: string; // base64 <f4 xyz
  indices: string; // base64 <u4 triples
  decimated: boolean;
  surface_of_triangle?: string; // base64 <u4, S number per triangle (0 = none), B1 only
  region_of_triangle?: string; // base64 <u4, R number per triangle (0 = none), result only
  threshold?: number;
}

export interface ViewerState {
  version: number;
  project_id: string;
  /** the project's updated_at when this was built (GET /revision changes when the project does) */
  revision?: string;
  run_id: string | null;
  /** the run_id asked for when it is still queued/running (no result regions yet) */
  live_run_id?: string | null;
  frame: string;
  bbox: BBox | null;
  meshes: MeshPart[];
  result: MeshPart | null;
  entities: Entities;
  selection: Selection;
  budget: { max_bytes: number; notes: string[]; bytes: number };
}

export interface DensityPreview {
  it: number | null;
  shape: Vec3;
  factor: number;
  origin: Vec3 | null;
  h: number | null;
  data: string; // base64 u8 round(rho*255), C-order [ix,iy,iz]
  encoding?: string;
}

export interface RunProgress {
  run_id: string;
  project_id: string;
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled';
  outcome: string | null;
  message: string | null;
  iteration: number;
  max_iter: number;
  last: { it: number; compliance: number; volume: number; change: number } | null;
  compliance: number[];
  density: DensityPreview | null;
}

/** The project (and run) the viewer shows: from the /viewer URL, or the most recently changed project. */
export interface ModelRef {
  project_id: string;
  run_id: string | null;
  project_name?: string;
}

export const ACTIVE_RUN = new Set(['queued', 'running']);
