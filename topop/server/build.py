"""Project document (`schemas.ProjectIn`) -> voxel domain -> solvable `Problem`.

The single place that does this; the server, `topop run` and `topop mcp` all go through it.

Mesh keys: every mesh is keyed by `mesh_id` (server) or `path` (CLI case files). Selections
name meshes by that key. Two aliases are always present: `"design"` (the design mesh) and
`"ref:<RefModel.id>"` (each reference model, world space). When the design mesh and a reference
model share a key, the plain key means the design mesh (that is what the GUI's face picks refer to).

Facet ids are listed on the raw (untransformed) mesh (`/meshes/{id}/facets`, `topop describe`), so
`facets` selections are turned into triangle ids on the raw mesh and resolved on the world mesh
(triangle ids survive the transform; facet ids do not under a non-uniform scale).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np
import trimesh

from topop.core import loads, symcheck
from topop.core.problem import (
    Grid,
    Load,
    Material,
    Problem,
    RunParams,
    Support,
    SymmetryPlane,
)
from topop.core.selection import faces_from_normal, facet_faces, resolve_selection
from topop.core.step import facet_triangles
from topop.core.voxelize import (
    apply_transform,
    domain_grid,
    domain_stats,
    transform_matrix,
    voxelize_domain,
)
from topop.server.schemas import LoadSpec, MaterialSpec, ParamsSpec, ProjectIn

DESIGN = "design"
SLOW_ACTIVE = 150_000
OOM_ACTIVE = 300_000
# peak bytes per grid cell of voxelization + stats + selections (measured 21-25 B on 8-16M cells,
# closed and open meshes): grids above memory_cap_bytes / this are refused before voxelizing
VOXEL_BYTES_PER_CELL = 50

MeshResolver = Callable[[str], trimesh.Trimesh]


class ProjectMeshes(dict[str, trimesh.Trimesh]):
    """World-space meshes by key (a plain dict to every caller) + `raw`: the untransformed mesh
    under the same keys, which facet ids refer to."""

    def __init__(self, *args, raw: dict[str, trimesh.Trimesh] | None = None, **kw):
        super().__init__(*args, **kw)
        self.raw: dict[str, trimesh.Trimesh] = dict(raw or {})


@dataclass
class BuiltDomain:
    grid: Grid
    active: np.ndarray  # bool (nx,ny,nz)
    passive: np.ndarray  # int8 (nx,ny,nz)
    stats: dict  # `VoxelStats` fields
    warnings: list[str]
    meshes_world: dict[str, trimesh.Trimesh]
    # untransformed meshes under the keys of `meshes_world` (empty: facets resolve on the world mesh)
    meshes_raw: dict[str, trimesh.Trimesh] = field(default_factory=dict, kw_only=True)
    # int16 per cell: index into zone_labels/zone_modes of the zone that set it, -1 none
    zone: np.ndarray | None = field(default=None, kw_only=True)
    zone_labels: list[str] = field(default_factory=list, kw_only=True)  # "B3 (bolt heads)"
    zone_modes: list[str] = field(default_factory=list, kw_only=True)


@dataclass
class BuiltProblem(BuiltDomain):
    problem: Problem
    resolved: dict[str, np.ndarray]  # full-grid node ids per load/support id
    params: RunParams = field(default_factory=RunParams)


class ProblemInvalid(ValueError):
    """The project builds but is not runnable; `issues` lists why (Problem.validate() wording)."""

    def __init__(self, issues: Sequence[str]):
        self.issues = list(issues)
        super().__init__("project is not runnable: " + "; ".join(self.issues))


def mesh_key(ref) -> str | None:
    """`MeshRef` / `RefModel` -> the key its mesh is stored under (mesh_id, else path)."""
    return ref.mesh_id or ref.path or None


def _world(raw: trimesh.Trimesh, t16: Sequence[float]) -> trimesh.Trimesh:
    # identity -> share the (read-only) raw mesh: same face ids, no copy of a large mesh
    if np.allclose(transform_matrix(t16), np.eye(4)):
        return raw
    return apply_transform(raw, t16)


def load_project_meshes(project: ProjectIn, resolver: MeshResolver) -> ProjectMeshes:
    """World-space meshes of the project keyed by mesh key, plus the `design` / `ref:<id>` aliases;
    `.raw` holds the untransformed mesh under every key.

    `resolver(key)` returns the raw (untransformed) mesh. Meshes must be treated as read-only.
    """
    design = project.design_mesh
    dkey = mesh_key(design) if design is not None else None
    if design is None or dkey is None:
        raise ValueError("project has no design mesh")
    raw: dict[str, trimesh.Trimesh] = {}

    def get(key: str) -> trimesh.Trimesh:
        if key not in raw:
            raw[key] = resolver(key)
        return raw[key]

    out = ProjectMeshes()
    for ref in project.ref_models:
        key = mesh_key(ref)
        if key is None:
            continue
        world = _world(get(key), ref.transform)
        out[f"ref:{ref.id}"] = world
        out.raw[f"ref:{ref.id}"] = raw[key]
        if key not in out:
            out[key], out.raw[key] = world, raw[key]
    world = _world(get(dkey), design.transform)
    out[dkey] = out[DESIGN] = world
    out.raw[dkey] = out.raw[DESIGN] = raw[dkey]
    return out


def domain_key(project: ProjectIn) -> str:
    """Hash of every field the voxel domain depends on (cache key)."""
    d = project.design_mesh
    payload = {
        "design": None if d is None else [d.mesh_id, d.path, list(d.transform)],
        # name: the zone warnings (cached with the domain) name each body "B3 (name)"
        "refs": [
            [r.id, r.mesh_id, r.path, list(r.transform), r.mode, r.name] for r in project.ref_models
        ],
        "grid": project.grid.model_dump(),
        "dtype": project.params.dtype,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def estimate_sec_per_iter(n_active: int, n_cases: int = 1, **kw) -> float:
    """`fem.estimate_seconds_per_iter` (keywords: stress, overhang, projection, mma, extent,
    volfrac)."""
    try:
        from topop.core import fem

        fn = getattr(fem, "estimate_seconds_per_iter", None)
        if fn is not None:
            return float(fn(n_active, n_cases, **kw))
    except ImportError:
        pass
    return max(0.05, 2e-4 * n_active * n_cases)


def active_extent(active: np.ndarray) -> tuple[int, int, int]:
    """Sides (in cells) of the active region's bounding box."""
    ext = []
    for a in range(3):
        idx = np.flatnonzero(np.asarray(active).any(axis=tuple(k for k in range(3) if k != a)))
        ext.append(int(idx[-1] - idx[0] + 1) if idx.size else 1)
    return ext[0], ext[1], ext[2]


