"""Load distribution: a total force + moment (optionally acting at a remote point) -> nodal forces.

`nodal_forces` is the RBE3-style spider used by the assembler: with normalised weights w_i at
positions x_i, centroid c = sum w_i x_i and arms r_i = x_i - c,

    f_i = w_i F + w_i (theta x r_i),   I theta = M_total,   I = sum w_i (|r_i|^2 1 - r_i r_i^T)

where M_total = M + (P - c) x F for a remote point P. Then sum f_i = F and sum r_i x f_i = M_total
exactly. The weights come from `area_weights` (tributary exposed surface area, a pressure) or
`bearing_weights` (pin/bolt contact: cosine of the angle between the outward-from-axis direction
and the force, on the side the force pushes into).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from topop.core.problem import Grid, Load

_RANK_TOL = 1e-10  # inertia eigenvalues below this x the largest one count as zero
_MOMENT_TOL = 1e-9  # relative residual |I theta - M| / |M| a carried moment must reach
_AXIAL_TOL = 1e-6  # |F_perp| / |F| below this: the force is along the hole axis


def _vec3(v: Sequence[float] | None, what: str) -> np.ndarray:
    a = np.zeros(3) if v is None else np.asarray(v, dtype=np.float64).ravel()
    if a.shape != (3,) or not np.all(np.isfinite(a)):
        raise ValueError(f"{what} must be 3 finite numbers")
    return a


def normalized_weights(weights: np.ndarray | None, n: int) -> np.ndarray:
    """(n,) weights summing to 1; None -> equal split."""
    if n == 0:
        raise ValueError("load has no nodes")
    if weights is None:
        return np.full(n, 1.0 / n)
    w = np.asarray(weights, dtype=np.float64).ravel()
    if w.shape != (n,):
        raise ValueError(f"load weights: {w.size} values for {n} nodes")
    if not np.all(np.isfinite(w)) or (w < 0).any():
        raise ValueError("load weights must be finite and >= 0")
    total = float(w.sum())
    if not total > 0:
        raise ValueError("load weights are all zero")
    return w / total


def nodal_forces(
    xyz: np.ndarray,
    force: Sequence[float],
    moment: Sequence[float] | None = None,
    point: Sequence[float] | None = None,
    weights: np.ndarray | None = None,
) -> np.ndarray:
    """(n, 3) nodal forces at `xyz` (n, 3) carrying total `force` and `moment` (about the weighted
    centroid, or with both acting at `point`). ValueError when the moment cannot be carried."""
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    n = xyz.shape[0]
    F = _vec3(force, "force")
    M = _vec3(moment, "moment")
    if weights is None and point is None and not M.any():
        return np.broadcast_to(F / n if n else F, (n, 3)).copy()  # the plain equal split
    w = normalized_weights(weights, n)
    c = w @ xyz
    if point is not None:
        M = M + np.cross(_vec3(point, "point") - c, F)
    out = w[:, None] * F[None, :]
    m_norm = float(np.linalg.norm(M))
    if m_norm == 0.0:
        return out
    r = xyz - c
    inertia = np.eye(3) * float(w @ np.einsum("ij,ij->i", r, r)) - (w[:, None] * r).T @ r
    lam, vec = np.linalg.eigh(inertia)
    keep = lam > _RANK_TOL * max(float(lam[-1]), 0.0)
    if not keep.any():
        raise ValueError(
            "a moment (or a remote point off the load's line of action) needs a load spread over "
            "several nodes: this load sits on a single point; select a larger surface"
        )
    proj = vec[:, keep].T @ M
    theta = vec[:, keep] @ (proj / lam[keep])
    if np.linalg.norm(inertia @ theta - M) > _MOMENT_TOL * m_norm:
        axis = vec[:, ~keep][:, 0]
        raise ValueError(
            "the load's nodes lie on one line (direction "
            f"[{axis[0]:.3g}, {axis[1]:.3g}, {axis[2]:.3g}]) and cannot carry a moment about it; "
            "select a surface that is not a single row of nodes"
        )
    return out + w[:, None] * np.cross(theta, r)


def node_xyz(grid: Grid, node_ids: np.ndarray) -> np.ndarray:
    idx = np.stack(np.unravel_index(np.asarray(node_ids, dtype=np.int64), grid.node_shape), 1)
    return np.asarray(grid.origin, dtype=np.float64) + grid.h * idx.astype(np.float64)


def load_nodal_forces(load: Load, xyz: np.ndarray) -> np.ndarray:
    """`nodal_forces` for a `Load` whose nodes sit at `xyz` (n, 3)."""
    return nodal_forces(xyz, load.force, load.moment, load.point, load.weights)


# ---- weights ----------------------------------------------------------------------------------


def _surface_faces(
    grid: Grid, active: np.ndarray, node_ids: np.ndarray
) -> tuple[np.ndarray, np.ndarray, bool]:
    """Per selected node: (n,) count and (n, 3) summed outward unit normals of the exposed element
    faces (active element next to an inactive one or the grid boundary) incident to it whose 4
    corners are all selected; when no such face exists anywhere (a line of nodes), of all incident
    exposed faces. The bool says which of the two it is (True = full faces)."""
    ids = np.asarray(node_ids, dtype=np.int64).ravel()
    act = np.pad(np.asarray(active, dtype=bool), 1)  # element (i,j,k) at [i+1, j+1, k+1]
    sel = np.zeros(grid.n_nodes, dtype=bool)
    sel[ids] = True
    sel = np.pad(sel.reshape(grid.node_shape), 1)  # node (i,j,k) at [i+1, j+1, k+1]
    ijk = np.stack(np.unravel_index(ids, grid.node_shape), axis=1) + 1
    full, touch = np.zeros(ids.size), np.zeros(ids.size)
    full_n, touch_n = np.zeros((ids.size, 3)), np.zeros((ids.size, 3))
    for a in range(3):
        b, c = (a + 1) % 3, (a + 2) % 3
        for db in (-1, 0):
            for dc in (-1, 0):
                # the face in the plane x_a = node, spanning cells (db, dc) of the other two axes
                e = ijk.copy()
                e[:, b] += db
                e[:, c] += dc
                lo = e.copy()
                lo[:, a] -= 1
                solid_lo, solid_hi = act[tuple(lo.T)], act[tuple(e.T)]
                exposed = solid_lo ^ solid_hi
                outward = solid_lo.astype(np.float64) - solid_hi  # +1: the solid is below x_a
                corners = np.ones(ids.size, dtype=bool)
                for ob in (0, 1):
                    for oc in (0, 1):
                        q = ijk.copy()
                        q[:, b] += db + ob
                        q[:, c] += dc + oc
                        corners &= sel[tuple(q.T)]
                touch += exposed
                touch_n[:, a] += outward
                full += exposed & corners
                full_n[:, a] += outward * corners
    if full.any():
        return full, full_n, True
    return touch, touch_n, False


def area_weights(grid: Grid, active: np.ndarray, node_ids: np.ndarray) -> np.ndarray:
    """(n,) tributary area of each node on the selected part of the voxel surface.

    Every exposed element face (active element next to an inactive one or the grid boundary)
    whose 4 corners are all selected gives h^2/4 to each corner, so a flat patch gets interior
    h^2, edge h^2/2, corner h^2/4. Selections that span no such face (a line of nodes) fall back
    to h^2/4 per exposed face incident to the node."""
    w, _, _ = _surface_faces(grid, active, node_ids)
    if not w.any():
        raise ValueError("area distribution: the selected nodes are not on the part's surface")
    return w * (grid.h * grid.h / 4.0)


def vector_areas(grid: Grid, active: np.ndarray, node_ids: np.ndarray) -> np.ndarray:
    """(n, 3) tributary outward vector area of each selected node (same faces as `area_weights`):
    sum of h^2/4 x the outward unit normal of its faces, i.e. the local surface normal x area."""
    w, n, _ = _surface_faces(grid, active, node_ids)
    if not w.any():
        raise ValueError("bearing distribution: the selected nodes are not on the part's surface")
    return n * (grid.h * grid.h / 4.0)


@dataclass(frozen=True)
class HoleAxis:
    point: np.ndarray  # a point on the axis
    direction: np.ndarray  # unit
    radius: float


def _fit_axis(normals: np.ndarray, centers: np.ndarray, areas: np.ndarray) -> HoleAxis | None:
    total = float(areas.sum())
    if not total > 0 or len(areas) < 3:
        return None
    S = (areas[:, None] * normals).T @ normals / total
    lam, vec = np.linalg.eigh(S)
    # cylinder: normals perpendicular to the axis (lam0 ~ 0) and spread around it (lam1 > 0)
    if lam[0] > 0.02 or lam[1] < 0.01:
        return None
    d = vec[:, 0]
    nn = normals - np.outer(normals @ d, d)
    nn /= np.maximum(np.linalg.norm(nn, axis=1, keepdims=True), 1e-300)
    # least-squares intersection of the normal lines in the plane perpendicular to d
    proj = np.eye(3)[None] - nn[:, :, None] * nn[:, None, :] - np.outer(d, d)[None]
    A = np.einsum("t,tij->ij", areas, proj)
    rhs = np.einsum("t,tij,tj->i", areas, proj, centers)
    p = np.linalg.lstsq(A, rhs, rcond=1e-10)[0]
    rel = centers - p
    radial = rel - np.outer(rel @ d, d)
    dist = np.linalg.norm(radial, axis=1)
    radius = float(areas @ dist / total)
    if not radius > 0 or float(np.sqrt(areas @ (dist - radius) ** 2 / total)) > 0.05 * radius:
        return None
    return HoleAxis(point=p, direction=d, radius=radius)


def hole_axes(mesh: trimesh.Trimesh, face_ids: np.ndarray) -> list[HoleAxis]:
    """One fitted axis per connected patch of the selected triangles (each must be a cylinder)."""
    faces = np.unique(np.asarray(face_ids, dtype=np.int64))
    if faces.size == 0:
        raise ValueError("bearing distribution: the selection has no surface triangles")
    normals = np.asarray(mesh.face_normals)[faces]
    centers = np.asarray(mesh.triangles_center)[faces]
    areas = np.asarray(mesh.area_faces)[faces]
    local = np.full(len(mesh.faces), -1, dtype=np.int64)
    local[faces] = np.arange(faces.size)
    adj = np.asarray(mesh.face_adjacency, dtype=np.int64).reshape(-1, 2)
    adj = local[adj]
    adj = adj[(adj >= 0).all(axis=1)]
    graph = coo_matrix((np.ones(len(adj)), (adj[:, 0], adj[:, 1])), shape=(faces.size,) * 2)
    n_comp, label = connected_components(graph, directed=False)
    axes = [
        _fit_axis(normals[label == k], centers[label == k], areas[label == k])
        for k in range(n_comp)
    ]
    if all(a is not None for a in axes):
        return [a for a in axes if a is not None]
    whole = _fit_axis(normals, centers, areas)  # e.g. one hole split into unconnected patches
    if whole is None:
        raise ValueError(
            "bearing distribution needs a cylindrical hole (pin or bolt bore): the selected "
            "surface is not a cylinder; target the hole's S# (kind cylinder)"
        )
    return [whole]


@dataclass(frozen=True)
class Bore:
    """A closed concave cylinder of a mesh (a pin or bolt hole): its axis, the largest vertex
    distance from it (`outer`, >= the tessellated wall everywhere) and its span lo..hi along
    `axis.direction` from `axis.point`."""

    axis: HoleAxis
    outer: float
    lo: float
    hi: float
    groups: tuple[int, ...]  # indices into the `face_groups` given to `find_bores`

    def volume(self, sections: int = 64) -> trimesh.Trimesh:
        """The bore's empty space as a closed cylinder (circumscribes the tessellated wall)."""
        height = self.hi - self.lo
        r = self.outer / np.cos(np.pi / sections)
        cyl = trimesh.creation.cylinder(radius=r, height=height, sections=sections)
        z = np.array([0.0, 0.0, 1.0])
        d = self.axis.direction
        rot = trimesh.geometry.align_vectors(z, d)
        rot[:3, 3] = self.axis.point + 0.5 * (self.lo + self.hi) * d
        cyl.apply_transform(rot)
        return cyl

    def through(self, design: trimesh.Trimesh, bodies: Sequence[trimesh.Trimesh]) -> Bore:
        """This bore lengthened along its axis through the closed `bodies` (keep-ins) that
        cover an open end of it (a boss taller than the plate), so a through hole stays one
        instead of being capped by the zone. A blind end (design material right past it) and a
        body with a hole of its own on the axis (a ring) are left alone."""
        d, p0 = self.axis.direction, self.axis.point
        lo, hi = self.lo, self.hi
        eps = 1e-3 * max(hi - lo, self.outer)
        closed = [b for b in bodies if len(b.faces) and b.is_watertight]
        for sign in (-1.0, 1.0):
            end = hi if sign > 0 else lo
            probe = (p0 + (end + sign * eps) * d)[None, :]
            if design.is_watertight and design.contains(probe)[0]:
                continue
            reach = end
            for body in closed:
                if body.contains(probe)[0]:
                    t = (np.asarray(body.vertices) - p0) @ d
                    reach = max(reach, float(t.max())) if sign > 0 else min(reach, float(t.min()))
            if reach != end:
                if sign > 0:
                    hi = reach + eps
                else:
                    lo = reach - eps
        return replace(self, lo=lo, hi=hi)


