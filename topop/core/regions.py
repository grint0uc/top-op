"""Result regions: numbered R# members, nodes and blobs of an optimized density field.

The solid (rho >= threshold, inside `active`) is thinned to a curve skeleton, the skeleton is
split at junction clusters into branches (members) and clusters (nodes), short spurs are pruned
and short links contracted, then every solid voxel goes to its nearest skeleton seed of the same
connected component, so the regions partition the solid exactly. Components without a real
branch (compact lumps) are single blobs. Lengths/thicknesses are in world units (h per voxel);
thickness = 2 x (distance transform - h/2) along the member's skeleton (+h on even sections).
"""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass
from typing import Literal

import numpy as np
from scipy import ndimage, sparse
from scipy.sparse import csgraph

RegionKind = Literal["member", "node", "blob"]

SPUR_FACTOR = 2.0  # spurs shorter than this x junction radius are pruned
BLOB_ASPECT = 1.5  # a lone branch shorter than this x its thickness is a blob

_OFFSETS = np.array([o for o in itertools.product((-1, 0, 1), repeat=3) if o != (0, 0, 0)])
_HALF = np.array([o for o in _OFFSETS if tuple(o) > (0, 0, 0)])  # one of each +-pair


def _intermediates(o: np.ndarray) -> np.ndarray:
    """Offsets d giving a two-step path a -> a+d -> a+o of strictly shorter steps."""
    L2 = int((o * o).sum())
    out = [d for d in _OFFSETS if (d * d).sum() < L2 and ((o - d) ** 2).sum() < L2]
    return np.array(out, dtype=np.int64).reshape(-1, 3)


_INTER = {tuple(o): _intermediates(o) for o in _HALF}

# ---- curve thinning ------------------------------------------------------------------------------
# skimage 0.26 `skeletonize` (Lee) deletes whole components of some cross-sections (2x2, 4x4, 1x2
# bars vanish), so the skeleton is computed here: directional, subfield-parallel removal of simple
# non-end voxels. Voxels of one parity subfield are never 26-adjacent, so removing simple points
# of one subfield at once preserves topology.

_N18 = np.abs(_OFFSETS).sum(axis=1) <= 2
_ADJ26 = [
    [j for j in range(26) if j != i and np.abs(_OFFSETS[i] - _OFFSETS[j]).max() == 1]
    for i in range(26)
]
_ADJ6 = [
    [j for j in range(26) if _N18[j] and np.abs(_OFFSETS[i] - _OFFSETS[j]).sum() == 1]
    for i in range(26)
]
_FACE = [i for i in range(26) if np.abs(_OFFSETS[i]).sum() == 1]
_SIMPLE: dict[int, bool] = {}


def _components(nodes: set[int], adj: list[list[int]]) -> list[set[int]]:
    out, todo = [], set(nodes)
    while todo:
        stack = [todo.pop()]
        comp = set(stack)
        while stack:
            for j in adj[stack.pop()]:
                if j in todo:
                    todo.discard(j)
                    comp.add(j)
                    stack.append(j)
        out.append(comp)
    return out


def _is_simple(pattern: int) -> bool:
    """(26, 6) simple point test on the 26-neighbourhood bit pattern (bit i = _OFFSETS[i])."""
    hit = _SIMPLE.get(pattern)
    if hit is not None:
        return hit
    fg = {i for i in range(26) if pattern >> i & 1}
    ok = len(_components(fg, _ADJ26)) == 1
    if ok:
        bg = {i for i in range(26) if _N18[i] and not pattern >> i & 1}
        ok = sum(1 for c in _components(bg, _ADJ6) if c & set(_FACE)) == 1
    _SIMPLE[pattern] = ok
    return ok


