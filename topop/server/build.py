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
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np
import trimesh

from topop.core import loads, solidcheck, symcheck
from topop.core.memory import default_memory_cap, describe_cap
from topop.core.problem import (
    HEX8_OFFSETS,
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
    voxelize_mesh,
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


# share of max_iter after which runs typically stop on the objective plateau (trials: 0.64-0.70
# for OC; a heaviside projection only reaches beta 64 at 70 % of max_iter)
TYPICAL_STOP = 0.7
TYPICAL_STOP_PROJECTION = 0.85


def typical_total_seconds(params: ParamsSpec, est_sec_per_iter: float | None) -> float | None:
    """Expected wall time of a run that stops on the plateau (`TYPICAL_STOP` x max_iter), next
    to `est_total_s`, the max_iter upper bound."""
    if est_sec_per_iter is None:
        return None
    from topop.core import fem

    frac = TYPICAL_STOP_PROJECTION if params.heaviside else TYPICAL_STOP
    setup = getattr(fem, "_SETUP_ITERS", 0)
    return float(est_sec_per_iter) * (round(frac * int(params.max_iter)) + setup)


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
        f"{need / 1e9:.1f} GB to voxelize, above the {cap / 1e9:.1f} GB memory cap "
        f"({describe_cap(cap)}); "
        f"lower elements_along_longest ({project.grid.elements_along_longest})"
    )
    raise ProblemInvalid([msg])


MIN_RMIN = 1.5  # voxels: below this the filter barely smooths (min_feature never sets less)
MAX_RMIN = 50.0  # voxels: far beyond any useful filter, and its FFT grows with rmin^3


def rmin_refusal(rmin: float) -> str | None:
    """Why an rmin given by hand (set_params, create_project) is refused: it does not filter at
    all (<= 1) or is far too large (> MAX_RMIN, likely mesh units); None if acceptable."""
    if rmin <= 1.0:
        return (
            f"rmin={rmin:g} is no filter at all (a 1-voxel cone keeps every cell as it is: "
            "checkerboard); use 1.5-3"
        )
    if rmin > MAX_RMIN:
        return (
            f"rmin {rmin:g} is too large: it is in voxels (element widths), not in the "
            f"mesh's units; typical values are 1.5-3, at most {MAX_RMIN:g}"
        )
    return None


def rmin_warning(rmin: float) -> str | None:
    """The one rmin note of voxel stats and run stats (case files may carry any rmin >= 1):
    barely filtering (< MIN_RMIN), no filter (<= 1), or too large (the run is refused)."""
    if rmin > MAX_RMIN:
        return f"{rmin_refusal(rmin)}; a run is refused"
    if rmin >= MIN_RMIN:
        return None
    if rmin > 1.0:
        return (
            f"rmin={rmin:g} barely filters (neighbor weight {rmin - 1:.2g} against {rmin:g} in "
            f"the cell itself): checkerboards are likely; set rmin {MIN_RMIN:g}-3"
        )
    return (
        f"rmin={rmin:g} is no filter (a 1-voxel cone keeps every cell as it is): expect a "
        "checkerboard whose compliance is not comparable; set rmin 1.5-3"
    )


def _check_rmin(project: ProjectIn) -> None:
    rmin = project.params.rmin
    if rmin > MAX_RMIN:
        raise ProblemInvalid([rmin_refusal(rmin) or ""])


def filter_extra_bytes(project: ProjectIn, shape: tuple[int, int, int]) -> int:
    """Filter memory above that of the default rmin (which estimate_bytes is calibrated with)."""
    from topop.core.filters import filter_bytes

    base = filter_bytes(shape, ParamsSpec().rmin)
    return max(0, 2 * (filter_bytes(shape, project.params.rmin) - base))  # Hs + one pass