def run_estimates(project: ProjectIn, active: np.ndarray, n_active: int) -> dict:
    """`est_sec_per_iter` and `est_total_s` (max_iter iterations plus set-up) for the project's
    load cases and params, on an otherwise idle machine."""
    from topop.core import fem

    p = project.params
    n_cases = max(1, len({ld.case for ld in project.loads}))
    kw = {
        "stress": p.stress_limit is not None,
        "overhang": p.overhang is not None,
        "projection": bool(p.heaviside),
        "mma": p.optimizer == "mma" or p.stress_limit is not None,
        "extent": active_extent(active),
        "volfrac": float(p.volfrac),
    }
    out = {"est_sec_per_iter": estimate_sec_per_iter(n_active, n_cases, **kw)}
    total = getattr(fem, "estimate_total_seconds", None)
    out["est_total_s"] = (
        float(total(n_active, int(p.max_iter), n_cases, **kw)) if total is not None else None
    )
    return out


def zone_labels(project: ProjectIn) -> list[str]:
    """Body label per reference model, as list_entities numbers them: "B3 (bolt heads)"."""
    d = project.design_mesh
    first = 2 if d is not None and d.mesh_id else 1
    out = []
    for i, ref in enumerate(project.ref_models):
        out.append(f"B{first + i} ({ref.name})" if ref.name else f"B{first + i}")
    return out


def estimate_bytes(n_active: int, dtype: str = "float64", n_cases: int = 1) -> int:
    from topop.core.fem import Assembler

    return int(Assembler.estimate_bytes(n_active, np.dtype(dtype), n_cases))


def memory_cap(project: ProjectIn) -> int:
    return int(run_params(project.params).memory_cap_bytes)


def _check_voxel_memory(project: ProjectIn, grid: Grid) -> None:
    """ProblemInvalid when voxelizing `grid` alone would exceed the memory cap."""
    cap = memory_cap(project)
    n_cells = grid.nel
    need = VOXEL_BYTES_PER_CELL * n_cells
    if need <= cap:
        return
    nx, ny, nz = grid.shape
    msg = (
        f"grid {nx} x {ny} x {nz} = {n_cells / 1e6:.0f}M cells needs about "
        f"{need / 1e9:.1f} GB to voxelize, above the {cap / 1e9:.1f} GB memory cap; "
        f"lower elements_along_longest ({project.grid.elements_along_longest})"
    )
    raise ProblemInvalid([msg])