def _thin(mask: np.ndarray) -> np.ndarray:
    """Curve skeleton of a 3D boolean mask (end voxels are kept, so branches survive)."""
    img = np.pad(np.asarray(mask, dtype=bool), 1)
    weights = np.left_shift(np.int64(1), np.arange(26, dtype=np.int64))
    faces = [np.array(d) for d in ((-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0), (0, 0, -1))]
    faces.append(np.array((0, 0, 1)))
    subfields = list(itertools.product((0, 1), repeat=3))
    changed = True
    while changed:
        changed = False
        for d in faces:
            # border voxels in direction d, fixed for the whole direction pass so one pass
            # peels at most one layer (keeps the skeleton centred)
            border = np.argwhere(img)
            border = border[~img[tuple((border + d).T)]]
            # end voxels are judged on the image at the start of the pass: a voxel that only
            # becomes an end because its subfield neighbours were just peeled is a comb tooth
            start = np.zeros(len(border), dtype=np.int64)
            for o in _OFFSETS:
                start += img[tuple((border + o).T)]
            border = border[start > 1]
            parity = border % 2
            for sf in subfields:
                ijk = border[np.all(parity == sf, axis=1)]
                ijk = ijk[img[tuple(ijk.T)]]
                if len(ijk) == 0:
                    continue
                nb = np.stack([img[tuple((ijk + o).T)] for o in _OFFSETS], axis=1)
                if len(ijk) == 0:
                    continue
                pat = nb.astype(np.int64) @ weights
                uniq, inv = np.unique(pat, return_inverse=True)
                simple = np.array([_is_simple(int(p)) for p in uniq], dtype=bool)[inv]
                if simple.any():
                    img[tuple(ijk[simple].T)] = False
                    changed = True
    return img[1:-1, 1:-1, 1:-1]


@dataclass(frozen=True, eq=False)
class Region:
    id: int  # 1-based R# number
    kind: RegionKind
    voxels: np.ndarray  # flat C-order element ids, sorted
    polyline: np.ndarray  # (k, 3) world; member: skeleton branch, node: (1, 3) centre, blob: (0, 3)
    length: float  # world units (0 for node / blob)
    thickness_mean: float  # world units
    thickness_min: float
    centroid: np.ndarray  # (3,) world
    volume: float  # world units^3
    shape: tuple[int, int, int]  # element grid the voxel ids refer to
    neighbors: tuple[int, ...] = ()  # ids of touching regions (26-adjacency)


@dataclass
class _Branch:
    vox: np.ndarray  # global skeleton indices
    path: list[int]  # global skeleton indices along the branch (ends included)
    ends: tuple[int, int]  # cluster label at each path end, -1 = free end
    points: np.ndarray  # (k, 3) voxel-space polyline (cluster centres / extended tips)
    length: float  # voxel units
    closed: bool


def _graph(skel: np.ndarray) -> tuple[np.ndarray, sparse.csr_matrix]:
    """26-adjacency graph of the skeleton voxels, minus the long edge of every voxel triangle
    (a staircase step would otherwise read as a junction)."""
    ijk = np.argwhere(skel)
    n = len(ijk)
    index = np.full(np.asarray(skel.shape) + 2, -1, dtype=np.int64)
    index[tuple((ijk + 1).T)] = np.arange(n)
    rows, cols, wts = [], [], []
    for o in _HALF:
        nb = index[tuple((ijk + 1 + o).T)]
        keep = nb >= 0
        for d in _INTER[tuple(o)]:
            keep &= index[tuple((ijk + 1 + d).T)] < 0
        a = np.flatnonzero(keep)
        rows.append(a)
        cols.append(nb[a])
        wts.append(np.full(len(a), float(np.linalg.norm(o))))
    r = np.concatenate(rows) if rows else np.zeros(0, dtype=np.int64)
    c = np.concatenate(cols) if cols else np.zeros(0, dtype=np.int64)
    w = np.concatenate(wts) if wts else np.zeros(0)
    A = sparse.coo_matrix((w, (r, c)), shape=(n, n))
    return ijk, (A + A.T).tocsr()


def _restrict(A: sparse.csr_matrix, rows: np.ndarray, cols: np.ndarray) -> sparse.csr_matrix:
    Dr = sparse.diags(rows.astype(np.float64))
    Dc = sparse.diags(cols.astype(np.float64))
    M = (Dr @ A @ Dc).tocsr()
    M.eliminate_zeros()
    return M


def _labels(M: sparse.csr_matrix, members: np.ndarray) -> tuple[np.ndarray, int]:
    """Connected components of `M` among `members`; -1 elsewhere, labels in index order."""
    out = np.full(M.shape[0], -1, dtype=np.int64)
    if not members.any():
        return out, 0
    _, lab = csgraph.connected_components(M, directed=False)
    sel = np.flatnonzero(members)
    _, first, inv = np.unique(lab[sel], return_index=True, return_inverse=True)
    order = np.argsort(np.argsort(first))  # relabel by first appearance
    out[sel] = order[inv]
    return out, len(first)