def _check_solve_memory(
    project: ProjectIn, n_active: int, n_cases: int, shape: tuple[int, int, int] | None = None
) -> int:
    """Estimated run bytes; ProblemInvalid when they exceed the memory cap."""
    _check_rmin(project)
    cap = memory_cap(project)
    extra = filter_extra_bytes(project, shape) if shape is not None else 0
    need = estimate_bytes(n_active, project.params.dtype, n_cases) + extra
    if need > cap:
        lo, hi = 0, n_active  # largest element count that fits; n_active scales with eal^3
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if estimate_bytes(mid, project.params.dtype, n_cases) + extra <= cap:
                lo = mid
            else:
                hi = mid - 1
        eal = project.grid.elements_along_longest
        fits = max(4, int(0.95 * eal * (lo / n_active) ** (1 / 3)))  # margin: surface effects
        msg = (
            f"{n_active:,} active elements ({n_cases} load case(s)) need about "
            f"{need / 1e9:.1f} GB, above the {cap / 1e9:.1f} GB memory cap "
            f"({describe_cap(cap)}); lower "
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
    stats["est_bytes"] = estimate_bytes(n_active, project.params.dtype) + filter_extra_bytes(
        project, tuple(grid.shape)
    )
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
    if project.params.overhang is not None:  # keep-ins over space no material can fill
        stats["warnings"] += overhang_warnings(project, domain, passive)
    return stats


def overhang_warnings(project: ProjectIn, domain: BuiltDomain, passive: np.ndarray) -> list[str]:
    def masks() -> dict[str, np.ndarray]:
        if domain.zone is None:
            return {}
        return {
            label.split(" ")[0]: domain.zone == i
            for i, (label, mode) in enumerate(
                zip(domain.zone_labels, domain.zone_modes, strict=True)
            )
            if mode == "keep_in"
        }

    _, out = solidcheck.keep_in_overhang(
        domain.active, domain.active, passive, domain.grid, project.params.overhang, masks
    )
    return out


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
    mesh (STEP: B-rep faces). A surface selection on a keep-in body ("ref:<id>") is clipped to the
    nodes of that body's solid cells: the face tolerance (~1.3 h) must not spill the load onto
    free design cells around it. The one entry point to use."""
    meshes = domain.meshes_world
    sel = facets_to_faces(sel, meshes, domain.meshes_raw)
    out = resolve_selection(sel, domain.grid, domain.active, meshes)
    key = sel.get("mesh_id")
    if (
        out.size
        and sel.get("kind") in ("faces", "facets", "normal")
        and isinstance(key, str)
        and key.startswith("ref:")
        and key in meshes
    ):
        cells = voxelize_mesh(meshes[key], domain.grid)[0] & domain.active
        cells &= np.asarray(domain.passive) == 1  # a keep-in (keep-out cells are not solid)
        if cells.any():
            corners = np.argwhere(cells)[:, None, :] + HEX8_OFFSETS[None, :, :]
            body = np.ravel_multi_index(tuple(corners.reshape(-1, 3).T), domain.grid.node_shape)
            clipped = out[np.isin(out, body)]
            if clipped.size:
                out = clipped
    return out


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


def _pin_point(ld: LoadSpec, nodes: np.ndarray, domain: BuiltDomain, w: np.ndarray | None):
    """A bearing load without `point` acts on the hole axis (the weighted node centroid projected
    onto it), so a pin force has no moment about the pin from voxel asymmetry; None when the
    holes are not coaxial."""
    if ld.distribution != "bearing" or ld.point is not None or w is None or not nodes.size:
        return None
    try:
        axes = _bearing_axes(ld.selection.model_dump(), domain)
    except ValueError:
        return None
    if not axes:
        return None
    ax = axes[0]
    for other in axes[1:]:  # all on one line (a clevis), else keep the centroid
        rel = other.point - ax.point
        off = rel - (rel @ ax.direction) * ax.direction
        if abs(abs(float(other.direction @ ax.direction)) - 1) > 1e-6 or (
            np.linalg.norm(off) > 0.5 * domain.grid.h
        ):
            return None
    c = loads.normalized_weights(w, nodes.size) @ loads.node_xyz(domain.grid, nodes)
    a = ax.point + float((c - ax.point) @ ax.direction) * ax.direction
    return tuple(float(v) for v in a)


def core_load(ld: LoadSpec, nodes: np.ndarray, domain: BuiltDomain, case: int) -> Load:
    """The `core.Load` of a resolved `LoadSpec`; ValueError when it cannot be applied (a moment on
    a single node, bearing on a surface that is not a hole, ...). A bearing load without `point`
    gets the point on the hole axis (`_pin_point`)."""
    weights = load_weights(ld, nodes, domain)
    point = None if ld.point is None else tuple(ld.point)
    point = point or _pin_point(ld, nodes, domain, weights)
    out = Load(
        nodes=nodes,
        force=tuple(ld.force),
        case=case,
        moment=tuple(ld.moment),
        point=point,
        weights=weights,
    )
    if nodes.size:
        loads.load_nodal_forces(out, loads.node_xyz(domain.grid, nodes))  # raises if not carried
    return out


def load_force_magnitudes(load: Load, grid: Grid) -> np.ndarray | None:
    """(n,) |nodal force| of a built load (zero on the unloaded side of a bearing bore); None
    when it cannot be computed."""
    nodes = np.asarray(load.nodes)
    if nodes.size == 0:
        return None
    try:
        f = loads.load_nodal_forces(load, loads.node_xyz(grid, nodes))
    except ValueError:
        return None
    return np.linalg.norm(f, axis=1)


AXIAL_WARN = 0.3  # bearing: warn when this share of |F| is along the hole axis
MOMENT_AXIAL_WARN = 0.15  # warn when the spider carries this share of a moment as bore shear


def load_summary(ld: LoadSpec, nodes: np.ndarray, domain: BuiltDomain) -> dict:
    """What a load does on the grid, as the run applies it: `n_loaded` nodes carry force (fewer
    than the selection for a bearing load), their `loaded_bbox`, the weighted `centroid` the
    spider acts about and `moment_at_centroid` (moment + (point - centroid) x force), plus
    `nodal_force` (n,) |f| per selected node. Bearing loads also get `axial_share`, the part of
    |F| along the hole axis. Empty when the load cannot be applied."""
    nodes = np.asarray(nodes, dtype=np.int64)
    if nodes.size == 0:
        return {}
    try:
        built = core_load(ld, nodes, domain, ld.case)
        f = loads.load_nodal_forces(built, loads.node_xyz(domain.grid, nodes))
    except ValueError:
        return {}
    xyz = loads.node_xyz(domain.grid, nodes)
    w = loads.normalized_weights(built.weights, nodes.size)
    c = w @ xyz
    M = np.asarray(ld.moment, dtype=np.float64)
    if built.point is not None:  # given, or the pin axis of a bearing load
        M = M + np.cross(np.asarray(built.point, dtype=np.float64) - c, np.asarray(ld.force))
    mag = np.linalg.norm(f, axis=1)
    loaded = mag > 1e-12 * float(mag.sum()) if mag.sum() > 0 else np.ones(nodes.size, bool)
    if not loaded.any():  # non-finite forces (refused by load_range_error before a run)
        loaded = np.ones(nodes.size, bool)
    out: dict = {
        "n_loaded": int(loaded.sum()),
        "loaded_bbox": [xyz[loaded].min(0).tolist(), xyz[loaded].max(0).tolist()],
        "centroid": c.tolist(),
        "moment_at_centroid": M.tolist(),
        "nodal_force": mag,
    }
    axes: list = []
    if ld.distribution == "bearing" or np.linalg.norm(M) > 0:
        try:  # the selection is a hole (or several)
            axes = _bearing_axes(ld.selection.model_dump(), domain)
        except ValueError:
            axes = []
    F = np.asarray(ld.force, dtype=np.float64)
    if ld.distribution == "bearing" and axes and np.linalg.norm(F) > 0:
        share = max(abs(float(F @ ax.direction)) for ax in axes) / float(np.linalg.norm(F))
        out["axial_share"] = share
    m_norm = float(np.linalg.norm(M))
    if axes and m_norm > 0 and ld.distribution != "bearing":
        # the part of the moment the spider carries by shear along the bore (axial nodal
        # forces): a loose pin can only take it by friction
        d = axes[0].direction
        axial = np.outer(f @ d, d)
        out["moment_axial_share"] = abs(float(np.cross(xyz - c, axial).sum(0) @ M)) / m_norm**2
    return out


MAX_LOAD_VALUE = 1e100  # |force|, |moment| components above this overflow the solve
MAX_POINT_DISTANCE = 1e6  # load point: at most this many domain diagonals from the domain


def load_range_error(ld: LoadSpec, domain: BuiltDomain) -> str | None:
    """Why a load's numbers cannot be meant (non-finite or absurdly large), or None."""
    for name in ("force", "moment"):
        v = np.asarray(getattr(ld, name, (0.0, 0.0, 0.0)), dtype=np.float64)
        if not np.all(np.isfinite(v)) or np.abs(v).max() > MAX_LOAD_VALUE:
            return f"{name} {tuple(v.tolist())} is out of range (|component| <= 1e100)"
    if ld.point is not None:
        g = domain.grid
        lo = np.asarray(g.origin, dtype=np.float64)
        hi = lo + g.h * np.asarray(g.shape, dtype=np.float64)
        diag = float(np.linalg.norm(hi - lo))
        p = np.asarray(ld.point, dtype=np.float64)
        far = np.linalg.norm(np.clip(p, lo, hi) - p) if np.all(np.isfinite(p)) else np.inf
        if far > MAX_POINT_DISTANCE * diag:
            return (
                f"point {tuple(p.tolist())} is far outside the part (domain "
                f"{lo.round(3).tolist()} to {hi.round(3).tolist()}); give it in the mesh's units"
            )
    return None


def load_summary_warnings(label: str, summary: Mapping) -> list[str]:
    out = []
    share = summary.get("axial_share")
    if share is not None and share > AXIAL_WARN:
        out.append(
            f"{label}: {100 * share:.0f} % of the force is along the hole axis; a bearing load "
            "spreads that part as shear over the loaded half of the bore wall, which a loose pin "
            "cannot apply; split it into a radial bearing load plus an axial load on the floor "
            "or shoulder the pin bears on (distribution 'area')"
        )
    m_share = summary.get("moment_axial_share")
    if m_share is not None and m_share > MOMENT_AXIAL_WARN:
        out.append(
            f"{label}: {100 * m_share:.0f} % of the moment is carried by shear along the bore "
            "(axial nodal forces), as by a bonded or press-fit pin; a slip-fit pin carries it "
            "only by friction: for that use distribution 'bearing' (a force at `point`), or "
            "apply the moment as opposite bearing forces on separate bores (one load each)"
        )
    return out


def plain_load(ld: LoadSpec) -> bool:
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
        bad = load_range_error(ld, domain)
        if bad:
            errors.append(f"{_label('load', ld)}: {bad}")
            continue
        if nodes.size and not plain_load(ld):
            try:
                core_load(ld, nodes, domain, ld.case)
            except ValueError as exc:
                errors.append(f"{_label('load', ld)}: {exc}")
                continue
            if ld.distribution == "bearing" or any(ld.moment) or ld.point is not None:
                summary = load_summary(ld, nodes, domain)
                warnings += load_summary_warnings(_label("load", ld), summary)
    support_nodes = [resolve("support", sp) for sp in project.supports]
    return load_nodes, support_nodes, warnings, errors


def run_params(spec: ParamsSpec) -> RunParams:
    names = {f.name for f in dataclasses.fields(RunParams)}
    fields = {k: v for k, v in spec.model_dump().items() if k in names}
    fields["symmetry"] = tuple(SymmetryPlane(s.axis, s.position) for s in spec.symmetry)
    fields.setdefault("memory_cap_bytes", default_memory_cap())
    return RunParams(**fields)


def params_warnings(spec: ParamsSpec) -> list[str]:
    """Notes about parameter combinations that do not do what they look like they do.

    Not part of the cached domain (`BuiltDomain.warnings`): params do not change the voxels.
    """
    out: list[str] = []
    if (note := rmin_warning(spec.rmin)) is not None:
        out.append(note)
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


_CORE_REF = re.compile(r"\b(load case|load|support) (\d+)\b")


def project_wording(issues: Sequence[str], project: ProjectIn, case_index: Mapping) -> list[str]:
    """`Problem.validate` issues in the project's terms: its load case numbers (build_problem
    renumbers them 0..k-1) with the L# of each case, and L# / F# for load / support indices."""
    case_of = {i: c for c, i in case_index.items()}

    def sub(m: re.Match) -> str:
        what, i = m.group(1), int(m.group(2))
        if what == "load case":
            c = case_of.get(i, i)
            labels = [f"L{k + 1}" for k, ld in enumerate(project.loads) if ld.case == c]
            return f"load case {c}" + (f" ({', '.join(labels)})" if labels else "")
        return f"{'L' if what == 'load' else 'F'}{i + 1}"

    return [_CORE_REF.sub(sub, msg) for msg in issues]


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
    est = _check_solve_memory(
        project, int(domain.stats["n_active"]), n_cases, tuple(domain.grid.shape)
    )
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
    issues = sel_errors + project_wording(problem.validate(), project, case_index)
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