def _check_solve_memory(project: ProjectIn, n_active: int, n_cases: int) -> int:
    """Estimated run bytes; ProblemInvalid when they exceed the memory cap."""
    cap = memory_cap(project)
    need = estimate_bytes(n_active, project.params.dtype, n_cases)
    if need > cap:
        lo, hi = 0, n_active  # largest element count that fits; n_active scales with eal^3
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if estimate_bytes(mid, project.params.dtype, n_cases) <= cap:
                lo = mid
            else:
                hi = mid - 1
        eal = project.grid.elements_along_longest
        fits = max(4, int(0.95 * eal * (lo / n_active) ** (1 / 3)))  # margin: surface effects
        msg = (
            f"{n_active:,} active elements ({n_cases} load case(s)) need about "
            f"{need / 1e9:.1f} GB, above the {cap / 1e9:.1f} GB memory cap; lower "
            f"elements_along_longest ({eal}) to about {fits}"
        )
        raise ProblemInvalid([msg])
    return need


def size_warnings(n_active: int) -> list[str]:
    if n_active > OOM_ACTIVE:
        return [f"{n_active:,} active elements: likely out of memory; lower the resolution"]
    if n_active > SLOW_ACTIVE:
        return [f"{n_active:,} active elements: slow on 16 GB machines"]
    return []


def build_domain_from_project(
    project: ProjectIn, meshes_world: dict[str, trimesh.Trimesh]
) -> BuiltDomain:
    """Voxelize design + reference models onto the project grid and fill in `VoxelStats`."""
    if DESIGN not in meshes_world:
        raise ValueError("project has no design mesh")
    design = meshes_world[DESIGN]
    warnings: list[str] = []
    refs: list[tuple[trimesh.Trimesh, str]] = []
    labels: list[str] = []
    for ref, label in zip(project.ref_models, zone_labels(project), strict=True):
        mesh = meshes_world.get(f"ref:{ref.id}")
        if mesh is None:
            warnings.append(f"reference model {label} has no mesh; ignored")
        else:
            refs.append((mesh, ref.mode))
            labels.append(label)
    eal, padding = project.grid.elements_along_longest, project.grid.padding
    _check_voxel_memory(project, domain_grid(design, refs, eal, padding))
    vox = voxelize_domain(design, refs, eal, padding, labels)
    grid, active, passive = vox.grid, vox.active, vox.passive
    warnings += vox.warnings
    if not design.is_watertight and not any("watertight" in s for s in warnings):
        warnings.append("design mesh is not watertight; the voxelization may be approximate")
    stats = domain_stats(grid, active, passive)
    n_active = stats["n_active"]
    warnings += size_warnings(n_active)
    stats["est_bytes"] = estimate_bytes(n_active, project.params.dtype)
    stats["est_sec_per_iter"] = estimate_sec_per_iter(n_active)
    stats["est_total_s"] = None  # needs the loads and params: `project_voxel_stats`
    stats["warnings"] = list(warnings)
    raw = getattr(meshes_world, "raw", {})
    return BuiltDomain(
        grid,
        active,
        passive,
        stats,
        warnings,
        meshes_world,
        meshes_raw=raw,
        zone=vox.zone,
        zone_labels=labels,
        zone_modes=[mode for _, mode in refs],
    )


def symmetric_passive(project: ProjectIn, domain: BuiltDomain) -> np.ndarray:
    """The domain's passive mask, made mirror-symmetric (within the active domain) for the
    project's symmetry planes; unchanged without planes."""
    planes = run_params(project.params).symmetry
    if not planes:
        return domain.passive
    snapped = symcheck.snap_planes(domain.grid, domain.active, planes)
    return symcheck.symmetrize_passive(domain.active, domain.passive, snapped)[0]


def symmetry_warnings(
    project: ProjectIn,
    domain: BuiltDomain,
    loads: Sequence,
    supports: Sequence,
    check_domain: bool = True,
) -> list[str]:
    """symcheck warnings for the project's planes; `loads` / `supports` are core Load / Support
    (or the same attributes), one per project load / support."""
    planes = run_params(project.params).symmetry
    if not planes:
        return []
    return symcheck.check(
        domain.grid,
        domain.active,
        domain.passive,
        planes,
        loads=loads,
        load_labels=[f"L{i + 1}" for i in range(len(loads))],
        supports=supports,
        support_labels=[f"F{i + 1}" for i in range(len(supports))],
        zone=domain.zone,
        zone_labels=domain.zone_labels,
        zone_modes=domain.zone_modes,
        domain=check_domain,
    )