def _extend(p_end: np.ndarray, p_prev: np.ndarray, mask: np.ndarray, reach: float) -> np.ndarray:
    """March from a free skeleton tip along its tangent to where it leaves the solid."""
    d = p_end - p_prev
    nd = float(np.linalg.norm(d))
    if nd < 1e-9:
        return p_end
    d = d / nd
    shape = np.asarray(mask.shape)

    def first_out(t: np.ndarray) -> int:
        q = p_end[None] + t[:, None] * d[None]
        cell = np.floor(q).astype(np.int64)
        inb = np.all((cell >= 0) & (cell < shape), axis=1)
        inside = np.zeros(len(t), dtype=bool)
        inside[inb] = mask[tuple(cell[inb].T)]
        out = np.flatnonzero(~inside)
        return int(out[0]) if len(out) else -1

    coarse = np.arange(1, int(reach / 0.1) + 2) * 0.1
    k = first_out(coarse)
    if k < 0:
        return p_end + coarse[-1] * d
    lo = coarse[k - 1] if k > 0 else 0.0
    fine = lo + np.arange(1, 101) * (coarse[k] - lo) / 100
    j = first_out(fine)
    t_out = fine[j] if j >= 0 else coarse[k]
    return p_end + (t_out - 0.5 * (coarse[k] - lo) / 100) * d


