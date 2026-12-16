// Payload shapes of the numbered-entity tools (topop/entities.py). The MCP tools (show_model, viewer_state,
// set_selection, run_progress) and their REST mirror (topop/server/routes_entities.py) return the same JSON.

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
  bbox?: BBox | null;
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
  bbox?: BBox | null;
}

export interface RegionRow {
  label: string;
  region_id: number;
  kind: 'member' | 'node' | 'blob' | string;
  length: number;
  thickness_mean: number;
  thickness_min: number;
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
  stale?: string[];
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

/** structuredContent of the show_model tool. */
export interface ShowModel {
  project_id: string;
  run_id: string | null;
  project_name?: string;
  counts?: Record<string, number>;
  selection?: string[];
  standalone?: { standalone_url: string; serve_running: boolean; how?: string };
  tools?: { state?: string; select?: string; progress?: string };
}

export const ACTIVE_RUN = new Set(['queued', 'running']);
