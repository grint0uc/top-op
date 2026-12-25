"""Post-run checks of the thresholded part: separate bodies, sealed cavities, loads/supports that
no solid element carries. Pure numpy/scipy; fast (a few labelling passes)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from itertools import product

import numpy as np
from scipy import ndimage

from topop.core.problem import Grid

MAX_LISTED = 10  # bodies / cavities listed individually (the rest are only counted)
WEAK_FRACTION = 0.01  # edge/corner-joined voxels of the main body below this share go unmentioned
_FULL = np.ones((3, 3, 3), dtype=bool)  # 26-connectivity (material)
_FACE = ndimage.generate_binary_structure(3, 1)  # 6-connectivity (void, face joins)

MaskSource = Mapping[str, np.ndarray] | Callable[[], Mapping[str, np.ndarray]] | None


def node_elements(nodes: np.ndarray, shape: tuple[int, int, int]) -> np.ndarray:
    """(n, 8) flat ids of the elements around each full-grid node; -1 where outside the grid."""
    nodes = np.asarray(nodes, dtype=np.int64).ravel()
    nx, ny, nz = shape
    ix, iy, iz = np.unravel_index(nodes, (nx + 1, ny + 1, nz + 1))
    out = np.full((nodes.size, 8), -1, dtype=np.int64)
    for k, (dx, dy, dz) in enumerate(product((-1, 0), repeat=3)):
        ex, ey, ez = ix + dx, iy + dy, iz + dz
        ok = (ex >= 0) & (ex < nx) & (ey >= 0) & (ey < ny) & (ez >= 0) & (ez < nz)
        out[ok, k] = np.ravel_multi_index((ex[ok], ey[ok], ez[ok]), shape)
    return out


def bc_element_mask(node_sets: Mapping[str, np.ndarray] | list, shape: tuple[int, int, int]):
    """bool (nx,ny,nz): elements touching any of the given node sets."""
    mask = np.zeros(int(np.prod(shape)), dtype=bool)
    sets = node_sets.values() if isinstance(node_sets, Mapping) else node_sets
    for nodes in sets:
        if np.asarray(nodes).size:
            ids = node_elements(nodes, shape).ravel()
            mask[ids[ids >= 0]] = True
    return mask.reshape(shape)


def enclosed_voids(solid: np.ndarray) -> tuple[np.ndarray, int]:
    """(labels, n): void components (6-connected) that do not reach the grid border, labelled
    1..n in an (nx,ny,nz) int array (0 = solid or open void)."""
    void = np.pad(~np.asarray(solid, dtype=bool), 1, constant_values=True)
    padded, n = ndimage.label(void, structure=_FACE)
    # the padding is one component; everything joined to it is open (relabel the rest 1..k)
    keep = np.ones(n + 1, dtype=bool)
    keep[0] = False
    keep[padded[0, 0, 0]] = False
    labels = padded[1:-1, 1:-1, 1:-1]
    remap = np.zeros(n + 1, dtype=np.int32)
    remap[keep] = np.arange(1, int(keep.sum()) + 1, dtype=np.int32)
    return remap[labels], int(keep.sum())


def fill_cavities(rho: np.ndarray, threshold: float = 0.5, active: np.ndarray | None = None):
    """`rho` with every sealed void (see `enclosed_voids`) at the threshold set to 1; with
    `active`, inactive (keep-out / non-design) cells stay as they are."""
    rho = np.asarray(rho)
    solid = rho >= threshold
    fill = np.ones(rho.shape, dtype=bool)
    if active is not None:
        fill = np.asarray(active, dtype=bool)
        solid &= fill
    labels, n = enclosed_voids(solid)
    out = rho.copy()
    if n:
        out[(labels > 0) & fill] = 1.0
    return out


def _fmt(x: float) -> str:
    return f"{x:.4g}"


def _xyz(grid: Grid, cell_xyz: np.ndarray) -> list[float]:
    return [round(float(v), 6) for v in np.asarray(grid.origin) + grid.h * (cell_xyz + 0.5)]


def solid_report(
    rho: np.ndarray,
    active: np.ndarray,
    passive: np.ndarray,
    grid: Grid,
    load_nodes_by_label: Mapping[str, np.ndarray],
    support_nodes_by_label: Mapping[str, np.ndarray],
    threshold: float = 0.5,
    keep_in: MaskSource = None,
) -> dict:
    """What the part thresholded at `threshold` looks like as a solid.

    Material: rho >= threshold, 26-connected. The main body is the largest one that touches a
    support (the largest overall when none does): a keep-in ring around a clamped bolt touches
    more support nodes than the part, but it is not the part. `keep_in` maps a body
    label ("B3") to its element mask (or is a callable returning that mapping, only called when a
    separate body contains passive solid). Returns a JSON-ready dict with plain-English `warnings`.
    """
    shape = tuple(int(s) for s in grid.shape)
    active = np.asarray(active, dtype=bool)
    rho = np.nan_to_num(np.asarray(rho, dtype=np.float64))
    solid = active & (rho >= threshold)
    h3 = float(grid.h) ** 3
    labels, n = ndimage.label(solid, structure=_FULL)
    flat = labels.ravel()
    sizes = np.bincount(flat, minlength=n + 1)

    def adjacency(nodes: np.ndarray) -> np.ndarray:
        return node_elements(nodes, shape) if np.asarray(nodes).size else np.empty((0, 8), int)

    adj = {
        lab: adjacency(nodes)
        for lab, nodes in [*load_nodes_by_label.items(), *support_nodes_by_label.items()]
    }

    def comps_of(a: np.ndarray) -> np.ndarray:
        """(n_nodes, 8) component label of each adjacent element (0 = none / not solid)."""
        return np.where(a >= 0, flat[np.maximum(a, 0)], 0)

    # main body: the largest body next to a support
    support_hits = np.zeros(n + 1, dtype=np.int64)
    for lab in support_nodes_by_label:
        a = adj[lab]
        ids = np.unique(a[a >= 0])
        support_hits += np.bincount(flat[ids], minlength=n + 1)
    support_hits[0] = 0
    if n == 0:
        main = 0
    elif support_hits.any():
        main = int(np.argmax(np.where(support_hits > 0, sizes, -1)))
    else:
        main = int(np.argmax(sizes[1:])) + 1

    # per load / support: nodes with no solid element, nodes not on the main body
    boundaries: dict[str, dict] = {}
    touches: dict[str, set[int]] = {}
    warnings: list[str] = []
    for kind, group in (("load", load_nodes_by_label), ("support", support_nodes_by_label)):
        for lab in group:
            a = adj[lab]
            c = comps_of(a)
            on_any = (c > 0).any(axis=1)
            on_main = (c == main).any(axis=1) if main else np.zeros(len(a), dtype=bool)
            touches[lab] = set(np.unique(c[c > 0]).tolist())
            row = {
                "kind": kind,
                "n_nodes": len(a),
                "off_solid": int((~on_any).sum()),
                "off_main": int((~on_main).sum()),
            }
            if row["off_solid"]:
                near = a[~on_any]
                near = near[near >= 0]
                vals = rho.ravel()[near[active.ravel()[near]]]
                # rounded down: a density just under the threshold must not print as it
                top = float(vals.max()) if vals.size else 0.0
                row["max_rho_off"] = math.floor(top * 1000) / 1000
            boundaries[lab] = row
            if not len(a):
                continue
            if row["off_solid"] == len(a):
                what = "its node" if len(a) == 1 else f"any of its {len(a)} nodes"
                warnings.append(
                    f"{lab}: no solid element (density >= {_fmt(threshold)}) touches {what}; "
                    f"the thresholded part does not carry this {kind}"
                )
            elif row["off_solid"] and kind == "load":
                # a support face the part only partly uses is normal (fixed void nodes do nothing)
                warnings.append(
                    f"{lab}: {row['off_solid']} of {len(a)} nodes touch no solid element "
                    f"(density >= {_fmt(threshold)}; max nearby {row['max_rho_off']}); cover the "
                    f"{kind} faces with a keep-in or lower the export threshold"
                )
            elif main and row["off_main"] == len(a):
                verb = "acts on" if kind == "load" else "holds only"
                warnings.append(f"{lab} {verb} a separate body that is not connected to the part")
            elif main and row["off_main"] and kind == "load":
                warnings.append(
                    f"{lab}: {row['off_main']} of {len(a)} nodes are on a separate body, not on "
                    "the main part"
                )

    # bodies
    order = [int(c) for c in np.argsort(-sizes[1:], kind="stable") + 1 if c != main]
    passive_solid = (np.asarray(passive) == 1) & active
    passive_count = np.bincount(flat[passive_solid.ravel()], minlength=n + 1)
    idx = np.indices(shape).reshape(3, -1).T[flat > 0] if n else np.empty((0, 3))
    lab_of = flat[flat > 0]
    centroid = np.zeros((n + 1, 3))
    for d in range(3):
        centroid[:, d] = np.bincount(lab_of, weights=idx[:, d], minlength=n + 1)
    centroid[1:] /= np.maximum(sizes[1:, None], 1)
    masks: Mapping[str, np.ndarray] | None = None

    def keep_in_labels(comp: int) -> list[str]:
        nonlocal masks
        if keep_in is None or not passive_count[comp]:
            return []
        if masks is None:
            masks = keep_in() if callable(keep_in) else keep_in
        return [b for b, m in masks.items() if np.any(np.asarray(m) & (labels == comp))]

    def body(comp: int) -> dict:
        out = {
            "voxels": int(sizes[comp]),
            "volume": float(sizes[comp] * h3),
            "centroid": _xyz(grid, centroid[comp]),
        }
        out["loads"] = [lab for lab in load_nodes_by_label if comp in touches[lab]]
        out["supports"] = [lab for lab in support_nodes_by_label if comp in touches[lab]]
        out["passive"] = bool(passive_count[comp])
        kin = keep_in_labels(comp)
        if kin:
            out["keep_in"] = kin
        return out

    others = [body(c) for c in order[:MAX_LISTED]]
    if others:
        extra = sizes[order].sum()
        for b in others:
            for k in b.get("keep_in", []):
                warnings.append(
                    f"keep-in {k} is a separate body not connected to the part "
                    f"({b['voxels']} voxels around {b['centroid']})"
                )
            if b["passive"] and not b.get("keep_in"):
                warnings.append(
                    f"a keep-in (passive solid) body around {b['centroid']} is not connected to "
                    "the part"
                )
        floating = [b for b in others if not b["supports"]]
        msg = (
            f"the part has {len(order)} separate bod{'y' if len(order) == 1 else 'ies'} besides "
            f"the main one ({int(extra)} voxels, volume {_fmt(extra * h3)}"
        )
        if floating:
            k = len(floating) if len(order) <= MAX_LISTED else "some"
            msg += f"; {k} of them touch{'es' if k == 1 else ''} no support"
        warnings.append(
            msg + "): an exported STL has several shells; raise volfrac, refine the grid or "
            "lower the export threshold, or add a load/support to floating keep-ins"
        )

    # face connectivity of the main body (edge/corner-only joins are hinges in the FE model)
    face_pieces = weak = 0
    if main:
        sub = labels == main
        lab6, face_pieces = ndimage.label(sub, structure=_FACE)
        if face_pieces > 1:
            weak = int(sizes[main]) - int(np.bincount(lab6.ravel())[1:].max())
        if weak and weak >= WEAK_FRACTION * sizes[main]:
            warnings.append(
                f"the main body falls into {face_pieces} face-connected pieces "
                f"({weak} of {int(sizes[main])} voxels join only by edges or "
                "corners, which carry load poorly); a finer grid or larger volfrac helps"
            )
    elif n == 0:
        warnings.append(f"no element reaches density {_fmt(threshold)}")

    # sealed cavities
    vlab, nv = enclosed_voids(solid)
    vsizes = np.bincount(vlab.ravel(), minlength=nv + 1)[1:] if nv else np.zeros(0, dtype=int)
    # cavities holding inactive cells (a keep-out or a hollow design mesh): fill_cavities only
    # fills active cells, so those stay
    closed = np.bincount(vlab[~active], minlength=nv + 1)[1:] > 0 if nv else np.zeros(0, bool)
    vsorted = np.sort(vsizes)[::-1]
    cavities = {
        "count": int(nv),
        "voxels": int(vsizes.sum()),
        "volume": float(vsizes.sum() * h3),
        "volumes": [float(v * h3) for v in vsorted[:MAX_LISTED]],
        "fillable": int((~closed).sum()),
        "in_keep_out": int(closed.sum()),
    }

    def cavs(k: int) -> str:
        return f"{k} sealed cavit{'y' if k == 1 else 'ies'}"

    if cavities["fillable"]:
        k = cavities["fillable"]
        warnings.append(
            f"{cavs(k)}, volume {_fmt(vsizes[~closed].sum() * h3)} (mesh units^3; resin/powder "
            "traps in additive manufacturing); "
            f"export_stl(fill_cavities=true) fills {'it' if k == 1 else 'them'}"
        )
    if cavities["in_keep_out"]:
        k = cavities["in_keep_out"]
        warnings.append(
            f"{cavs(k)}, volume {_fmt(vsizes[closed].sum() * h3)}, lie{'s' if k == 1 else ''} in "
            "keep-out or non-design space enclosed by the part; fill_cavities cannot fill "
            f"{'it' if k == 1 else 'them'} (open the keep-out to the outside if powder or resin "
            "must drain)"
        )

    out: dict = {
        "threshold": float(threshold),
        "n_solid": int(solid.sum()),
        "n_bodies": int(n),
        "main_body": body(main) if main else None,
        "other_bodies": others,
        "face_pieces": int(face_pieces),
        "face_weak_voxels": int(weak),
        "cavities": cavities,
        "boundaries": boundaries,
        "warnings": warnings,
    }
    return out


__all__ = [
    "bc_element_mask",
    "enclosed_voids",
    "fill_cavities",
    "node_elements",
    "solid_report",
]