def _dijkstra(adj: list[list[tuple[int, float]]], src: int) -> tuple[list[float], list[int]]:
    inf = float("inf")
    dist = [inf] * len(adj)
    pred = [-1] * len(adj)
    dist[src] = 0.0
    heap = [(0.0, src)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        for v, w in adj[u]:
            nd = d + w
            if nd < dist[v] - 1e-12:
                dist[v] = nd
                pred[v] = u
                heapq.heappush(heap, (nd, v))
    return dist, pred


def _trace(
    vox: np.ndarray,
    nbrs: list[list[tuple[int, float]]],
    attach: list[tuple[int, int, int]],
    centre: np.ndarray,
    pos: np.ndarray,
) -> tuple[list[int], list[int], bool]:
    """Longest terminal-to-terminal path through one branch. Terminals: one virtual node per
    (end voxel, cluster) attachment, plus free ends. Returns (path as global skeleton indices or
    -1 - cluster for virtual ends, end clusters, closed)."""
    m = len(vox)
    loc = {int(v): i for i, v in enumerate(vox)}
    adj: list[list[tuple[int, float]]] = [
        [(loc[u], w) for u, w in nbrs[int(v)] if u in loc] for v in vox
    ]
    deg_in = [len(a) for a in adj]
    virt: list[int] = []  # cluster of each virtual node
    attached = [False] * m
    for v, _, c in attach:
        i = loc[v]
        attached[i] = True
        j = m + len(virt)
        virt.append(c)
        w = max(float(np.linalg.norm(pos[v] - centre[c])), 1e-6)
        adj[i].append((j, w))
        adj.append([(i, w)])
    free = [i for i in range(m) if deg_in[i] <= 1 and not attached[i]]
    terms = list(range(m, m + len(virt))) + free

    def to_global(path: list[int]) -> list[int]:
        return [int(vox[i]) if i < m else -1 - virt[i - m] for i in path]

    def walk(pred: list[int], a: int, b: int) -> list[int]:
        out = [b]
        while out[-1] != a:
            out.append(pred[out[-1]])
        return out[::-1]

    if not terms:  # a closed loop with no junction
        if not adj[0]:
            return [int(vox[0])], [-1, -1], False
        n1 = min(j for j, _ in adj[0])
        cut = [[(j, w) for j, w in a if {i, j} != {0, n1}] for i, a in enumerate(adj)]
        _, pred = _dijkstra(cut, 0)
        return to_global(walk(pred, 0, n1) + [0]), [-1, -1], True
    dist, _ = _dijkstra(adj, terms[0])
    t1 = max((t for t in terms if dist[t] < float("inf")), key=lambda t: (dist[t], -t))
    dist, pred = _dijkstra(adj, t1)
    others = [t for t in terms if t != t1 and dist[t] < float("inf")]
    if not others:
        others = [i for i in range(len(adj)) if dist[i] < float("inf")]
    t2 = max(others, key=lambda t: (dist[t], -t))
    path = walk(pred, t1, t2)
    ends = [virt[t - m] if t >= m else -1 for t in (path[0], path[-1])]
    return to_global(path), ends, False


def _analyze(
    A: sparse.csr_matrix,
    pos: np.ndarray,
    dt_sk: np.ndarray,
    alive: np.ndarray,
    junc: np.ndarray,
    mask: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[_Branch]]:
    """Clusters (labels, centres, radii) and traced branches of the current skeleton state."""
    cl, ncl = _labels(_restrict(A, junc, junc), junc)
    centre = np.zeros((ncl, 3))
    radius = np.zeros(ncl)
    if ncl:
        sel = np.flatnonzero(junc)
        cnt = np.bincount(cl[sel], minlength=ncl)
        for ax in range(3):
            centre[:, ax] = np.bincount(cl[sel], weights=pos[sel, ax], minlength=ncl) / cnt
        np.maximum.at(radius, cl[sel], dt_sk[sel])
    bmask = alive & ~junc
    Ab = _restrict(A, bmask, bmask)
    bl, nbl = _labels(Ab, bmask)
    cross = _restrict(A, bmask, junc).tocoo()
    attach: list[list[tuple[int, int, int]]] = [[] for _ in range(nbl)]
    for v, j in sorted(set(zip(cross.row.tolist(), cross.col.tolist(), strict=True))):
        item = (v, j, int(cl[j]))
        lst = attach[bl[v]]
        if not any(a[0] == v and a[2] == item[2] for a in lst):
            lst.append(item)
    order = np.argsort(bl, kind="stable")
    starts = np.searchsorted(bl[order], np.arange(nbl + 1))
    nbrs: list[list[tuple[int, float]]] = [[] for _ in range(A.shape[0])]
    ip, ix, dw = Ab.indptr, Ab.indices.tolist(), Ab.data.tolist()
    for v in np.flatnonzero(bmask).tolist():
        nbrs[v] = list(zip(ix[ip[v] : ip[v + 1]], dw[ip[v] : ip[v + 1]], strict=True))
    reach = 2.0 * float(dt_sk.max(initial=1.0)) + 3.0
    branches: list[_Branch] = []
    for b in range(nbl):
        vox = np.sort(order[starts[b] : starts[b + 1]])
        path, ends, closed = _trace(vox, nbrs, attach[b], centre, pos)
        pts = np.array([centre[-1 - p] if p < 0 else pos[p] for p in path])
        if not closed and len(pts) >= 2:
            back = min(3, len(pts) - 1)
            if ends[0] < 0:
                pts[0] = _extend(pts[0], pts[back], mask, reach)
            if ends[1] < 0:
                pts[-1] = _extend(pts[-1], pts[-1 - back], mask, reach)
        length = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum()) if len(pts) > 1 else 0
        branches.append(
            _Branch(vox, [p for p in path if p >= 0], (ends[0], ends[1]), pts, length, closed)
        )
    return cl, centre, radius, branches


def _cluster_degree(branches: list[_Branch], ncl: int) -> np.ndarray:
    d = np.zeros(ncl, dtype=np.int64)
    for br in branches:
        for e in br.ends:
            if e >= 0:
                d[e] += 1
    return d


