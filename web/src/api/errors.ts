// Server and network errors in plain words. The raw text (pydantic paths, engine wording) stays available as
// `details` so the notice can show it behind a "Details" toggle; nothing here throws.

/** What the user sees: `text` says what went wrong and what to do; `details` is the technical original (or null). */
export interface Explained {
  text: string;
  details: string | null;
}

/** Names of the request fields a user can set, by pydantic `loc` path (without the leading "body"). */
const FIELD_LABELS: Record<string, string> = {
  name: 'Project name',
  'params.volfrac': 'Volume to keep (volume fraction)',
  'params.penal': 'Penalization',
  'params.rmin': 'Minimum member size (filter radius)',
  'params.max_iter': 'Maximum iterations',
  'params.tol': 'Convergence tolerance',
  'params.move': 'Move limit',
  'params.density_every': 'Density frame interval',
  'params.stress_limit': 'Stress limit',
  'params.stress_pnorm': 'Stress p-norm exponent',
  'params.optimizer': 'Optimizer',
  'params.solver': 'Solver',
  'params.dtype': 'Precision',
  'params.overhang': 'Overhang (AM) direction',
  'params.symmetry': 'Symmetry planes',
  'grid.elements_along_longest': 'Resolution (elements along the longest side)',
  'grid.padding': 'Grid padding',
  'material.E': "Young's modulus E",
  'material.nu': "Poisson's ratio",
  design_mesh: 'Design body',
  ref_models: 'Reference bodies',
  loads: 'Forces',
  supports: 'Fixtures',
  key: 'Licence key',
};

const ITEM_LABELS: Record<string, string> = {
  loads: 'Force',
  supports: 'Fixture',
  ref_models: 'Reference body',
  symmetry: 'Symmetry plane',
};

const SUB_LABELS: Record<string, string> = {
  force: 'force',
  fix: 'fixed directions',
  selection: 'selection',
  transform: 'placement',
  case: 'load case',
  mode: 'mode',
  axis: 'axis',
  position: 'position',
};

/** `["body","loads",0,"force"]` -> "Force 1: force". Numbers are list indices; users count from 1. */
export function fieldLabel(loc: readonly unknown[]): string {
  const path = loc.filter((x) => x !== 'body' && x !== 'query' && x !== 'path');
  if (path.length === 0) return 'Request';
  const key = path.filter((x) => typeof x === 'string').join('.');
  if (FIELD_LABELS[key] && path.every((x) => typeof x === 'string')) return FIELD_LABELS[key]!;
  const out: string[] = [];
  for (let i = 0; i < path.length; i++) {
    const p = path[i];
    const next = path[i + 1];
    if (typeof p === 'string' && typeof next === 'number') {
      out.push(`${ITEM_LABELS[p] ?? p} ${next + 1}`);
      i++;
    } else if (typeof p === 'string') {
      const joined = path.slice(0, i + 1).join('.');
      out.push(FIELD_LABELS[joined] ?? SUB_LABELS[p] ?? p.replace(/_/g, ' '));
    }
  }
  return out.join(': ').replace(/^(.)/, (c) => c.toUpperCase());
}

interface PydanticIssue {
  type?: string;
  loc?: unknown[];
  msg?: string;
  ctx?: Record<string, unknown>;
}

/** One pydantic issue in words: "must be less than 1", "is required", ... */
function issueText(e: PydanticIssue): string {
  const ctx = e.ctx ?? {};
  switch (e.type) {
    case 'less_than':
      return `must be less than ${String(ctx.lt)}`;
    case 'less_than_equal':
      return `must be at most ${String(ctx.le)}`;
    case 'greater_than':
      return `must be greater than ${String(ctx.gt)}`;
    case 'greater_than_equal':
      return `must be at least ${String(ctx.ge)}`;
    case 'missing':
      return 'is required';
    case 'extra_forbidden':
      return 'is not a setting this version of top-op knows (remove it, or update top-op)';
    case 'float_parsing':
    case 'float_type':
    case 'int_parsing':
    case 'int_type':
    case 'int_from_float':
    case 'finite_number':
      return 'must be a number';
    case 'string_type':
      return 'must be text';
    case 'bool_type':
    case 'bool_parsing':
      return 'must be true or false';
    case 'literal_error':
    case 'enum':
      return `must be one of ${String(ctx.expected ?? '')}`.trim();
    case 'too_short':
    case 'too_long':
      return (e.msg ?? 'has the wrong length').replace(/^List should/, 'should').replace(/^Value should/, 'should');
    default:
      return (e.msg ?? 'is not valid').replace(/^Value error, /, '').replace(/^Input should/, 'should');
  }
}

/** FastAPI request-validation detail (`[{type, loc, msg, ctx}]`) -> plain text, one line per problem. */
export function explainValidation(detail: readonly unknown[]): Explained {
  const lines = detail.map((d) => {
    const e = (typeof d === 'object' && d !== null ? d : {}) as PydanticIssue;
    return `${Array.isArray(e.loc) ? fieldLabel(e.loc) : 'Request'} ${issueText(e)}`;
  });
  const raw = detail
    .map((d) => {
      const e = (typeof d === 'object' && d !== null ? d : {}) as PydanticIssue;
      const where = Array.isArray(e.loc) ? e.loc.join('.') : '';
      return `${where}: ${e.msg ?? JSON.stringify(d)}${e.type ? ` [${e.type}]` : ''}`;
    })
    .join('\n');
  return { text: `${lines.join('; ')}.`, details: raw };
}

/** Names the user gave their forces / fixtures, in project order (the server's "load 0" is the first one). */
export interface ItemNames {
  loads: readonly string[];
  supports: readonly string[];
}