BORE_MAX_GAP_DEG = 75.0  # wider angular gap around the axis: an arc (fillet, slot end), no bore


def find_bores(mesh: trimesh.Trimesh, face_groups: Sequence[np.ndarray]) -> list[Bore]:
    """Holes among `face_groups` (triangle ids, e.g. one per cylinder facet): groups whose
    normals point at their fitted axis (concave) and that, merged with the groups on the same
    axis (a STEP bore split into half faces), go all the way round it (no gap over 75 deg)."""
    normals = np.asarray(mesh.face_normals)
    centers = np.asarray(mesh.triangles_center)
    areas = np.asarray(mesh.area_faces)
    fits: list[tuple[int, HoleAxis]] = []
    for g, ids in enumerate(face_groups):
        ids = np.unique(np.asarray(ids, dtype=np.int64))
        ax = _fit_axis(normals[ids], centers[ids], areas[ids]) if ids.size else None
        if ax is None:
            continue
        rel = centers[ids] - ax.point
        radial = rel - np.outer(rel @ ax.direction, ax.direction)
        radial /= np.maximum(np.linalg.norm(radial, axis=1, keepdims=True), 1e-300)
        if float(areas[ids] @ np.einsum("ij,ij->i", normals[ids], radial)) < 0:
            fits.append((g, ax))
    merged: list[list[tuple[int, HoleAxis]]] = []
    for g, ax in fits:
        for cluster in merged:
            ref = cluster[0][1]
            off = ax.point - ref.point
            off -= (off @ ref.direction) * ref.direction
            if (
                abs(float(ax.direction @ ref.direction)) > 0.999
                and abs(ax.radius - ref.radius) <= 0.02 * ref.radius
                and float(np.linalg.norm(off)) <= 0.02 * ref.radius
            ):
                cluster.append((g, ax))
                break
        else:
            merged.append([(g, ax)])
    out: list[Bore] = []
    faces = np.asarray(mesh.faces)
    verts = np.asarray(mesh.vertices)
    for cluster in merged:
        ax = cluster[0][1]
        ids = np.concatenate([np.asarray(face_groups[g], dtype=np.int64) for g, _ in cluster])
        v = verts[np.unique(faces[ids])]
        rel = v - ax.point
        t = rel @ ax.direction
        radial = rel - np.outer(t, ax.direction)
        u = np.cross(ax.direction, [1.0, 0.0, 0.0] if abs(ax.direction[0]) < 0.9 else [0, 1, 0])
        u /= np.linalg.norm(u)
        w = np.cross(ax.direction, u)
        ang = np.sort(np.arctan2(radial @ w, radial @ u))
        gaps = np.diff(np.concatenate([ang, ang[:1] + 2 * np.pi]))
        if not ang.size or np.degrees(gaps.max()) > BORE_MAX_GAP_DEG or not t.max() > t.min():
            continue
        out.append(
            Bore(
                axis=ax,
                outer=float(np.linalg.norm(radial, axis=1).max()),
                lo=float(t.min()),
                hi=float(t.max()),
                groups=tuple(g for g, _ in cluster),
            )
        )
    return out