def _simplify(
    A: sparse.csr_matrix,
    pos: np.ndarray,
    dt_sk: np.ndarray,
    mask: np.ndarray,
    min_length_vox: float,
):
    n = A.shape[0]
    alive = np.ones(n, dtype=bool)
    forced = np.zeros(n, dtype=bool)
    dissolved = np.zeros(n, dtype=bool)
    for _ in range(64):
        deg = np.asarray(_restrict(A, alive, alive).getnnz(axis=1)).ravel()
        junc = alive & ~dissolved & ((deg >= 3) | forced)
        cl, centre, radius, branches = _analyze(A, pos, dt_sk, alive, junc, mask)
        ncl = len(radius)
        cdeg = _cluster_degree(branches, ncl)
        # 1) prune short spurs at real junctions, keeping at least one branch per junction
        spurs: dict[int, list[int]] = {}
        for i, br in enumerate(branches):
            a, b = br.ends
            if (a < 0) != (b < 0):
                c = max(a, b)
                if cdeg[c] >= 3 and br.length < max(min_length_vox, SPUR_FACTOR * radius[c]):
                    spurs.setdefault(c, []).append(i)
        changed = False
        for c, idx in sorted(spurs.items()):
            if len(idx) >= cdeg[c]:
                idx = sorted(idx, key=lambda i: (-branches[i].length, i))[1:]
            for i in idx:
                alive[branches[i].vox] = False
                changed = True
        if changed:
            continue
        # 2) dissolve clusters that join fewer than three branch ends
        for c in np.flatnonzero((cdeg >= 1) & (cdeg <= 2)):
            sel = junc & (cl == c)
            dissolved[sel] = True
            forced[sel] = False
            changed = True
        if changed:
            continue
        # 3) contract short links between junctions (and tiny loops) into one node
        for br in branches:
            a, b = br.ends
            if a < 0 or b < 0:
                continue
            limit = (
                max(radius[a], radius[b], min_length_vox)
                if a != b
                else 2.0 * radius[a] + min_length_vox
            )
            if br.length < limit and not forced[br.vox].all():
                forced[br.vox] = True
                dissolved[br.vox] = False
                changed = True
        if not changed:
            return junc, cl, centre, radius, branches
    return junc, cl, centre, radius, branches


def _path_radius(cells: np.ndarray, dt: np.ndarray, feat: np.ndarray) -> np.ndarray:
    """Radius (voxel units) along skeleton cells: distance transform - 1/2, plus 1/2 where the
    cell is one of the two middle cells of an even-thickness section (the cell past it, away
    from the nearest background, is as deep)."""
    cells = np.asarray(cells, dtype=np.int64).reshape(-1, 3)
    base = dt[tuple(cells.T)]
    g = feat[:, cells[:, 0], cells[:, 1], cells[:, 2]].T - cells  # towards nearest background
    ax = np.argmax(np.abs(g), axis=1)
    step = np.zeros_like(cells)
    step[np.arange(len(cells)), ax] = -np.sign(g[np.arange(len(cells)), ax])
    nb = cells + step
    ok = np.all((nb >= 0) & (nb < np.asarray(dt.shape)), axis=1)
    deep = np.zeros(len(cells))
    deep[ok] = dt[tuple(nb[ok].T)]
    flat = ok & (deep >= base - 1e-9) & np.any(step != 0, axis=1)
    return np.maximum(base - 0.5 + 0.5 * flat, 0.5)