def _passive_counts(active: np.ndarray, passive: np.ndarray) -> dict:
    return {
        "n_free": int((active & (passive == 0)).sum()),
        "n_passive_solid": int((active & (passive == 1)).sum()),
        "n_passive_void": int((active & (passive == -1)).sum()),
    }


def _checked_load(ld, nodes: np.ndarray, domain: BuiltDomain):
    """The load as the run builds it, for the symmetry check: through `core_load` (the run's
    load construction: distribution weights, moment, remote point) where this module has it, so
    voxel_stats and the run judge the same nodal forces; an equal split otherwise."""
    make = globals().get("core_load")
    if make is not None and np.asarray(nodes).size:
        try:
            return make(ld, nodes, domain, ld.case)
        except ValueError:  # reported by resolve_project_selections
            pass
    return SimpleNamespace(
        nodes=nodes,
        force=tuple(ld.force),
        moment=tuple(getattr(ld, "moment", None) or (0.0, 0.0, 0.0)),
        point=getattr(ld, "point", None),
        weights=None,
        case=ld.case,
    )


def project_voxel_stats(project: ProjectIn, domain: BuiltDomain) -> dict:
    """`VoxelStats` fields of the project: the domain's stats, the time estimate for its load
    cases and params, and every warning (domain, empty selections, params, symmetry)."""
    load_nodes, support_nodes, warnings, errors = resolve_project_selections(project, domain)
    loads = [_checked_load(ld, n, domain) for ld, n in zip(project.loads, load_nodes, strict=True)]
    supports = [
        SimpleNamespace(nodes=n, fix=tuple(sp.fix))
        for sp, n in zip(project.supports, support_nodes, strict=True)
    ]
    sym = symmetry_warnings(project, domain, loads, supports)
    passive = symmetric_passive(project, domain)
    stats = {**domain.stats, **_passive_counts(domain.active, passive)}
    stats.update(run_estimates(project, domain.active, int(stats["n_active"])))
    notes = params_warnings(project.params)
    stats["warnings"] = [*domain.warnings, *warnings, *errors, *notes, *sym]
    return stats


def step_facets_to_faces(sel: Mapping, meshes: Mapping[str, trimesh.Trimesh]) -> Mapping:
    """A `facets` selection on a STEP-sourced mesh -> the equivalent `faces` selection.

    Facet ids of a STEP mesh are B-rep faces (`/facets` table), not angle-grouped triangles, so
    `core.selection` must never see them. Any other selection is returned unchanged.
    """
    if sel.get("kind") != "facets":
        return sel
    mesh = meshes.get(sel.get("mesh_id"))
    tris = None if mesh is None else facet_triangles(mesh, sel.get("facet_ids", []))
    if tris is None:
        return sel
    return {"kind": "faces", "mesh_id": sel["mesh_id"], "face_ids": tris.tolist()}


def facets_to_faces(
    sel: Mapping, meshes_world: Mapping[str, trimesh.Trimesh], meshes_raw: Mapping
) -> Mapping:
    """A `facets` selection -> the `faces` selection of the same triangles, facet ids taken on
    the RAW mesh (where they were listed). Without a raw mesh for the key: `step_facets_to_faces`
    (facets of other meshes then resolve on the world mesh). Other selections are unchanged."""
    if sel.get("kind") != "facets":
        return sel
    key = sel.get("mesh_id")
    raw, world = meshes_raw.get(key), meshes_world.get(key)
    if raw is None or world is None or len(raw.faces) != len(world.faces):
        return step_facets_to_faces(sel, meshes_world)
    ids = sel.get("facet_ids", [])
    tris = facet_triangles(raw, ids)
    if tris is None:
        tris = facet_faces(raw, float(sel.get("angle_deg", 5.0)), ids)
    return {"kind": "faces", "mesh_id": key, "face_ids": tris}


def resolve_sel(sel: Mapping, domain: BuiltDomain) -> np.ndarray:
    """`core.selection.resolve_selection` on the domain; facet ids are those listed for the raw
    mesh (STEP: B-rep faces). The one entry point to use."""
    meshes = domain.meshes_world
    sel = facets_to_faces(sel, meshes, domain.meshes_raw)
    return resolve_selection(sel, domain.grid, domain.active, meshes)


