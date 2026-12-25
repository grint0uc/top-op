"""Mirror-symmetry checks of a problem set-up for the `RunParams.symmetry` planes.

The optimizer ties the design variables across each plane (`optimize.Symmetry`), which is only
the optimum when the load cases, the supports and the passive cells are mirror-invariant too.
These checks find where they are not, and `symmetrize_passive` makes the passive mask symmetric
(a keep-in whose face lies on voxel centres voxelizes half-open, so one side gets a layer more).

A load case is mirror-invariant when its mirrored nodal force field is +F or -F (compliance is
quadratic in F) or +-F of another case. Fields are compared after summing them into blocks of
`BLOCK` nodes, so a node set that differs by a voxel layer on one side still matches.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from topop.core.problem import Grid, SymmetryPlane

BLOCK = 2  # nodes per comparison block along each axis
LOAD_TOL = 0.1  # relative mismatch of the blocked load fields (0 = mirror image, 1 = disjoint)
SUPPORT_TOL = 0.1  # fraction of fixed DOFs (blocked counts) without a fixed mirror DOF
DOMAIN_TOL = 0.05  # fraction of active cells without an active mirror (as optimize warns)


@dataclass(frozen=True)
class Plane:
    axis: int  # 0, 1, 2
    s2: int  # twice the plane index along the axis, in element units (mirror of i: s2 - 1 - i)
    position: float  # snapped world coordinate

    @property
    def name(self) -> str:
        return f"{'xyz'[self.axis]}={self.position:g}"


def snap_planes(grid: Grid, active: np.ndarray, planes: Sequence[SymmetryPlane]) -> list[Plane]:
    """Snap each plane like `optimize.Symmetry`: to the nearest element boundary or centre;
    position None -> centre of the active region's bounding box along the axis."""
    out: list[Plane] = []
    for plane in planes:
        a = "xyz".index(plane.axis)
        if plane.position is None:
            idx = np.flatnonzero(np.asarray(active).any(axis=tuple(k for k in range(3) if k != a)))
            if idx.size == 0:
                continue
            s2 = int(idx[0] + idx[-1] + 1)
        else:
            s2 = int(np.rint(2.0 * (plane.position - grid.origin[a]) / grid.h))
        out.append(Plane(a, s2, float(grid.origin[a] + 0.5 * s2 * grid.h)))
    return out


def mirror_cells(arr: np.ndarray, plane: Plane, fill=False) -> np.ndarray:
    """out[i] = arr[mirror(i)] along the plane's axis; `fill` where the mirror is off the grid."""
    n = arr.shape[plane.axis]
    idx = plane.s2 - 1 - np.arange(n)
    ok = (idx >= 0) & (idx < n)
    out = np.take(arr, np.clip(idx, 0, n - 1), axis=plane.axis)
    sl = [slice(None)] * arr.ndim
    sl[plane.axis] = ~ok
    out[tuple(sl)] = fill
    return out


def symmetrize_passive(
    active: np.ndarray, passive: np.ndarray, planes: Sequence[Plane]
) -> tuple[np.ndarray, int]:
    """(passive with solid |= mirror(solid) on active free cells, number of cells added).

    Repeats over all planes until nothing changes (the orbit of every passive solid cell)."""
    active = np.asarray(active, dtype=bool)
    out = np.array(passive, dtype=np.int8, copy=True)
    added = 0
    for _ in range(4 * max(1, len(planes))):
        changed = 0
        for pl in planes:
            add = mirror_cells(out == 1, pl) & active & (out == 0)
            k = int(add.sum())
            if k:
                out[add] = 1
                changed += k
        added += changed
        if not changed:
            break
    return out, added


def mirror_orbit(mask: np.ndarray, planes: Sequence[Plane]) -> np.ndarray:
    """bool: `mask` plus its mirror images about every plane, repeated until nothing changes."""
    out = np.array(mask, dtype=bool, copy=True)
    for _ in range(4 * max(1, len(planes))):
        before = int(out.sum())
        for pl in planes:
            out |= mirror_cells(out, pl)
        if int(out.sum()) == before:
            break
    return out


def domain_unmatched(active: np.ndarray, plane: Plane) -> float:
    """Fraction of active cells whose mirror is not active (or off the grid)."""
    active = np.asarray(active, dtype=bool)
    n = int(active.sum())
    return float((active & ~mirror_cells(active, plane)).sum()) / max(n, 1)


