"""Numbered entities: the shared vocabulary of the user, the AI and the viewer.

S1.. surfaces   facet groups of the design mesh; S<n> is facet id n-1 of `describe_mesh` (ids
                rank facets by area, largest first, deterministic per mesh and angle), so the same
                mesh gets the same numbers in every session.
B1.. bodies     B1 = the design part, B2.. = the reference models in project order (keep_in /
                keep_out zones).
L1.. loads      the project's loads in order; F1.. supports (fixtures) likewise. Removing one
                renumbers the ones after it.
R1.. regions    members / nodes / plates / blobs of a finished run (`core.regions`), longest first.

Everything here works on a `Store`, so `topop mcp` (through `agent.Session`) and `topop serve`
(REST) build the same model. The viewer's selection is a small JSON file per project in the data
dir, so a viewer served by `topop serve` and an AI talking to `topop mcp` see the same selection.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import uuid
from collections import Counter, OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from scipy import ndimage

from topop.core.problem import Grid
from topop.core.regions import Region, keep_in_cells, region_summary, segment_regions
from topop.core.selection import compute_facets, node_xyz
from topop.core.step import META_FACE_TO_FACET
from topop.core.voxelize import transform_matrix
from topop.server.build import (
    DESIGN,
    load_project_meshes,
    load_summary,
    plain_load,
    resolve_project_selections,
)
from topop.server.schemas import FacetSelection, Project
from topop.server.store import NotFoundError, RunRecord, Store, now_iso

FACET_ANGLE = 5.0  # the angle S# numbers refer to (describe_mesh's default)
KINDS = {"S": "surfaces", "B": "bodies", "L": "loads", "F": "supports", "R": "regions"}
KIND_NAMES = {v: k for k, v in KINDS.items()}
REGION_THRESHOLD = 0.5
VIEWER_STATE_VERSION = 1
DEFAULT_MAX_BYTES = 1_500_000
MIN_MAX_BYTES = 10_000
MAX_MAX_BYTES = 8_000_000
DEFAULT_PREVIEW_CELLS = 200_000
NOISY_FACETS = 500  # above this many facets (and > 0.2 per triangle) the mesh is called noisy
# S# the viewer payload draws (the largest; every label still resolves): a noisy mesh gets the
# first VIEW_SURFACES_NOISY, a clean one (a CAD part with many holes) up to VIEW_SURFACES and
# what fits in a third of the payload budget
VIEW_SURFACES_NOISY = 300
VIEW_SURFACES = 2000
POLYLINE_POINTS = 24  # region polylines are thinned to at most this many points
RESULT_SMOOTH = 3  # Laplacian passes on the result iso-surface (as the PNG preview)
_REGION_CACHE: OrderedDict[tuple[str, str, float], list[Region]] = OrderedDict()
_REGION_CACHE_SIZE = 4
_REGION_LOCK = threading.Lock()
_TOKEN = re.compile(r"^([A-Za-z])(\d+)(?:-([A-Za-z])?(\d+))?$")


MAX_LABELS = 10_000
ACTIVE_RUN_STATUS = ("queued", "running")


class LabelError(ValueError):
    """A label that does not parse or names no entity; the message lists what exists."""


# ---- labels -------------------------------------------------------------------------------------


def parse_labels(text: str | Iterable[str]) -> list[str]:
    """'S3, s5-S7 L1' or ['S3', 'R2-4'] -> ['S3', 'S5', 'S6', 'S7', 'L1', 'R2', 'R3', 'R4'].

    Commas, semicolons and whitespace separate tokens; a range keeps one prefix ('S5-S7' or
    'S5-7'). Order is kept, duplicates dropped. LabelError for anything else.
    """
    parts = [text] if isinstance(text, str) else list(text)
    tokens: list[str] = []
    for part in parts:
        if not isinstance(part, str):
            raise LabelError(f"labels must be strings, got {part!r}")
        part = re.sub(r"\s*-\s*", "-", part.strip())
        tokens += [t for t in re.split(r"[\s,;]+", part) if t]
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        m = _TOKEN.match(tok)
        if m is None:
            raise LabelError(
                f"cannot read label {tok!r}: use S<n> (surface), B<n> (body), L<n> (load), "
                "F<n> (support), R<n> (result region); ranges like S5-S7; lists like S3,S5"
            )
        prefix, lo, prefix2, hi = m.group(1).upper(), int(m.group(2)), m.group(3), m.group(4)
        if prefix not in KINDS:
            raise LabelError(f"unknown label kind {prefix!r} in {tok!r} (use S, B, L, F or R)")
        if prefix2 is not None and prefix2.upper() != prefix:
            raise LabelError(f"a range keeps one kind: {tok!r}")
        end = lo if hi is None else int(hi)
        if lo < 1 or end < lo:
            raise LabelError(f"bad label range {tok!r} (numbers start at 1, low to high)")
        if end - lo > 10_000:
            raise LabelError(f"label range {tok!r} is too long")
        for n in range(lo, end + 1):
            label = f"{prefix}{n}"
            if label not in seen:
                seen.add(label)
                out.append(label)
                if len(out) > MAX_LABELS:
                    raise LabelError(f"too many labels (more than {MAX_LABELS})")
    return out


def compress_labels(labels: Sequence[str]) -> str:
    """['S1','S2','S3','S5'] -> 'S1-S3, S5' (order of first appearance per kind)."""
    by_kind: dict[str, list[int]] = {}
    for label in labels:
        by_kind.setdefault(label[0], []).append(int(label[1:]))
    chunks = []
    for prefix, nums in by_kind.items():
        nums = sorted(set(nums))
        start = prev = nums[0]
        for n in [*nums[1:], None]:
            if n is not None and n == prev + 1:
                prev = n
                continue
            chunks.append(
                f"{prefix}{start}" if start == prev else f"{prefix}{start}-{prefix}{prev}"
            )
            if n is not None:
                start = prev = n
    return ", ".join(chunks)


# ---- small helpers ------------------------------------------------------------------------------


def _r(obj: Any, sig: int = 6) -> Any:
    if isinstance(obj, float | np.floating):
        return float(f"{float(obj):.{sig}g}")
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return _r(obj.tolist(), sig)
    if isinstance(obj, dict):
        return {k: _r(v, sig) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_r(v, sig) for v in obj]
    return obj


def _unit(v: np.ndarray) -> list[float]:
    n = float(np.linalg.norm(v))
    return (v / n).tolist() if n > 0 else [0.0, 0.0, 0.0]


def b64(arr: np.ndarray, dtype: str) -> str:
    """Little-endian base64 of `arr` cast to `dtype` ('<f4', '<u4', '<u1')."""
    return base64.b64encode(np.ascontiguousarray(arr, dtype=dtype).tobytes()).decode("ascii")


def place_facets(
    facets: Sequence[dict], labels: np.ndarray, world: trimesh.Trimesh, m: np.ndarray
) -> list[dict]:
    """Facet rows of the raw mesh with their geometry in world space (`m`: the 4x4 placement).

    Ids, n_faces and kind stay (facet ids are always those of the raw mesh); area and bbox come
    from the facet's world triangles (exact); centroid, normal and axis are mapped; a radius is
    scaled by the transform across the axis (exact for rotations and uniform scale).
    """
    lin = m[:3, :3]
    normal_map = np.linalg.inv(lin).T
    order = np.argsort(labels, kind="stable")
    sorted_labels = labels[order]
    out = []
    for f in facets:
        lo, hi = np.searchsorted(sorted_labels, [f["id"], f["id"] + 1])
        tris = order[lo:hi]
        row = dict(f)
        if tris.size:
            xyz = world.vertices[world.faces[tris]].reshape(-1, 3)
            row["area"] = float(world.area_faces[tris].sum())
            row["bbox"] = [xyz.min(0).tolist(), xyz.max(0).tolist()]
        row["centroid"] = (lin @ np.asarray(f["centroid"], dtype=float) + m[:3, 3]).tolist()
        if any(f["normal"]):
            row["normal"] = _unit(normal_map @ np.asarray(f["normal"], dtype=float))
        if f.get("axis") is not None:
            axis = np.asarray(f["axis"], dtype=float)
            row["axis"] = _unit(lin @ axis)
            if f.get("radius") is not None:  # mean stretch of two directions across the axis
                u = np.cross(axis, [1.0, 0.0, 0.0] if abs(axis[0]) < 0.9 else [0.0, 1.0, 0.0])
                u /= np.linalg.norm(u)
                v = np.cross(axis, u)
                stretch = (np.linalg.norm(lin @ u) + np.linalg.norm(lin @ v)) / 2
                row["radius"] = float(f["radius"] * stretch)
        elif f.get("radius") is not None:  # sphere
            row["radius"] = float(f["radius"] * abs(np.linalg.det(lin)) ** (1 / 3))
        out.append(row)
    return out


def face_to_facet(mesh: trimesh.Trimesh, angle_deg: float = FACET_ANGLE) -> np.ndarray:
    """Facet id of every triangle of the raw mesh (STEP: its B-rep face's facet)."""
    labels = mesh.metadata.get(META_FACE_TO_FACET)
    if labels is None:
        labels = compute_facets(mesh, angle_deg)[1]
    return np.asarray(labels, dtype=np.int64)


# ---- runs and regions ---------------------------------------------------------------------------


def latest_run(store: Store, project_id: str) -> RunRecord | None:
    """The newest run of the project that has a density result (done or cancelled)."""
    for rec in reversed(store.list_runs()):
        if rec.info.project_id != project_id:
            continue
        with rec.lock:
            status = rec.info.status
        if status in ("done", "cancelled") and store.run_result(rec) is not None:
            return rec
    return None


def project_run(store: Store, project_id: str, run_id: str | None) -> RunRecord | None:
    """The run the entities refer to: `run_id` (must belong to the project) or the latest one."""
    if run_id is None:
        return latest_run(store, project_id)
    rec = store.get_run(run_id)
    if rec.info.project_id != project_id:
        raise ValueError(f"run {run_id} belongs to project {rec.info.project_id}, not {project_id}")
    return rec


def run_regions(
    store: Store, rec: RunRecord, threshold: float = REGION_THRESHOLD
) -> tuple[list[Region], Grid]:
    """Result regions of a finished run (cached per run); ValueError if it has no result."""
    res = store.run_result(rec)
    if res is None:
        raise ValueError(f"run {rec.info.id} has no density result (status {rec.info.status})")
    rho, grid, active, passive = res
    key = (str(store.root), rec.info.id, float(threshold))
    with _REGION_LOCK:
        hit = _REGION_CACHE.get(key)
        if hit is not None:
            _REGION_CACHE.move_to_end(key)
            return hit, grid
    regions = segment_regions(
        rho,
        active,
        h=grid.h,
        origin=tuple(grid.origin),
        threshold=float(threshold),
        passive=passive,
    )
    with _REGION_LOCK:
        _REGION_CACHE[key] = regions
        while len(_REGION_CACHE) > _REGION_CACHE_SIZE:
            _REGION_CACHE.popitem(last=False)
    return regions, grid


def _thin_polyline(p: np.ndarray, n: int = POLYLINE_POINTS) -> np.ndarray:
    if len(p) <= n:
        return p
    keep = np.unique(np.round(np.linspace(0, len(p) - 1, n)).astype(int))
    return p[keep]


# ---- the entity model ---------------------------------------------------------------------------


@dataclass
class EntityModel:
    """All numbered entities of a project (+ the run its R# come from)."""

    project_id: str
    run_id: str | None
    surfaces: list[dict] = field(default_factory=list)
    bodies: list[dict] = field(default_factory=list)
    loads: list[dict] = field(default_factory=list)
    supports: list[dict] = field(default_factory=list)
    regions: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    triangle_facet: np.ndarray | None = None  # facet id per design triangle (S number - 1)
    region_objs: list[Region] = field(default_factory=list)
    run_grid: Grid | None = None
    live_run_id: str | None = None  # the run_id asked for, still queued/running (no regions yet)
    noisy: bool = False  # the design mesh looks scanned / noisy (thousands of tiny facets)

    def rows(self, kind: str | None = None) -> list[dict]:
        if kind is None:
            return [*self.surfaces, *self.bodies, *self.loads, *self.supports, *self.regions]
        return list(getattr(self, kind))

    def _by_label(self) -> dict[str, dict]:
        return {row["label"]: row for row in self.rows()}

    def _known(self, prefix: str) -> str:
        rows = getattr(self, KINDS[prefix])
        if not rows:
            if prefix == "R":
                return "no result regions: run the optimization first (or pass a finished run_id)"
            return f"the project has no {KINDS[prefix]}"
        return f"{KINDS[prefix]} are {compress_labels([r['label'] for r in rows])}"

    def lookup(self, labels: str | Iterable[str], kinds: Iterable[str] | None = None) -> list[dict]:
        """Rows for the labels (parse_labels syntax). LabelError for unknown labels or a kind
        outside `kinds` (prefixes such as {"S"})."""
        wanted = parse_labels(labels)
        if not wanted:
            raise LabelError("no labels given")
        allowed = set(kinds) if kinds is not None else set(KINDS)
        index = self._by_label()
        out = []
        for label in wanted:
            if label[0] not in allowed:
                names = " or ".join(f"{KINDS[k]} ({k}#)" for k in sorted(allowed))
                raise LabelError(f"{label} is not allowed here: expected {names}")
            row = index.get(label)
            if row is None:
                raise LabelError(f"unknown label {label}: {self._known(label[0])}")
            out.append(row)
        return out

    def surface_triangles(self, label: str) -> np.ndarray:
        """Design-mesh triangle ids of a surface label."""
        row = self.lookup(label, {"S"})[0]
        if self.triangle_facet is None:
            return np.zeros(0, dtype=np.int64)
        return np.flatnonzero(self.triangle_facet == row["facet_id"]).astype(np.int64)

    def counts(self) -> dict[str, int]:
        return {kind: len(getattr(self, kind)) for kind in KINDS.values()}

    def to_json(self, kind: str | None = None, polylines: bool = True) -> dict:
        def strip(row: dict) -> dict:
            return row if polylines or "polyline" not in row else {
                k: v for k, v in row.items() if k != "polyline"
            }  # fmt: skip

        kinds = [kind] if kind else list(KINDS.values())
        out: dict[str, Any] = {"project_id": self.project_id, "run_id": self.run_id}
        if self.live_run_id:
            out["live_run_id"] = self.live_run_id
        for k in kinds:
            out[k] = [strip(r) for r in getattr(self, k)]
        out["counts"] = self.counts()
        if self.warnings:
            out["warnings"] = self.warnings
        return out


def _surface_rows(facets: Sequence[dict], labels: np.ndarray) -> list[dict]:
    counts = np.bincount(labels, minlength=len(facets)) if labels.size else np.zeros(len(facets))
    rows = []
    for f in facets:
        row: dict[str, Any] = {
            "label": f"S{f['id'] + 1}",
            "facet_id": int(f["id"]),
            "kind": f.get("kind", "other"),
            "area": f["area"],
            "centroid": f["centroid"],
            "bbox": f["bbox"],
            "n_triangles": int(counts[f["id"]]) if f["id"] < len(counts) else 0,
        }
        if any(f["normal"]):
            row["normal"] = f["normal"]
        for key in ("axis", "radius", "brep_face"):
            if f.get(key) is not None:
                row[key] = f[key]
        rows.append(_r(row))
    return rows


def _targets(selection: Any, design_mesh_id: str | None) -> list[str]:
    """S# labels a load/support selection names (facet selections on the design mesh)."""
    if getattr(selection, "kind", None) != "facets":
        return []
    if selection.mesh_id not in (DESIGN, design_mesh_id):
        return []
    if abs(float(selection.angle_deg) - FACET_ANGLE) > 1e-9:
        return []
    return [f"S{i + 1}" for i in selection.facet_ids]


def node_clusters(grid: Grid, nodes: np.ndarray) -> list[np.ndarray]:
    """Indices into `nodes` of each connected patch (grid nodes at most two steps apart join),
    largest first (ties: lowest node id)."""
    nodes = np.asarray(nodes, dtype=np.int64)
    ijk = np.stack(np.unravel_index(nodes, grid.node_shape), 1)
    lo = ijk.min(0)
    vol = np.zeros(tuple(ijk.max(0) - lo + 1), dtype=bool)
    vol[tuple((ijk - lo).T)] = True
    lab, n = ndimage.label(
        ndimage.binary_dilation(vol, np.ones((3, 3, 3), dtype=bool)), np.ones((3, 3, 3))
    )
    of = lab[tuple((ijk - lo).T)]
    groups = [np.flatnonzero(of == k) for k in range(1, n + 1)]
    groups = [g for g in groups if g.size]
    groups.sort(key=lambda g: (-g.size, int(nodes[g].min())))
    return groups


def _anchor(grid: Grid, nodes: np.ndarray, weights: np.ndarray | None = None) -> dict:
    """Where to draw a load / support: one anchor per connected node patch, each the node nearest
    the patch centroid (on the part, also for a ring of nodes round a bore; with `weights`, the
    weighted centroid). `anchor` is the first (largest patch's)."""
    if nodes.size == 0:
        return {"n_nodes": 0, "anchor": None, "anchors": []}
    xyz = node_xyz(grid, nodes)
    anchors = []
    for g in node_clusters(grid, nodes):
        pts = xyz[g]
        c = pts.mean(0) if weights is None else (weights[g] / weights[g].sum()) @ pts
        anchors.append(pts[np.argmin(np.linalg.norm(pts - c, axis=1))].tolist())
    return {
        "n_nodes": int(nodes.size),
        "anchor": anchors[0],
        "anchors": anchors,
        "bbox": [xyz.min(0).tolist(), xyz.max(0).tolist()],
    }


def _target_normal(targets: list[str], surfaces: dict[str, dict]) -> list[float] | None:
    """Area-weighted outward normal of the target surfaces (planes only), for drawing a pin."""
    acc = np.zeros(3)
    for label in targets:
        s = surfaces.get(label)
        if s and "normal" in s:
            acc += float(s["area"]) * np.asarray(s["normal"], dtype=float)
    return _unit(acc) if np.linalg.norm(acc) > 0 else None


def _selection_normal(sel: Any, row: dict, model: EntityModel) -> list[float] | None:
    """Normal of a plane / normal-kind selection, pointing away from the part (so a clamp on an
    end face is drawn on that face, not on +Z)."""
    raw = getattr(sel, "normal", None) if sel.kind == "plane" else getattr(sel, "direction", None)
    if sel.kind not in ("plane", "normal") or raw is None or not np.any(raw):
        return None
    n = np.asarray(_unit(np.asarray(raw, dtype=float)))
    box = next((b.get("bbox") for b in model.bodies if b["role"] == "design"), None)
    if sel.kind == "plane" and box and row.get("bbox"):
        out = np.mean(row["bbox"], axis=0) - np.mean(box, axis=0)
        if float(out @ n) < 0:
            n = -n
    return n.tolist()


def build_entities(
    store: Store,
    project_id: str,
    run_id: str | None = None,
    *,
    anchors: bool = True,
    regions: bool = True,
) -> EntityModel:
    """The entity model of a project. `anchors` resolves loads/supports on the voxel grid (to
    draw them; voxelizes the project, cached); `regions` segments the run (latest finished one
    unless `run_id`)."""
    project = store.get_project(project_id)
    model = EntityModel(project_id=project.id, run_id=None)
    design = project.design_mesh
    if design is None or not design.mesh_id:
        model.warnings.append("the project has no design mesh: no surfaces or bodies")
        meshes: Mapping[str, trimesh.Trimesh] = {}
    else:
        meshes = _project_meshes(store, project, model)
        _add_surfaces(store, project, meshes, model)
    _add_bodies(store, project, meshes, model)
    _add_boundaries(store, project, model, anchors)
    if regions:
        _add_regions(store, project, run_id, model)
    return model


def _project_meshes(store: Store, project: Project, model: EntityModel) -> Mapping:
    try:
        return load_project_meshes(project, store.get_mesh)
    except (NotFoundError, ValueError) as exc:
        model.warnings.append(f"meshes not available: {exc}")
        return {}


def _add_surfaces(
    store: Store, project: Project, meshes: Mapping[str, trimesh.Trimesh], model: EntityModel
) -> None:
    design = project.design_mesh
    assert design is not None and design.mesh_id
    try:
        raw = store.get_mesh(design.mesh_id)
        facets, _ = store.mesh_facets(design.mesh_id, FACET_ANGLE)
    except (NotFoundError, ValueError) as exc:
        model.warnings.append(f"design mesh not available: {exc}")
        return
    labels = face_to_facet(raw)
    m = transform_matrix(design.transform)
    if not np.allclose(m, np.eye(4)) and DESIGN in meshes:
        facets = place_facets(facets, labels, meshes[DESIGN], m)
    model.surfaces = _surface_rows(facets, labels)
    model.triangle_facet = labels
    if len(facets) > NOISY_FACETS and len(facets) > 0.2 * max(len(labels), 1):
        model.noisy = True
        model.warnings.append(
            f"the design mesh looks noisy or scanned ({len(facets)} surfaces on {len(labels)} "
            "triangles): most S# are tiny patches; select loads/supports by box, plane or normal"
        )


def _add_bodies(
    store: Store, project: Project, meshes: Mapping[str, trimesh.Trimesh], model: EntityModel
) -> None:
    def bbox(key: str) -> list | None:
        mesh = meshes.get(key)
        return None if mesh is None else _r(mesh.bounds.tolist())

    def name(mesh_id: str | None) -> str:
        if not mesh_id:
            return ""
        try:
            return store.mesh_info(mesh_id).name
        except (NotFoundError, ValueError):
            return mesh_id

    n = 1
    if project.design_mesh is not None and project.design_mesh.mesh_id:
        model.bodies.append(
            {
                "label": "B1",
                "role": "design",
                "name": name(project.design_mesh.mesh_id),
                "mesh_id": project.design_mesh.mesh_id,
                "bbox": bbox(DESIGN),
            }
        )
        n = 2
    for i, ref in enumerate(project.ref_models):
        model.bodies.append(
            {
                "label": f"B{n + i}",
                "role": ref.mode,
                "ref_id": ref.id,
                "name": ref.name or name(ref.mesh_id),
                "mesh_id": ref.mesh_id,
                "visible": ref.visible,
                "bbox": bbox(f"ref:{ref.id}"),
            }
        )


def _add_boundaries(store: Store, project: Project, model: EntityModel, anchors: bool) -> None:
    load_nodes: list[np.ndarray] | None = None
    support_nodes: list[np.ndarray] | None = None
    grid = domain = None
    if anchors and (project.loads or project.supports):
        try:
            domain = store.get_domain(project)
            load_nodes, support_nodes, warnings, errors = resolve_project_selections(
                project, domain
            )
            grid = domain.grid
            model.warnings += [*warnings, *errors]
        except (NotFoundError, ValueError, MemoryError) as exc:
            model.warnings.append(f"loads/supports not resolved on the grid: {exc}")
    design_id = project.design_mesh.mesh_id if project.design_mesh else None
    surfaces = {s["label"]: s for s in model.surfaces}
    for i, ld in enumerate(project.loads):
        force = np.asarray(ld.force, dtype=float)
        row: dict[str, Any] = {
            "label": f"L{i + 1}",
            "id": ld.id,
            "name": ld.name,
            "force": ld.force,
            "magnitude": float(np.linalg.norm(force)),
            "direction": _unit(force),
            "case": ld.case,
            "selection": ld.selection.kind,
            "targets": _targets(ld.selection, design_id),
        }
        if any(ld.moment):
            row["moment"] = ld.moment
        if ld.point is not None:
            row["point"] = ld.point
        if ld.distribution != "uniform":
            row["distribution"] = ld.distribution
        if load_nodes is not None and grid is not None:
            nodes = load_nodes[i]
            row.update(_anchor(grid, nodes))
            summary = {} if plain_load(ld) else load_summary(ld, nodes, domain)
            mag = summary.pop("nodal_force", None)
            if summary:
                row.update(summary)
            if mag is not None and summary["n_loaded"] < nodes.size:
                # draw where the force acts (the loaded half of a bearing bore)
                on = mag > 1e-12 * float(mag.sum())
                at = _anchor(grid, nodes[on], mag[on])
                row["anchor"], row["anchors"] = at["anchor"], at["anchors"]
        model.loads.append(_r(row))
    for i, sp in enumerate(project.supports):
        targets = _targets(sp.selection, design_id)
        row = {
            "label": f"F{i + 1}",
            "id": sp.id,
            "name": sp.name,
            "fix": sp.fix,
            "selection": sp.selection.kind,
            "targets": targets,
            "normal": _target_normal(targets, surfaces),
        }
        if support_nodes is not None and grid is not None:
            row.update(_anchor(grid, support_nodes[i]))
        if row["normal"] is None:
            row["normal"] = _selection_normal(sp.selection, row, model)
        model.supports.append(_r(row))


def _add_regions(store: Store, project: Project, run_id: str | None, model: EntityModel) -> None:
    try:
        rec = project_run(store, project.id, run_id)
    except (NotFoundError, ValueError) as exc:
        if run_id is not None:
            raise
        model.warnings.append(str(exc))
        return
    if rec is not None and run_id is not None:
        with rec.lock:
            status = rec.info.status
        if status in ACTIVE_RUN_STATUS:
            # a run still going has no result: use the latest finished one (or none) meanwhile
            model.live_run_id = run_id
            model.warnings.append(
                f"run {run_id} is {status}: no result regions from it yet"
                " (get_run follows it; so does the viewer)"
            )
            rec = latest_run(store, project.id)
    if rec is None:
        return
    try:
        regions, grid = run_regions(store, rec)
    except ValueError as exc:
        if run_id is not None:
            raise
        model.warnings.append(str(exc))
        return
    model.run_id, model.region_objs, model.run_grid = rec.info.id, regions, grid
    rows = region_summary(regions)
    for reg, row in zip(regions, rows, strict=True):
        out = {
            "label": row["ref"],
            "region_id": row["id"],
            "kind": row["kind"],
            "length": row["length"],
            "thickness_mean": row["thickness_mean"],
            "thickness_min": row["thickness_min"],
            "thickness_p10": row["thickness_p10"],
            "volume": row["volume"],
            "centroid": row["centroid"],
            "n_voxels": row["n_voxels"],
            "neighbors": [f"R{n}" for n in row["neighbors"]],
            "polyline": _thin_polyline(np.asarray(reg.polyline)).tolist(),
        }
        if reg.kind == "plate":
            out["width"], out["normal"] = row["width"], row["normal"]
        model.regions.append(_r(out))


# ---- selections: label -> project selection ---------------------------------------------------


def surface_selection(model: EntityModel, labels: str | Iterable[str]) -> FacetSelection:
    """The facets selection (design mesh, FACET_ANGLE) for surface labels such as 'S3,S5'."""
    rows = model.lookup(labels, {"S"})
    return FacetSelection(
        mesh_id=DESIGN, facet_ids=[int(r["facet_id"]) for r in rows], angle_deg=FACET_ANGLE
    )


# ---- viewer selection (shared through the data dir) --------------------------------------------


def _selection_path(store: Store, project_id: str) -> Path:
    store.get_project(project_id)  # NotFoundError; the id is then a safe file name
    d = store.root / "selections"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{project_id}.json"


def read_selection(store: Store, project_id: str) -> dict:
    """{"project_id", "labels", "run_id", "updated_at", "source", "keys"} as stored (empty if
    nothing selected). `keys` maps each label to its entity's stable key (see `entity_key`)."""
    path = _selection_path(store, project_id)
    data: dict[str, Any] = {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    if not isinstance(data, dict):
        data = {}
    labels = data.get("labels")
    keys = data.get("keys")
    return {
        "project_id": project_id,
        "labels": [x for x in labels if isinstance(x, str)] if isinstance(labels, list) else [],
        "run_id": data.get("run_id"),
        "updated_at": data.get("updated_at"),
        "source": data.get("source"),
        "keys": {k: v for k, v in keys.items() if isinstance(v, str)}
        if isinstance(keys, dict)
        else {},
    }


def entity_key(model: EntityModel, row: dict) -> str:
    """A key that names the same entity while labels shift: load/support ids, reference-model
    ids, the design mesh + facet id, the run + region id. Removing L1 makes the old L2 the new
    L1, but its key stays."""
    label = row["label"]
    kind = label[0]
    mesh = next((b.get("mesh_id") for b in model.bodies if b["role"] == "design"), None)
    if kind in "LF":
        return f"{kind}:{row.get('id')}"
    if kind == "B":
        return f"B:ref:{row['ref_id']}" if row.get("ref_id") else f"B:design:{mesh}"
    if kind == "S":
        return f"S:{mesh}:{row['facet_id']}"
    return f"R:{model.run_id}:{row.get('region_id')}"


def write_selection(
    store: Store,
    project_id: str,
    labels: str | Iterable[str],
    run_id: str | None = None,
    source: str = "viewer",
    model: EntityModel | None = None,
) -> dict:
    """Validate the labels against the project's entities and store them as the selection, each
    with its entity's stable key. An empty list clears it. LabelError for unknown labels."""
    wanted = parse_labels(labels)
    keys: dict[str, str] = {}
    if wanted:
        need_regions = any(label[0] == "R" for label in wanted)
        stale = model is not None and need_regions and run_id is not None and model.run_id != run_id
        if model is None or stale:
            model = build_entities(store, project_id, run_id, anchors=False, regions=need_regions)
        rows = model.lookup(wanted)
        keys = {row["label"]: entity_key(model, row) for row in rows}
        run_id = model.run_id if need_regions else None
    payload = {
        "labels": wanted,
        "keys": keys,
        "run_id": run_id,
        "updated_at": now_iso(),
        "source": source,
    }
    path = _selection_path(store, project_id)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(payload))
    tmp.replace(path)
    return {"project_id": project_id, **payload}


def resolve_selection(sel: dict, model: EntityModel) -> tuple[list[dict], list[str], dict]:
    """(rows, stale, renamed) of a stored selection against the current entities. A label whose
    key names no entity any more is stale; one whose entity now has another label (an earlier
    L# was removed) is renamed {old: new}. Selections stored without keys go by label."""
    index = model._by_label()
    keyed = [(entity_key(model, row), row) for row in index.values()]
    count = Counter(k for k, _ in keyed)
    # ids are not enforced unique (hand-written cases, REST PUTs): a key two entities share
    # names neither, so such picks go by label, as long as that label still has the key
    by_key = {k: row for k, row in keyed if count[k] == 1}
    rows: list[dict] = []
    stale: list[str] = []
    renamed: dict[str, str] = {}
    for label in sel["labels"]:
        key = sel["keys"].get(label)
        if key is None:
            row = index.get(label)
        elif count[key] > 1:
            row = index.get(label)
            row = row if row is not None and entity_key(model, row) == key else None
        else:
            row = by_key.get(key)
        if row is None:
            stale.append(label)
            continue
        if row["label"] != label:
            renamed[label] = row["label"]
        if row not in rows:
            rows.append(row)
    return rows, stale, renamed


def _viewer_moved_on(store: Store, project_id: str, sel: dict) -> bool:
    """Whether a run of the project started after the selection was made (on run `run_id`):
    the viewer then shows that run, so the selection's R# picks are not on screen any more."""
    made = sel.get("updated_at") or ""
    return any(
        rec.info.project_id == project_id
        and rec.info.id != sel["run_id"]
        and rec.info.created_at > made
        for rec in store.list_runs()
    )


def selection_details(store: Store, project_id: str, model: EntityModel | None = None) -> dict:
    """The stored selection resolved against the current entities: `labels` are the current
    labels of the picked entities (with their rows under `entities`); picks whose entity is gone
    (a load was removed, the design mesh replaced, R# of another run) are listed under `stale`
    and left out of `labels`; picks whose label shifted are listed under `renamed` {old: new}.

    R# picks are of `run_id`. `model` given (what show_model lists): resolved against it, so R#
    of another run are stale. Without it, against `run_id` unless a newer run started since the
    pick (the viewer moved on to it, as `viewer_state` resolves): then against the latest
    finished run, where they are stale."""
    raw = read_selection(store, project_id)
    sel = {k: v for k, v in raw.items() if k != "keys"}
    if not raw["labels"]:
        return {**sel, "entities": [], "stale": [], "renamed": {}}
    if model is None:
        need_regions = any(label[0] == "R" for label in raw["labels"])
        run_id = raw["run_id"] if need_regions else None
        if run_id is not None and _viewer_moved_on(store, project_id, raw):
            run_id = None
        model = build_entities(store, project_id, run_id, regions=need_regions)
    rows, stale, renamed = resolve_selection(raw, model)
    return {
        **sel,
        "labels": [r["label"] for r in rows],
        "entities": rows,
        "stale": stale,
        "renamed": renamed,
    }


# ---- viewer payloads ----------------------------------------------------------------------------


def decimate(
    vertices: np.ndarray, faces: np.ndarray, cell: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vertex clustering on a `cell`-sized grid: (vertices, faces, index of each kept face in the
    input). Degenerate and duplicate faces are dropped; per-face attributes follow the index."""
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64)
    if not len(f) or cell <= 0:
        return v, f, np.arange(len(f))
    key = np.floor((v - v.min(0)) / cell).astype(np.int64)
    _, inv = np.unique(key, axis=0, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    counts = np.bincount(inv)
    nv = np.zeros((len(counts), 3))
    np.add.at(nv, inv, v)
    nv /= counts[:, None]
    nf = inv[f]
    ok = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
    idx = np.flatnonzero(ok)
    nf = nf[ok]
    if len(nf):
        _, first = np.unique(np.sort(nf, axis=1), axis=0, return_index=True)
        first.sort()
        nf, idx = nf[first], idx[first]
    used, remap = np.unique(nf, return_inverse=True)
    return nv[used], np.asarray(remap).reshape(nf.shape), idx


@dataclass
class _Part:
    """One mesh of the viewer payload; `attr` is a per-triangle uint32 label number (or None)."""

    id: str
    role: str
    vertices: np.ndarray
    faces: np.ndarray
    attr: np.ndarray | None
    attr_name: str | None
    decimated: bool = False

    def nbytes(self) -> int:
        b64 = 4 / 3  # base64 overhead
        n = 12 * len(self.vertices) + 12 * len(self.faces)
        n += 4 * len(self.faces) if self.attr is not None else 0
        return int(n * b64) + 200

    def shrink(self, cell: float) -> None:
        v, f, idx = decimate(self.vertices, self.faces, cell)
        self.vertices, self.faces = v, f
        self.attr = None if self.attr is None else self.attr[idx]
        self.decimated = True

    def to_json(self) -> dict:
        out: dict[str, Any] = {
            "id": self.id,
            "role": self.role,
            "n_vertices": len(self.vertices),
            "n_triangles": len(self.faces),
            "positions": b64(self.vertices, "<f4"),
            "indices": b64(self.faces, "<u4"),
            "decimated": self.decimated,
        }
        if self.attr is not None and self.attr_name:
            out[self.attr_name] = b64(self.attr, "<u4")
        return out


def _result_part(
    store: Store, rec: RunRecord, regions: list[Region], threshold: float
) -> _Part | None:
    from topop.core.export import density_to_mesh

    res = store.run_result(rec)
    if res is None:
        return None
    rho, grid, active, passive = res
    rho = np.where(active, rho, 0.0)
    mesh = density_to_mesh(rho, grid, threshold, RESULT_SMOOTH)
    if not len(mesh.faces):
        return None
    lab = np.zeros(grid.shape, dtype=np.uint32)
    for reg in regions:
        lab.flat[np.asarray(reg.voxels, dtype=np.int64)] = reg.id
    # keep-in cells are B# bodies: their surface is no region's (sentinel, then 0)
    keep = np.uint32(np.iinfo(np.uint32).max)
    lab[keep_in_cells(rho, active, passive, threshold)] = keep
    if (lab > 0).any():
        idx = ndimage.distance_transform_edt(lab == 0, return_distances=False, return_indices=True)
        nearest = lab[tuple(idx)]
        nearest[nearest == keep] = 0
    else:
        nearest = lab
    centre = mesh.triangles_center
    ijk = np.floor((centre - np.asarray(grid.origin)) / grid.h).astype(np.int64)
    ijk = np.clip(ijk, 0, np.asarray(grid.shape) - 1)
    attr = nearest[ijk[:, 0], ijk[:, 1], ijk[:, 2]].astype(np.uint32)
    return _Part("result", "result", mesh.vertices, mesh.faces, attr, "region_of_triangle")


def _shown_surfaces(model: EntityModel, max_bytes: int) -> int:
    """How many S# (the largest first) the viewer payload draws."""
    n = min(len(model.surfaces), VIEW_SURFACES_NOISY if model.noisy else VIEW_SURFACES)
    room = max_bytes // 3
    size = 0
    for i, row in enumerate(model.surfaces[:n]):
        size += len(json.dumps(row)) + 2
        if size > room:
            return i
    return n


def viewer_state(
    store: Store,
    project_id: str,
    run_id: str | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    threshold: float = REGION_THRESHOLD,
) -> dict:
    """Everything the viewer draws, in one JSON object of at most ~`max_bytes`.

    meshes[]: B# bodies (world frame). positions = base64 little-endian float32 xyz triples,
    indices = base64 uint32 triangle vertex triples; the design part (B1) has
    `surface_of_triangle` (uint32 per triangle: the S number, 0 = none). result: the iso-surface
    of the run's density at `threshold`, with `region_of_triangle` (R number, 0 = none). Over
    budget, the result is decimated first (vertex clustering), then reference bodies, then the
    design; `budget.notes` says what happened.
    """
    max_bytes = int(min(max(int(max_bytes), MIN_MAX_BYTES), MAX_MAX_BYTES))
    project = store.get_project(project_id)  # first: `revision` is never newer than what is drawn
    model = build_entities(store, project_id, run_id)
    parts: list[_Part] = []
    notes: list[str] = []
    meshes: Mapping[str, trimesh.Trimesh] = {}
    if project.design_mesh is not None and project.design_mesh.mesh_id:
        try:
            meshes = load_project_meshes(project, store.get_mesh)
        except (NotFoundError, ValueError) as exc:
            notes.append(f"meshes not available: {exc}")
    # a scanned / noisy mesh has thousands of tiny facets: the viewer gets the largest ones (S1..
    # are area-sorted); the rest stay valid labels, drawn and picked as plain B1
    n_surf = len(model.surfaces)
    shown = _shown_surfaces(model, max_bytes)
    if shown < n_surf:
        why = (
            "the mesh is noisy or finely faceted"
            if model.noisy
            else "too many to draw within the payload budget"
        )
        notes.append(
            f"{n_surf - shown} small surfaces not drawn as S# (S{shown + 1}-S{n_surf}): "
            f"{why}; select by box, plane or normal instead"
        )
    if DESIGN in meshes:
        world = meshes[DESIGN]
        attr = None if model.triangle_facet is None else model.triangle_facet + 1
        if attr is not None and shown < n_surf:
            attr = np.where(attr <= shown, attr, 0)
        parts.append(
            _Part("B1", "design", world.vertices, world.faces, attr, "surface_of_triangle")
        )
    for body in model.bodies:
        if body["role"] == "design":
            continue
        mesh = meshes.get(f"ref:{body['ref_id']}")
        if mesh is not None:
            parts.append(_Part(body["label"], body["role"], mesh.vertices, mesh.faces, None, None))
    result: _Part | None = None
    if model.run_id is not None:
        try:
            result = _result_part(store, store.get_run(model.run_id), model.region_objs, threshold)
        except (NotFoundError, ValueError) as exc:
            notes.append(f"result surface not available: {exc}")

    entities = model.to_json()
    entities["surfaces"] = entities["surfaces"][:shown]
    raw = read_selection(store, project_id)
    _, stale, renamed = resolve_selection(raw, model) if raw["labels"] else ([], [], {})
    sel = {k: v for k, v in raw.items() if k != "keys"}
    sel["labels"] = [renamed.get(x, x) for x in raw["labels"] if x not in stale]
    sel["stale"], sel["renamed"] = stale, renamed
    fixed = len(json.dumps(entities)) + len(json.dumps(sel)) + 2_000
    if fixed > max_bytes // 2 and model.regions:  # region centre lines are the next-biggest part
        entities = {**entities, "regions": model.to_json("regions", polylines=False)["regions"]}
        notes.append("region centre lines left out (over budget)")
        fixed = len(json.dumps(entities)) + len(json.dumps(sel)) + 2_000
    budget = max_bytes - fixed

    def total() -> int:
        return sum(p.nbytes() for p in parts) + (result.nbytes() if result else 0)

    diag = _diag(parts, result)
    # result first: down to 40 % of the budget, then everything
    if result is not None and total() > budget:
        cell = diag / 400
        while result.nbytes() > 0.4 * budget and cell < diag / 4 and len(result.faces):
            result.shrink(cell)
            cell *= 1.6
        notes.append(f"result surface decimated to {len(result.faces)} triangles")
    cell = diag / 800
    while total() > budget and cell < diag / 4:
        for p in parts:
            p.shrink(cell)
        if result is not None and total() > budget:
            result.shrink(cell)
        cell *= 1.6
    design_part = next((p for p in parts if p.role == "design"), None)
    if design_part is not None and design_part.decimated and DESIGN in meshes:
        notes.append(
            f"the part is drawn simplified ({len(design_part.faces)} of "
            f"{len(meshes[DESIGN].faces)} triangles): small surfaces may be missing"
        )
    elif any(p.decimated for p in parts):
        notes.append("bodies decimated (vertex clustering): small surfaces may be missing")
    if total() > budget:  # still too big: drop reference bodies, then the result
        for p in [p for p in parts if p.role != "design"]:
            parts.remove(p)
            notes.append(f"{p.id} omitted (over budget)")
            if total() <= budget:
                break
    if result is not None and total() > budget:
        result = None
        notes.append("result surface omitted (over budget)")
    bbox = _bbox(parts, result)
    out = {
        "version": VIEWER_STATE_VERSION,
        "project_id": project_id,
        "revision": project.updated_at,
        "run_id": model.run_id,
        "live_run_id": model.live_run_id,
        "frame": "world",
        "bbox": bbox,
        "meshes": [p.to_json() for p in parts],
        "result": None if result is None else {**result.to_json(), "threshold": threshold},
        "entities": entities,
        "selection": sel,
        "budget": {"max_bytes": max_bytes, "notes": notes},
    }
    out["budget"]["bytes"] = 0
    size = len(json.dumps(out)) - 1
    while len(str(size)) + len(json.dumps(out)) - 1 != size:  # count the number itself too
        size = len(str(size)) + len(json.dumps(out)) - 1
    out["budget"]["bytes"] = size
    return out


def _diag(parts: list[_Part], result: _Part | None) -> float:
    bb = _bbox(parts, result)
    if bb is None:
        return 1.0
    return float(np.linalg.norm(np.subtract(bb[1], bb[0]))) or 1.0


def _bbox(parts: list[_Part], result: _Part | None) -> list | None:
    pts = [p.vertices for p in [*parts, *([result] if result else [])] if len(p.vertices)]
    if not pts:
        return None
    allv = np.concatenate(pts)
    return _r([allv.min(0).tolist(), allv.max(0).tolist()])


def _decode_frame(frame: bytes) -> tuple[int, np.ndarray]:
    it, nx, ny, nz = np.frombuffer(frame[:16], dtype="<u4").tolist()
    q = np.frombuffer(frame[16:], dtype=np.uint8, count=nx * ny * nz).reshape(nx, ny, nz)
    return it, q


def _downsample_max(q: np.ndarray, factor: int) -> np.ndarray:
    if factor <= 1:
        return q
    pad = [(0, (-s) % factor) for s in q.shape]
    p = np.pad(q, pad)
    nx, ny, nz = (s // factor for s in p.shape)
    return p.reshape(nx, factor, ny, factor, nz, factor).max(axis=(1, 3, 5))


def run_progress(store: Store, run_id: str, max_cells: int = DEFAULT_PREVIEW_CELLS) -> dict:
    """Iteration info of a run plus a density preview: u8 (round(rho*255)), C-order, on a grid
    coarsened by `factor` (block maximum, so thin members stay visible). The preview comes from
    the live frame while the run is in this process, else from the stored result."""
    rec = store.get_run(run_id)
    info = rec.snapshot()
    with rec.lock:
        frame = rec.latest_frame
        built = rec.built
    density: dict[str, Any] | None = None
    grid: Grid | None = built.grid if built is not None else None
    it: int | None = None
    q: np.ndarray | None = None
    if frame is not None:
        it, q = _decode_frame(frame)
    elif info.status in ("done", "cancelled"):
        res = store.run_result(rec)
        if res is not None:
            rho, grid, active, _ = res
            q = np.clip(np.rint(np.where(active, np.nan_to_num(rho), 0.0) * 255), 0, 255)
            q = q.astype(np.uint8)
            it = info.history[-1].it if info.history else 0
    if q is None and grid is None and info.stats is not None:
        s = info.stats
        grid = Grid(origin=tuple(s.origin), h=s.h, shape=(s.nx, s.ny, s.nz))
    if q is not None:
        cells = max(int(max_cells), 1)
        factor = max(1, int(np.ceil((q.size / cells) ** (1 / 3))))
        small = _downsample_max(q, factor)
        while small.size > cells and factor < max(q.shape):
            factor += 1
            small = _downsample_max(q, factor)
        if grid is None and info.stats is not None:
            s = info.stats
            grid = Grid(origin=tuple(s.origin), h=s.h, shape=(s.nx, s.ny, s.nz))
        density = {
            "it": it,
            "shape": list(small.shape),
            "factor": factor,
            "origin": None if grid is None else _r(list(grid.origin)),
            "h": None if grid is None else _r(grid.h * factor),
            "data": b64(small, "<u1"),
            "encoding": "u8 round(rho*255), C-order [ix,iy,iz], block max",
        }
    hist = info.history
    project_max = rec.project.params.max_iter
    return _r(
        {
            "run_id": info.id,
            "project_id": info.project_id,
            "status": info.status,
            "outcome": info.outcome,
            "message": info.message,
            "iteration": hist[-1].it if hist else 0,
            "max_iter": project_max,
            "last": hist[-1].model_dump() if hist else None,
            "compliance": [r.compliance for r in hist[-50:]],
            "density": density,
        }
    )


# ---- text for the model -------------------------------------------------------------------------


def _fmt(x: Any) -> str:
    return f"{x:.4g}" if isinstance(x, float) else str(x)


def _vec(v: Any) -> str:
    return "(" + ", ".join(_fmt(float(c)) for c in v) + ")" if v is not None else "-"


def entity_line(row: dict) -> str:
    """One readable line per entity (what text-only clients see)."""
    label = row["label"]
    if label[0] == "S":
        extra = ""
        if row.get("normal") is not None:
            extra = f" normal {_vec(row['normal'])}"
        if row.get("radius") is not None:
            extra += f" radius {_fmt(row['radius'])}"
            if row.get("axis") is not None:
                extra += f" axis {_vec(row['axis'])}"
        return f"{label} {row['kind']} area {_fmt(row['area'])} at {_vec(row['centroid'])}{extra}"
    if label[0] == "B":
        return f"{label} {row['role']} {row.get('name') or ''}".rstrip()
    if label[0] == "L":
        on = compress_labels(row["targets"]) if row.get("targets") else row["selection"]
        nodes = f", {row['n_nodes']} nodes" if "n_nodes" in row else ""
        if "n_loaded" in row and row["n_loaded"] != row.get("n_nodes"):
            nodes = f", {row['n_loaded']} of {row['n_nodes']} nodes loaded"
        extra = f" moment {_vec(row['moment'])}" if row.get("moment") is not None else ""
        if row.get("point") is not None:
            extra += f" acting at {_vec(row['point'])}"
        dist = f", {row['distribution']} distribution" if row.get("distribution") else ""
        applied = ""
        m = row.get("moment_at_centroid")
        if m is not None and any(abs(v) > 0 for v in m) and row.get("centroid") is not None:
            applied = f" = force {_vec(row['force'])} + moment {_vec(m)} at {_vec(row['centroid'])}"
        return (
            f"{label} force {_vec(row['force'])}{extra}{applied} on {on}{dist} "
            f"(case {row['case']}{nodes})"
        )
    if label[0] == "F":
        on = compress_labels(row["targets"]) if row.get("targets") else row["selection"]
        fix = "".join(a for a, f in zip("xyz", row["fix"], strict=True) if f) or "none"
        nodes = f", {row['n_nodes']} nodes" if "n_nodes" in row else ""
        return f"{label} support fixing {fix} on {on}{nodes}"
    joins = f", joins {', '.join(row['neighbors'])}" if row.get("neighbors") else ""
    thick = (
        f"{_fmt(row['thickness_mean'])} (p10 {_fmt(row.get('thickness_p10', 0.0))},"
        f" min {_fmt(row['thickness_min'])})"
    )
    if row["kind"] == "member":
        return f"{label} member length {_fmt(row['length'])}, thickness {thick}{joins}"
    if row["kind"] == "plate":
        return (
            f"{label} plate {_fmt(row['length'])} x {_fmt(row.get('width', 0.0))} at "
            f"{_vec(row['centroid'])}, normal {_vec(row.get('normal'))}, wall {thick}{joins}"
        )
    return f"{label} {row['kind']} at {_vec(row['centroid'])}, volume {_fmt(row['volume'])}{joins}"


def entities_text(model: EntityModel, max_surfaces: int = 40, max_regions: int = 40) -> str:
    lines: list[str] = []
    for kind, cap in (
        ("bodies", None),
        ("surfaces", max_surfaces),
        ("loads", None),
        ("supports", None),
        ("regions", max_regions),
    ):
        rows = getattr(model, kind)
        if not rows:
            continue
        title = kind if kind != "regions" else f"result regions (run {model.run_id})"
        lines.append(f"{title}:")
        shown = rows if cap is None else rows[:cap]
        lines += [f"  {entity_line(r)}" for r in shown]
        if len(shown) < len(rows):
            lines.append(f"  ... {len(rows) - len(shown)} more (list_entities kind={kind!r})")
    if not model.loads:
        lines.append("loads: none yet")
    if not model.supports:
        lines.append("supports: none yet")
    for w in model.warnings:
        lines.append(f"warning: {w}")
    return "\n".join(lines)


__all__ = [
    "FACET_ANGLE",
    "KINDS",
    "EntityModel",
    "LabelError",
    "build_entities",
    "compress_labels",
    "decimate",
    "entities_text",
    "entity_line",
    "parse_labels",
    "place_facets",
    "read_selection",
    "run_progress",
    "selection_details",
    "surface_selection",
    "viewer_state",
    "write_selection",
]