def _label(kind: str, item) -> str:
    return f"{kind} {item.name or item.id!r}"


def _bearing_axes(sel: Mapping, domain: BuiltDomain) -> list[loads.HoleAxis]:
    kind = sel.get("kind")
    if kind == "cylinder":
        return [loads.cylinder_selection_axis(sel.get("transform"), sel.get("size"))]
    if kind not in ("faces", "facets", "normal"):
        raise ValueError(
            f"bearing distribution needs the hole's surface (S# target, or a faces/facets/normal "
            f"or cylinder selection), not a {kind} selection"
        )
    meshes = domain.meshes_world
    if kind == "normal":
        mesh = meshes.get(sel.get("mesh_id"))
        if mesh is None:
            raise ValueError(f"selection refers to unknown mesh {sel.get('mesh_id')!r}")
        within = sel.get("within")
        box = None if within is None else np.asarray(within, dtype=np.float64).reshape(2, 3)
        ids = faces_from_normal(mesh, sel["direction"], float(sel.get("angle_deg", 10.0)), box)
        return loads.hole_axes(mesh, ids)
    sel = facets_to_faces(sel, meshes, domain.meshes_raw)
    mesh = meshes.get(sel.get("mesh_id"))
    if mesh is None:
        raise ValueError(f"selection refers to unknown mesh {sel.get('mesh_id')!r}")
    if sel.get("kind") == "facets":
        ids = facet_faces(mesh, float(sel.get("angle_deg", 5.0)), sel.get("facet_ids", []))
    else:
        ids = np.asarray(sel.get("face_ids", []), dtype=np.int64)
    return loads.hole_axes(mesh, ids)


def load_weights(ld: LoadSpec, nodes: np.ndarray, domain: BuiltDomain) -> np.ndarray | None:
    """Per-node weights of `ld.distribution` (None = equal split). ValueError if impossible."""
    if ld.distribution == "uniform" or nodes.size == 0:
        return None
    if ld.distribution == "area":
        return loads.area_weights(domain.grid, domain.active, nodes)
    axes = _bearing_axes(ld.selection.model_dump(), domain)
    wall = loads.vector_areas(domain.grid, domain.active, nodes)
    xyz = loads.node_xyz(domain.grid, nodes)
    return loads.bearing_weights(xyz, ld.force, axes, vector_area=wall)


def core_load(ld: LoadSpec, nodes: np.ndarray, domain: BuiltDomain, case: int) -> Load:
    """The `core.Load` of a resolved `LoadSpec`; ValueError when it cannot be applied (a moment on
    a single node, bearing on a surface that is not a hole, ...)."""
    out = Load(
        nodes=nodes,
        force=tuple(ld.force),
        case=case,
        moment=tuple(ld.moment),
        point=None if ld.point is None else tuple(ld.point),
        weights=load_weights(ld, nodes, domain),
    )
    if nodes.size:
        loads.load_nodal_forces(out, loads.node_xyz(domain.grid, nodes))  # raises if not carried
    return out


def _plain(ld: LoadSpec) -> bool:
    return ld.distribution == "uniform" and ld.point is None and not any(ld.moment)


def resolve_project_selections(
    project: ProjectIn, domain: BuiltDomain
) -> tuple[list[np.ndarray], list[np.ndarray], list[str], list[str]]:
    """(node ids per load, per support, warnings for empty selections, selection errors)."""
    warnings: list[str] = []
    errors: list[str] = []

    def resolve(kind: str, item) -> np.ndarray:
        try:
            nodes = resolve_sel(item.selection.model_dump(), domain)
        except ValueError as exc:
            errors.append(f"{_label(kind, item)}: {exc}")
            return np.zeros(0, dtype=np.int64)
        if nodes.size == 0:
            warnings.append(f"{_label(kind, item)} resolves to 0 nodes")
        return nodes

    load_nodes = [resolve("load", ld) for ld in project.loads]
    for ld, nodes in zip(project.loads, load_nodes, strict=True):
        if nodes.size and not _plain(ld):
            try:
                core_load(ld, nodes, domain, ld.case)
            except ValueError as exc:
                errors.append(f"{_label('load', ld)}: {exc}")
    support_nodes = [resolve("support", sp) for sp in project.supports]
    return load_nodes, support_nodes, warnings, errors