const nameOf = (kind: 'load' | 'support', i: number, names?: ItemNames): string => {
  const list = kind === 'load' ? names?.loads : names?.supports;
  const given = list?.[i]?.trim();
  const generic = `${kind === 'load' ? 'Force' : 'Fixture'} ${i + 1}`;
  return given ? `${generic} "${given}"` : generic;
};

/** Problem.validate() wording (topop/core/problem.py) -> what to change in the GUI. */
function runIssue(issue: string, names?: ItemNames): string {
  let m: RegExpMatchArray | null;
  if (issue === 'no loads defined') return 'There is no force yet: select faces, then Boundary Conditions > Force';
  if (issue === 'no supports defined') return 'There is no fixture yet: select the faces that are bolted or clamped, then Boundary Conditions > Fixture';
  if ((m = issue.match(/^(load|support) (\d+) resolves to zero nodes$/)))
    return `${nameOf(m[1] as 'load' | 'support', Number(m[2]), names)} touches no grid nodes: its faces lie outside the design space or the region is too small. Reselect it, or raise the resolution`;
  if ((m = issue.match(/^(load|support) (\d+) has nodes not attached to active elements$/)))
    return `${nameOf(m[1] as 'load' | 'support', Number(m[2]), names)} reaches into empty space (outside the part or inside a keep-out body). Reselect it or move the keep-out body`;
  if ((m = issue.match(/^support (\d+) fixes no DOF$/)))
    return `${nameOf('support', Number(m[1]), names)} blocks no direction: tick X, Y and/or Z on it`;
  if ((m = issue.match(/^supports leave (\d+) rigid-body mode\(s\) free/)))
    return `The fixtures do not hold the part still: it can still slide or spin (${m[1]} free motion${m[1] === '1' ? '' : 's'}). Tick more directions (X / Y / Z) on a fixture, or add a second fixture somewhere else`;
  if (issue === 'no free design elements (everything is passive)')
    return 'Nothing is left to optimize: keep-in bodies cover the whole part. Make them smaller or remove one';
  if ((m = issue.match(/^load case (\d+) has zero total force$/)))
    return `Load case ${m[1]} has no force: enter a non-zero force (X, Y or Z)`;
  if ((m = issue.match(/^load case (\d+) acts only on fixed DOFs/)))
    return `Load case ${m[1]} pushes only where the part is fixed, so nothing is loaded. Move the force away from the fixture, or free that direction`;
  return issue;
}

const STEP_MISSING = /STEP import needs OpenCascade/;
const SINGULAR = 'stiffness matrix is singular or badly conditioned: check supports'; // topop/core/solver.py
const CONNECTION =
  'Lost connection to the top-op engine. Is it still running? Start top-op again (desktop app, or `topop serve`), then retry.';

/** A server `detail` string (HTTPException) -> plain words. `names` maps "load 0" style indices to the user's names. */
export function explainServerText(status: number, raw: string, names?: ItemNames): Explained {
  let m: RegExpMatchArray | null;
  if ((m = raw.match(/^project is not runnable: (.*)$/s))) {
    const issues = m[1]!.split('; ').map((i) => runIssue(i, names));
    return { text: `The study is not ready to run. ${issues.join('. ')}.`, details: raw };
  }
  if (STEP_MISSING.test(raw))
    return {
      text: 'STEP support is not installed in this copy of top-op. Export an STL from your CAD, or install the full version (the desktop app includes STEP).',
      details: raw,
    };
  if ((m = raw.match(/^could not load '([^']*)' mesh: file_type '[^']*' not supported/)))
    return { text: `top-op opens STL, STEP, 3MF, OBJ and PLY files; ".${m[1]}" is not one of them.`, details: raw };
  if (raw === 'file contains no triangle meshes' || /could not parse mesh/.test(raw))
    return { text: 'The file holds no triangles top-op can read. Export it again from your CAD (binary STL or STEP) and retry.', details: raw };
  if (raw === SINGULAR)
    return { text: 'The solver could not find a stable answer: the part is not held still. Check the fixtures (tick more directions or add another one).', details: raw };
  if (/^(mesh|project|run) \S+ not found$/.test(raw))
    return { text: `The top-op engine does not have this ${raw.split(' ')[0]} any more (its data folder was cleared or another computer is connected). Re-import or re-open it.`, details: raw };
  if (status === 413) return { text: 'The file is too large for top-op to accept. Simplify the mesh or raise TOPOP_MAX_UPLOAD_MB.', details: raw };
  if (status >= 500 && /^(Internal Server Error|HTTP 5\d\d)$/.test(raw))
    return { text: 'The top-op engine hit an unexpected error. Help > About > Copy diagnostics, and report it with what you were doing.', details: raw };
  if (status === 403 && /cross-site/.test(raw)) return { text: 'Request refused: top-op only accepts requests from this computer.', details: raw };
  return { text: raw, details: null };
}

/** fetch() itself rejected (server stopped, wrong port): a TypeError with "Failed to fetch" / "NetworkError". */
export function explainNetwork(e: unknown): Explained {
  return { text: CONNECTION, details: e instanceof Error ? `${e.name}: ${e.message}` : String(e) };
}

/** A run's `error` string (RunInfo.error) in plain words; engine wording is kept as details. */
export function explainRunError(raw: string, names?: ItemNames): Explained {
  if (/MemoryError|out of memory|Unable to allocate/i.test(raw))
    return { text: 'The run ran out of memory. Lower the resolution (Domain > Resolution) and run again.', details: raw };
  return explainServerText(500, raw, names);
}