def _mirror_nodes(grid: Grid, nodes: np.ndarray, plane: Plane) -> tuple[np.ndarray, np.ndarray]:
    """(mirrored full-grid node ids, valid) for node ids; node j along the axis -> s2 - j."""
    ijk = np.stack(np.unravel_index(nodes, grid.node_shape))
    ijk[plane.axis] = plane.s2 - ijk[plane.axis]
    ok = (ijk[plane.axis] >= 0) & (ijk[plane.axis] < grid.node_shape[plane.axis])
    ijk[plane.axis] = np.clip(ijk[plane.axis], 0, grid.node_shape[plane.axis] - 1)
    return np.ravel_multi_index(tuple(ijk), grid.node_shape), ok


def _block_keys(grid: Grid, nodes: np.ndarray, plane: Plane) -> np.ndarray:
    """(n, 3) block index per node; along the plane axis the blocks are mirror images of each
    other (key -> -key under the mirror), across it plain node // BLOCK."""
    ijk = np.stack(np.unravel_index(nodes, grid.node_shape), axis=1).astype(np.int64)
    keys = ijk // BLOCK
    d = 2 * ijk[:, plane.axis] - plane.s2  # signed offset from the plane, half-node units
    keys[:, plane.axis] = np.sign(d) * (1 + (np.abs(d) - 1) // (2 * BLOCK))
    return keys


def _blocked(keys: np.ndarray, values: np.ndarray) -> dict[tuple[int, int, int], np.ndarray]:
    if keys.shape[0] == 0:
        return {}
    uk, inv = np.unique(keys, axis=0, return_inverse=True)
    sums = np.zeros((uk.shape[0], values.shape[1]))
    np.add.at(sums, inv.ravel(), values)
    return {tuple(k): s for k, s in zip(uk.tolist(), sums)}


def _mirror_blocks(b: dict, plane: Plane, flip: np.ndarray) -> dict:
    out = {}
    for k, v in b.items():
        mk = list(k)
        mk[plane.axis] = -mk[plane.axis]
        out[tuple(mk)] = v * flip
    return out


def _mismatch(a: dict, b: dict) -> float:
    """||a - b|| / (||a|| + ||b||) over the union of blocks: 0 equal, 1 disjoint or opposite."""
    keys = set(a) | set(b)
    if not keys:
        return 0.0
    z = np.zeros(next(iter(a.values() if a else b.values())).shape)
    diff = sum(float(np.sum((a.get(k, z) - b.get(k, z)) ** 2)) for k in keys)
    na = np.sqrt(sum(float(np.sum(v**2)) for v in a.values()))
    nb = np.sqrt(sum(float(np.sum(v**2)) for v in b.values()))
    return float(np.sqrt(diff) / max(na + nb, 1e-300))


def nodal_forces(grid: Grid, load) -> tuple[np.ndarray, np.ndarray]:
    """(node ids, (n, 3) nodal forces) of a `Load`: force split by `weights` (equal if None),
    plus the moment (and the remote-point arm (point - centroid) x force) as nodal forces
    w_i a x r_i with sum r_i x f_i = M. Mirror-equivariant, which is all the check needs."""
    nodes = np.asarray(load.nodes, dtype=np.int64)
    if nodes.size == 0:
        return nodes, np.zeros((0, 3))
    w = getattr(load, "weights", None)
    w = np.ones(nodes.size) if w is None else np.asarray(w, dtype=np.float64)
    w = w / w.sum() if w.sum() > 0 else np.full(nodes.size, 1.0 / nodes.size)
    force = np.asarray(load.force, dtype=np.float64)
    f = np.outer(w, force)
    moment = np.asarray(getattr(load, "moment", (0.0, 0.0, 0.0)), dtype=np.float64)
    point = getattr(load, "point", None)
    xyz = np.asarray(grid.origin) + grid.h * np.stack(
        np.unravel_index(nodes, grid.node_shape), axis=1
    )
    c = w @ xyz
    if point is not None:
        moment = moment + np.cross(np.asarray(point, dtype=np.float64) - c, force)
    if np.any(moment):
        r = xyz - c
        J = np.einsum("i,ij,ik->jk", w, r, r)
        J = np.trace(J) * np.eye(3) - J
        f = f + w[:, None] * np.cross(np.linalg.pinv(J) @ moment, r)
    return nodes, f


def _label_list(labels: Sequence[str]) -> str:
    return ", ".join(labels)


def load_warnings(grid: Grid, plane: Plane, loads: Sequence, labels: Sequence[str]) -> list[str]:
    """One warning per load case whose mirrored field is neither +-itself nor +-another case."""
    flip = np.ones(3)
    flip[plane.axis] = -1.0
    cases: dict[int, list[int]] = {}
    for i, ld in enumerate(loads):
        cases.setdefault(int(ld.case), []).append(i)
    blocks: dict[int, dict] = {}
    for case, idx in cases.items():
        parts = [nodal_forces(grid, loads[i]) for i in idx]
        nodes = np.concatenate([p[0] for p in parts])
        f = np.concatenate([p[1] for p in parts])
        blocks[case] = _blocked(_block_keys(grid, nodes, plane), f)
    out = []
    for case, b in sorted(blocks.items()):
        if not b or max(float(np.abs(v).max()) for v in b.values()) == 0.0:
            continue
        m = _mirror_blocks(b, plane, flip)
        best = min(
            _mismatch(m, {k: s * v for k, v in other.items()})
            for other in blocks.values()
            for s in (1.0, -1.0)
        )
        if best > LOAD_TOL:
            names = _label_list([labels[i] for i in cases[case]])
            out.append(
                f"symmetry {plane.name}: load case {case} ({names}) is not mirror-symmetric "
                f"({100 * best:.0f} % mismatch): its mirror image is neither +F nor -F of any "
                "case, so the mirrored design is a compromise between the case and its mirror "
                "image (fine for a part that must take both; otherwise remove the plane)"
            )
    return out


def support_warnings(
    grid: Grid, plane: Plane, supports: Sequence, labels: Sequence[str]
) -> list[str]:
    """A warning when the fixed DOFs (node sets and fix flags) are not mirror-invariant.

    Compares per-block counts of fixed DOFs (union over the supports) with their mirror image,
    so a node layer of voxelization jitter on one side does not count."""
    parts = [
        (np.asarray(sp.nodes, dtype=np.int64), np.asarray(sp.fix, dtype=np.float64))
        for sp in supports
    ]
    if not parts or not any(n.size for n, _ in parts):
        return []
    nodes = np.concatenate([n for n, _ in parts])
    fix = np.concatenate([np.tile(f, (n.size, 1)) for n, f in parts])
    uniq, inv = np.unique(nodes, return_inverse=True)
    fixed = np.zeros((uniq.size, 3))
    np.maximum.at(fixed, inv.ravel(), fix)  # a DOF fixed by two supports counts once
    total = _blocked(_block_keys(grid, uniq, plane), fixed)
    ones, z = np.ones(3), np.zeros(3)
    m = _mirror_blocks(total, plane, ones)
    diff = sum(float(np.abs(total.get(k, z) - m.get(k, z)).sum()) for k in set(total) | set(m))
    frac = diff / max(2 * float(fixed.sum()), 1e-300)
    if frac <= SUPPORT_TOL:
        return []
    bad = []
    for lab, (n, f) in zip(labels, parts):
        own = _blocked(_block_keys(grid, n, plane), np.tile(f, (n.size, 1)))
        lost = sum(
            float(np.maximum(v - total.get(k, z), 0).sum())
            for k, v in _mirror_blocks(own, plane, ones).items()
        )
        if lost > SUPPORT_TOL * max(float(f.sum()) * n.size, 1e-300):
            bad.append(lab)
    who = f" ({_label_list(bad)})" if bad else ""
    msg = (
        f"symmetry {plane.name}: the supports{who} are not mirror-symmetric ({100 * frac:.0f} % "
        "of the fixed DOFs, node sets or fix flags, have no fixed mirror image); the mirrored "
        "design assumes they are"
    )
    return [msg]


def zone_warnings(
    active: np.ndarray,
    passive: np.ndarray,
    plane: Plane,
    zone: np.ndarray | None,
    zone_labels: Sequence[str],
    zone_modes: Sequence[str],
) -> list[str]:
    """Keep-in (passive solid) cells without a passive mirror and keep-out cells whose mirror is
    still active, by zone. `zone[c]` = index of the reference model that set cell c (-1 none)."""
    active = np.asarray(active, dtype=bool)
    solid = active & (np.asarray(passive) == 1)
    out = []
    lone = solid & ~mirror_cells(solid, plane)
    if lone.any():
        # half-open voxelization of a symmetric zone: the lone cells are one layer whose mirror
        # lies right next to the zone's mirror side; anything else is a one-sided zone
        adj = np.zeros_like(solid)
        lo, hi = [slice(None)] * 3, [slice(None)] * 3
        lo[plane.axis], hi[plane.axis] = slice(None, -1), slice(1, None)
        adj[tuple(hi)] |= solid[tuple(lo)]
        adj[tuple(lo)] |= solid[tuple(hi)]
        layer = lone & mirror_cells(adj, plane)
        fixable = lone & mirror_cells(active, plane)
        groups: dict[bool, list[int]] = {True: [], False: []}  # one layer? -> zone indices
        n_zones = len(zone_labels) if zone is not None else 0
        own = [zone == i for i in range(n_zones)] if n_zones else [np.ones_like(solid)]
        for i, m in enumerate(own):
            k = int((lone & m).sum())
            if k:
                groups[int((layer & m).sum()) >= 0.9 * k].append(i)
        if zone is not None and n_zones:
            rest = lone & (zone < 0)
            if rest.any():  # solid cells set by no zone (e.g. passive design mesh cells)
                groups[int((layer & rest).sum()) >= 0.9 * int(rest.sum())].append(-1)
        for one_layer in (True, False):
            idx = groups[one_layer]
            if not idx:
                continue
            mask = np.zeros_like(solid)
            names = []
            for i in idx:
                m = (zone < 0) if i < 0 else own[i]
                mask |= m
                k = int((lone & m).sum())
                lab = zone_labels[i] if n_zones and i >= 0 else "keep-in cells"
                names.append(f"{lab} [{k} cells]")
            verb = "is" if len(names) == 1 else "are"
            n_fix, n_lone = int((fixable & mask).sum()), int((lone & mask).sum())
            if one_layer:
                msg = (
                    f"symmetry {plane.name}: keep_in {_label_list(names)} {verb} not "
                    "mirror-symmetric by one voxel layer (a face on voxel centres voxelizes on "
                    "one side only)"
                )
                if n_fix:
                    msg += f"; the run makes the mirror image of {n_fix} cells solid too"
            else:
                msg = (
                    f"symmetry {plane.name}: keep_in {_label_list(names)} {verb} not symmetric "
                    "about the plane"
                )
                if n_fix:
                    msg += f"; the run adds its mirror image ({n_fix} cells)"
            if n_fix < n_lone:
                msg += f"; {n_lone - n_fix} cells have no active mirror (asymmetric domain)"
            out.append(msg)
    if zone is not None:
        removed = ~active & (zone >= 0) & mirror_cells(active, plane)
        keep_out = np.array([m == "keep_out" for m in zone_modes] + [False], dtype=bool)
        removed &= keep_out[np.where(zone >= 0, zone, len(zone_modes))]
        counts = _by_zone(zone, removed, len(zone_labels))
        if counts:
            names = [f"{zone_labels[i]} [{k} cells]" for i, k in counts]
            verb = "is" if len(names) == 1 else "are"
            out.append(
                f"symmetry {plane.name}: keep_out {_label_list(names)} {verb} not mirror-symmetric "
                "(it removes cells whose mirror stays in the domain)"
            )
    return out


def _by_zone(zone: np.ndarray | None, mask: np.ndarray, n: int) -> list[tuple[int, int]]:
    if zone is None or n == 0:
        return []
    z = zone[mask]
    z = z[z >= 0]
    counts = np.bincount(z, minlength=n)
    return [(i, int(k)) for i, k in enumerate(counts) if k]


def check(
    grid: Grid,
    active: np.ndarray,
    passive: np.ndarray,
    planes: Sequence[SymmetryPlane],
    loads: Sequence = (),
    load_labels: Sequence[str] = (),
    supports: Sequence = (),
    support_labels: Sequence[str] = (),
    zone: np.ndarray | None = None,
    zone_labels: Sequence[str] = (),
    zone_modes: Sequence[str] = (),
    domain: bool = True,
) -> list[str]:
    """Every symmetry warning for the planes (domain, keep-in/out zones, loads, supports).

    `passive` is the mask BEFORE `symmetrize_passive`. `domain=False` skips the active-domain
    check (the optimizer reports it itself)."""
    out: list[str] = []
    load_labels = list(load_labels) or [f"load {i}" for i in range(len(loads))]
    support_labels = list(support_labels) or [f"support {i}" for i in range(len(supports))]
    for pl in snap_planes(grid, active, planes):
        if domain:
            f = domain_unmatched(active, pl)
            if f > DOMAIN_TOL:
                out.append(
                    f"symmetry {pl.name}: asymmetric domain ({100 * f:.0f} % of active cells "
                    "have no active mirror)"
                )
        out += zone_warnings(active, passive, pl, zone, zone_labels, zone_modes)
        if loads:
            out += load_warnings(grid, pl, loads, load_labels)
        if supports:
            out += support_warnings(grid, pl, supports, support_labels)
    snapped = snap_planes(grid, active, planes)
    if len(snapped) > 1:
        before = int((np.asarray(active, dtype=bool) & (np.asarray(passive) == 1)).sum())
        added = symmetrize_passive(active, passive, snapped)[1]
        if added:
            out.append(
                f"symmetry: the keep-in cells are mirrored about every plane and their images "
                f"again, {before} -> {before + added} passive solid cells"
            )
    return out