def cylinder_selection_axis(transform16: Sequence[float], size: Sequence[float]) -> HoleAxis:
    """Axis of a `cylinder` primitive selection (local Y, column-major transform)."""
    m = np.asarray(transform16, dtype=np.float64).reshape(4, 4).T
    d = m[:3, :3] @ np.array([0.0, 1.0, 0.0])
    norm = float(np.linalg.norm(d))
    if not norm > 0:
        raise ValueError("cylinder selection transform is singular")
    return HoleAxis(point=m[:3, 3].copy(), direction=d / norm, radius=abs(float(size[0])))


def bearing_weights(
    xyz: np.ndarray,
    force: Sequence[float],
    axes: Sequence[HoleAxis],
    area: np.ndarray | None = None,
    vector_area: np.ndarray | None = None,
) -> np.ndarray:
    """(n,) pin-bearing weights: max(0, n_i . F_hat) x a_i with n_i the outward-from-axis
    direction of each node from the axis of its hole (the nearest axis surface) and a_i its area,
    or with `vector_area` (n, 3) its wall area facing the axis, max(0, -A_i . n_i): end faces and
    outer surfaces caught by the selection then carry nothing."""
    F = _vec3(force, "force")
    fn = float(np.linalg.norm(F))
    if fn == 0.0:
        raise ValueError(
            "bearing distribution needs a non-zero force: it loads the side of the hole the force "
            "pushes into"
        )
    if not axes:
        raise ValueError("bearing distribution: no hole axis")
    F_hat = F / fn
    # a fitted axis carries ~1e-16 of rounding noise: an axial force must not pick nodes by it
    carried = np.array(
        [np.linalg.norm(F_hat - (F_hat @ ax.direction) * ax.direction) > _AXIAL_TOL for ax in axes]
    )
    if not carried.any():
        raise ValueError(
            "bearing distribution: the force is parallel to the hole axis, so no part of the hole "
            "wall faces it; use distribution 'area' (or 'uniform') for an axial load"
        )
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    best = np.full(len(xyz), np.inf)
    radial = np.zeros_like(xyz)
    ok = np.zeros(len(xyz), dtype=bool)
    for ax, carries in zip(axes, carried, strict=True):
        rel = xyz - ax.point
        rad = rel - np.outer(rel @ ax.direction, ax.direction)
        dist = np.linalg.norm(rad, axis=1)
        gap = np.abs(dist - ax.radius)
        better = gap < best
        best[better] = gap[better]
        radial[better] = rad[better] / np.maximum(dist[better, None], 1e-300)
        ok[better] = carries
    w = np.maximum(0.0, radial @ F_hat) * ok
    if vector_area is not None:
        wall = np.maximum(0.0, -np.einsum("ij,ij->i", np.asarray(vector_area), radial))
        if not wall.any():
            raise ValueError(
                "bearing distribution: the selected surface does not face its axis, so it is not "
                "the wall of a hole (a shaft, boss or end face?); target the bore's S#"
            )
        w = w * wall
    elif area is not None:
        w = w * np.asarray(area, dtype=np.float64)
    if not w.any():
        raise ValueError(
            "bearing distribution: no selected part of the hole wall is on the side the force "
            "pushes into; select the whole bore"
        )
    return w