def segment_regions(
    rho: np.ndarray,
    active: np.ndarray | None = None,
    h: float = 1.0,
    origin=(0.0, 0.0, 0.0),
    threshold: float = 0.5,
    min_length_vox: float = 3,
) -> list[Region]:
    """Partition the solid of `rho` into numbered members / nodes / blobs (see module doc)."""
    rho = np.asarray(rho, dtype=np.float64)
    if rho.ndim != 3:
        raise ValueError("rho must be a 3D (nx, ny, nz) array")
    shape = (int(rho.shape[0]), int(rho.shape[1]), int(rho.shape[2]))
    origin = np.asarray(origin, dtype=np.float64).reshape(3)
    h = float(h)
    mask = rho >= threshold
    if active is not None:
        mask &= np.asarray(active, dtype=bool).reshape(shape)
    if not mask.any():
        return []
    comp, ncomp = ndimage.label(mask, structure=np.ones((3, 3, 3), dtype=bool))
    dt, feat = ndimage.distance_transform_edt(np.pad(mask, 1), return_indices=True)
    dt = dt[1:-1, 1:-1, 1:-1]
    feat = feat[:, 1:-1, 1:-1, 1:-1] - 1
    skel = _thin(mask)
    ijk, A = _graph(skel)
    pos = ijk + 0.5
    dt_sk = dt[tuple(ijk.T)] if len(ijk) else np.zeros(0)

    if len(ijk):
        junc, cl, centre, radius, branches = _simplify(A, pos, dt_sk, mask, min_length_vox)
    else:
        junc, cl = np.zeros(0, dtype=bool), np.zeros(0, dtype=np.int64)
        centre, radius, branches = np.zeros((0, 3)), np.zeros(0), []
    sk_comp = comp[tuple(ijk.T)] if len(ijk) else np.zeros(0, dtype=np.int64)
    ncl = len(radius)
    cdeg = _cluster_degree(branches, ncl)

    def radius_of(dts: np.ndarray) -> np.ndarray:
        return np.maximum(dts - 0.5, 0.5)

    def path_radius(path: list[int]) -> np.ndarray:
        return _path_radius(ijk[path], dt, feat)

    # per-component decision: blob, or members + nodes
    br_comp = [int(sk_comp[br.vox[0]]) for br in branches]
    cl_comp = np.zeros(ncl, dtype=np.int64)
    if ncl:
        sel = np.flatnonzero(junc)
        cl_comp[cl[sel]] = sk_comp[sel]
    blob_comp = np.ones(ncomp + 1, dtype=bool)
    blob_comp[0] = False
    for k in set(br_comp):
        mine = [br for br, c in zip(branches, br_comp, strict=True) if c == k]
        nodes = [c for c in range(ncl) if cl_comp[c] == k and cdeg[c] >= 3]
        if len(mine) == 1 and not nodes:
            br = mine[0]
            thick = 2 * float(np.median(path_radius(br.path)))
            if br.length < max(min_length_vox, BLOB_ASPECT * thick):
                continue
        blob_comp[k] = False

    # seeds: label volume of skeleton voxels, members first then nodes
    specs: list[dict] = []
    seeds = np.zeros(shape, dtype=np.int64)
    node_of: dict[int, int] = {}
    for c in range(ncl):
        if blob_comp[cl_comp[c]] or cdeg[c] == 0:
            continue
        node_of[c] = len(specs)
        specs.append({"kind": "node", "cluster": c})
        vox = np.flatnonzero(junc & (cl == c))
        seeds[tuple(ijk[vox].T)] = len(specs)
    for br, k in zip(branches, br_comp, strict=True):
        if blob_comp[k]:
            continue
        specs.append({"kind": "member", "branch": br})
        own = br.vox
        near = np.full(len(own), -1, dtype=np.int64)
        for e in br.ends:
            if e >= 0 and e in node_of:
                d = np.linalg.norm(pos[own] - centre[e], axis=1)
                near[(near < 0) & (d <= radius[e] + 0.5)] = e
        if (near >= 0).all():
            near[:] = -1
        seeds[tuple(ijk[own[near < 0]].T)] = len(specs)
        for e in np.unique(near[near >= 0]):
            seeds[tuple(ijk[own[near == e]].T)] = node_of[int(e)] + 1

    labels = np.zeros(shape, dtype=np.int64)
    for k in range(1, ncomp + 1):
        if blob_comp[k]:
            specs.append({"kind": "blob"})
            labels[comp == k] = len(specs)
    slices = ndimage.find_objects(comp)
    for k in range(1, ncomp + 1):
        if blob_comp[k]:
            continue
        sl = slices[k - 1]
        inside = comp[sl] == k
        s = np.where(inside, seeds[sl], 0)
        _, ind = ndimage.distance_transform_edt(s == 0, return_indices=True)
        lab = s[tuple(ind)]
        labels[sl][inside] = lab[inside]

    # region geometry
    flat = labels.ravel()
    order = np.argsort(flat, kind="stable")
    bounds = np.searchsorted(flat[order], np.arange(len(specs) + 2))
    regions: list[dict] = []
    for i, spec in enumerate(specs):
        vox = np.sort(order[bounds[i + 1] : bounds[i + 2]])
        if len(vox) == 0:
            continue
        cells = np.stack(np.unravel_index(vox, shape), axis=1)
        cen = origin + h * (cells.mean(axis=0) + 0.5)
        if spec["kind"] == "member":
            br: _Branch = spec["branch"]
            p = pos[br.path]
            keep = np.ones(len(br.path), dtype=bool)
            for e in br.ends:
                if e >= 0:
                    keep &= np.linalg.norm(p - centre[e], axis=1) > radius[e]
            rad = path_radius(br.path)
            free = [br.points[j] for j, e in ((0, br.ends[0]), (-1, br.ends[1])) if e < 0]
            if free and not br.closed:
                r_med = float(np.median(rad))
                for tip in free:
                    keep &= np.linalg.norm(p - tip, axis=1) > r_med + 0.5
            rr = rad[keep] if keep.any() else rad
            poly = origin + h * br.points
            if tuple(np.round(poly[0], 9)) > tuple(np.round(poly[-1], 9)):
                poly = poly[::-1].copy()
            length = br.length * h
            t_mean, t_min = 2 * float(rr.mean()) * h, 2 * float(rr.min()) * h
        elif spec["kind"] == "node":
            c = spec["cluster"]
            poly = (origin + h * centre[c]).reshape(1, 3)
            length = 0.0
            t_mean = t_min = 2 * float(radius_of(np.array([radius[c]]))[0]) * h
        else:
            poly = np.zeros((0, 3))
            length = 0.0
            t_mean = t_min = 2 * float(radius_of(np.array([dt.ravel()[vox].max()]))[0]) * h
        regions.append(
            {
                "kind": spec["kind"],
                "label": i + 1,
                "voxels": vox,
                "polyline": poly,
                "length": length,
                "thickness_mean": t_mean,
                "thickness_min": t_min,
                "centroid": cen,
                "volume": len(vox) * h**3,
            }
        )

    regions.sort(key=lambda r: (-round(r["length"], 9), *np.round(r["centroid"], 9).tolist()))
    new_id = np.zeros(len(specs) + 1, dtype=np.int64)
    for rid, r in enumerate(regions, start=1):
        new_id[r["label"]] = rid
    ids = new_id[labels]
    nbrs: dict[int, set[int]] = {rid: set() for rid in range(1, len(regions) + 1)}
    pad = np.pad(ids, 1)
    core = pad[1:-1, 1:-1, 1:-1]
    for o in _HALF:
        sh = pad[
            1 + o[0] : pad.shape[0] - 1 + o[0],
            1 + o[1] : pad.shape[1] - 1 + o[1],
            1 + o[2] : pad.shape[2] - 1 + o[2],
        ]
        hit = (core > 0) & (sh > 0) & (core != sh)
        if hit.any():
            for a, b in np.unique(np.stack([core[hit], sh[hit]], axis=1), axis=0):
                nbrs[int(a)].add(int(b))
                nbrs[int(b)].add(int(a))
    return [
        Region(
            id=rid,
            kind=r["kind"],
            voxels=r["voxels"],
            polyline=r["polyline"],
            length=float(r["length"]),
            thickness_mean=float(r["thickness_mean"]),
            thickness_min=float(r["thickness_min"]),
            centroid=r["centroid"],
            volume=float(r["volume"]),
            shape=shape,
            neighbors=tuple(sorted(nbrs[rid])),
        )
        for rid, r in enumerate(regions, start=1)
    ]