def run_params(spec: ParamsSpec) -> RunParams:
    names = {f.name for f in dataclasses.fields(RunParams)}
    fields = {k: v for k, v in spec.model_dump().items() if k in names}
    fields["symmetry"] = tuple(SymmetryPlane(s.axis, s.position) for s in spec.symmetry)
    return RunParams(**fields)


def params_warnings(spec: ParamsSpec) -> list[str]:
    """Notes about parameter combinations that do not do what they look like they do.

    Not part of the cached domain (`BuiltDomain.warnings`): params do not change the voxels.
    """
    out: list[str] = []
    if spec.stress_limit is not None and spec.optimizer == "oc":
        out.append(
            "stress_limit is set: the optimizer is forced to mma (oc has no stress constraint)"
        )
    if spec.overhang is not None:
        sign, axis = spec.overhang[0], spec.overhang[1]
        face = "min" if sign == "+" else "max"
        out.append(
            f"overhang {spec.overhang}: the base plate is the domain's {face} {axis} face "
            "(the part grows from it; no support structures are generated)"
        )
    return out


def material(spec: MaterialSpec) -> Material:
    return Material(E=spec.E, nu=spec.nu)


def _apply_symmetry(project: ProjectIn, domain: BuiltDomain, problem: Problem) -> list[str]:
    """Symmetry warnings for the built loads/supports (the domain asymmetry is reported by the
    optimizer itself); makes `problem.passive` mirror-symmetric."""
    if not project.params.symmetry:
        return []
    loads = [
        SimpleNamespace(
            nodes=pl.nodes,
            force=pl.force,
            moment=getattr(pl, "moment", (0.0, 0.0, 0.0)),
            point=getattr(pl, "point", None),
            weights=getattr(pl, "weights", None),
            case=ld.case,
        )
        for ld, pl in zip(project.loads, problem.loads, strict=True)
    ]
    out = symmetry_warnings(project, domain, loads, problem.supports, check_domain=False)
    problem.passive = symmetric_passive(project, domain)
    return out


def build_problem(
    project: ProjectIn,
    meshes_world: dict[str, trimesh.Trimesh],
    domain: BuiltDomain | None = None,
) -> BuiltProblem:
    """Resolve every load/support and assemble the `Problem`. ProblemInvalid if not runnable.

    Load cases are renumbered to the ones in use (sorted), so cases {0, 15} become {0, 1}.
    A run that would exceed the memory cap is refused before anything is resolved.
    """
    if domain is None:
        domain = build_domain_from_project(project, meshes_world)
    case_index = {c: i for i, c in enumerate(sorted({ld.case for ld in project.loads}))}
    n_cases = max(1, len(case_index))
    est = _check_solve_memory(project, int(domain.stats["n_active"]), n_cases)
    load_nodes, support_nodes, sel_warnings, sel_errors = resolve_project_selections(
        project, domain
    )
    core_loads = []
    for ld, n in zip(project.loads, load_nodes, strict=True):
        try:
            core_loads.append(core_load(ld, n, domain, case_index[ld.case]))
        except ValueError:  # reported in sel_errors by resolve_project_selections
            core_loads.append(Load(nodes=n, force=tuple(ld.force), case=case_index[ld.case]))
    problem = Problem(
        grid=domain.grid,
        active=domain.active,
        passive=domain.passive,
        material=material(project.material),
        loads=core_loads,
        supports=[
            Support(nodes=n, fix=tuple(sp.fix))
            for sp, n in zip(project.supports, support_nodes, strict=True)
        ],
    )
    sym_warnings = _apply_symmetry(project, domain, problem)
    issues = sel_errors + problem.validate()
    if issues:
        raise ProblemInvalid(issues)
    warnings = [*domain.warnings, *sel_warnings, *params_warnings(project.params), *sym_warnings]
    stats = {
        **domain.stats,
        **_passive_counts(problem.active, problem.passive),
        **run_estimates(project, domain.active, int(domain.stats["n_active"])),
    }
    return BuiltProblem(
        grid=domain.grid,
        active=domain.active,
        passive=problem.passive,
        stats={**stats, "est_bytes": est, "warnings": list(warnings)},
        warnings=warnings,
        meshes_world=domain.meshes_world,
        meshes_raw=domain.meshes_raw,
        problem=problem,
        resolved={
            **{sp.id: n for sp, n in zip(project.supports, support_nodes, strict=True)},
            **{ld.id: n for ld, n in zip(project.loads, load_nodes, strict=True)},
        },
        params=run_params(project.params),
    )