def region_keep_in(
    regions: list[Region],
    region_id: int,
    extra: float = 0,
    active: np.ndarray | None = None,
) -> np.ndarray:
    """Boolean (nx, ny, nz) mask of region `region_id` grown by `extra` voxels (Euclidean),
    optionally clipped to `active`: lock / thicken a member as passive solid."""
    reg = next((r for r in regions if r.id == region_id), None)
    if reg is None:
        raise KeyError(f"no region R{region_id}")
    mask = np.zeros(reg.shape, dtype=bool)
    mask.ravel()[reg.voxels] = True
    if extra > 0:
        mask = ndimage.distance_transform_edt(~mask) <= float(extra)
    if active is not None:
        mask &= np.asarray(active, dtype=bool).reshape(reg.shape)
    return mask


def region_summary(regions: list[Region]) -> list[dict]:
    """JSON-ready rows for the agent / viewer."""
    return [
        {
            "id": r.id,
            "ref": f"R{r.id}",
            "kind": r.kind,
            "length": r.length,
            "thickness_mean": r.thickness_mean,
            "thickness_min": r.thickness_min,
            "volume": r.volume,
            "centroid": [float(x) for x in r.centroid],
            "n_voxels": len(r.voxels),
            "neighbors": list(r.neighbors),
        }
        for r in regions
    ]
