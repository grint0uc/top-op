"""Result regions: numbered R# members, nodes, plates and blobs of an optimized density field.

The solid (rho >= threshold, inside `active`) minus the keep-in cells (passive solid, which are
B# bodies, not regions) is split in two: plates, where the neighbourhood is flat (local second
moments, grouped by agreeing normals; walls of shells and box beams), and bars, the rest. The
bars are thinned to a curve skeleton, split at junction clusters into branches (members) and
clusters (nodes); spurs and links shorter than about twice their thickness go into their nodes
(a branch that ends on a keep-in is held by it and stays a member), and two branches through a
former junction merge when they run on within KINK_ANGLE. Every solid
voxel goes to its nearest seed (skeleton branch / node, plate core) of the same connected
component, so the regions partition the free solid exactly. Components without a real branch
(compact lumps) are single blobs. A mirror-symmetric solid gets mirror-symmetric regions (on an
odd-width centre slice, a cell two twins share can only go to one of them unless a region that
is its own mirror image borders it); mirror twins report identical numbers. Plate normals point
away from the solid's centre.
Lengths/thicknesses are in world units (h per voxel); thickness = 2 x (distance transform - h/2)
along the member's skeleton / across the wall (+h on even sections); thickness_p10 is the 10th
percentile (one pinched voxel sets thickness_min, not p10).
"""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass
from typing import Literal

import numpy as np
from scipy import ndimage, sparse
from scipy.sparse import csgraph

RegionKind = Literal["member", "node", "plate", "blob"]

SPUR_FACTOR = 2.0  # spurs shorter than this x junction radius are pruned
STUB_FACTOR = 2.0  # spurs / links shorter than this x their own thickness go into their nodes
KINK_ANGLE = 25.0  # two branches through a junction merge when within this of straight
BLOB_ASPECT = 1.5  # a lone branch shorter than this x its thickness is a blob
PLATE_FLAT = 0.15  # plate cores: smallest second moment below this x the middle one ...
PLATE_SPREAD = 0.3  # ... and the middle one above this x the largest
PLATE_WINDOW = 3.0  # flatness window half-width, x the median ridge depth (about 1.5 walls)
PLATE_ANGLE = 20.0  # neighbouring core voxels whose normals differ more belong to different plates
PLATE_MIN = 1.0  # a plate core has at least this x window-face area voxels
ANCHOR_SLACK = 2.0  # a skeleton tip within its section radius + this of a keep-in ends on it
SPECK_VOX = 32  # free solid bits smaller than this (voxels) that touch a keep-in join it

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


def mirror_axes(mask: np.ndarray) -> list[int]:
    """Axes along which the mask's bounding box content is exactly mirror-symmetric."""
    if not mask.any():
        return []
    sl = ndimage.find_objects(mask.astype(np.int8))[0]
    crop = mask[sl]
    return [a for a in range(3) if np.array_equal(crop, np.flip(crop, a))]


def _orbit_ok(img: np.ndarray, orbit: list[tuple[int, int, int]], weights: np.ndarray) -> bool:
    """Can the mirror images in `orbit` (some 26-adjacent) be removed one after another, each a
    simple point once the previous ones are gone?"""
    removed: list[tuple[int, int, int]] = []
    ok = True
    for p in orbit:
        nb = np.array([img[p[0] + o[0], p[1] + o[1], p[2] + o[2]] for o in _OFFSETS])
        if not _is_simple(int(nb.astype(np.int64) @ weights)):
            ok = False
            break
        img[p] = False
        removed.append(p)
    for p in removed:
        img[p] = True
    return ok


def _thin(mask: np.ndarray, hold: np.ndarray | None = None) -> np.ndarray:
    """Curve skeleton of a 3D boolean mask (end voxels are kept, so branches survive). A mask that
    is mirror-symmetric gets a mirror-symmetric skeleton: removals are decided on one half (one
    quadrant/octant for several mirror axes), with the opposite peel direction on the other side,
    and applied to every mirror image at once."""
    mask = np.asarray(mask, dtype=bool)
    out = np.zeros_like(mask)
    if not mask.any():
        return out
    sl = ndimage.find_objects(mask.astype(np.int8))[0]
    lo = np.array([s.start for s in sl])
    img = np.pad(mask[sl], 1)
    fix = None if hold is None else np.pad(hold[sl], 1)
    sym = mirror_axes(mask)
    if fix is not None:
        sym = [a for a in sym if np.array_equal(fix, np.flip(fix, a))]
    if sym:
        # an even-thickness strip lying on a mirror plane stays two voxels thick when thinned
        # symmetrically: the plain pass afterwards thins just those strips (to one side)
        _peel(img, lo % 2, sym, fix)
    _peel(img, lo % 2, [], fix)
    out[sl] = img[1:-1, 1:-1, 1:-1]
    return out


def _peel(
    img: np.ndarray, shift: np.ndarray, sym: list[int], fix: np.ndarray | None = None
) -> None:
    """Thin the padded image in place (see `_thin`); `shift` = parity offset of the crop; `fix`
    cells are never removed."""
    m = np.asarray(img.shape)
    weights = np.left_shift(np.int64(1), np.arange(26, dtype=np.int64))
    faces = [np.array(d) for d in ((-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0), (0, 0, -1))]
    faces.append(np.array((0, 0, 1)))
    subfields = list(itertools.product((0, 1), repeat=3))

    def orbit(ijk: np.ndarray) -> np.ndarray:
        pts = ijk
        for a in sym:
            pm = pts.copy()
            pm[:, a] = m[a] - 1 - pm[:, a]
            pts = np.concatenate([pts, pm])
        return pts

    canon = np.ones(img.shape, dtype=bool)
    for a in sym:
        idx = [slice(None)] * 3
        idx[a] = slice((m[a] + 1) // 2, None)  # keep i <= m-1-i
        canon[tuple(idx)] = False
    near_plane = [a for a in sym if m[a] % 2 == 0]  # mirror pairs that touch across the plane
    changed = True
    while changed:
        changed = False
        for d in faces:
            # border voxels in direction d, fixed for the whole direction pass so one pass
            # peels at most one layer (keeps the skeleton centred)
            border = np.argwhere(img & canon if fix is None else img & canon & ~fix)
            border = border[~img[tuple((border + d).T)]]
            # end voxels are judged on the image at the start of the pass: a voxel that only
            # becomes an end because its subfield neighbours were just peeled is a comb tooth
            # (counted on the folded image when symmetric: a strip lying on a mirror plane is
            # two voxels thick but morally one, so its tips must count as ends)
            start = np.zeros(len(border), dtype=np.int64)
            for o in _OFFSETS:
                q = tuple((border + o).T)
                start += img[q] & canon[q]
            border = border[start > 1]
            parity = (border + shift) % 2
            for sf in subfields:
                ijk = border[np.all(parity == sf, axis=1)]
                ijk = ijk[img[tuple(ijk.T)]]
                if len(ijk) == 0:
                    continue
                nb = np.stack([img[tuple((ijk + o).T)] for o in _OFFSETS], axis=1)
                pat = nb.astype(np.int64) @ weights
                uniq, inv = np.unique(pat, return_inverse=True)
                simple = np.array([_is_simple(int(p)) for p in uniq], dtype=bool)[inv]
                for k in np.flatnonzero(simple):
                    if any(ijk[k, a] == m[a] // 2 - 1 for a in near_plane):
                        pts = np.unique(orbit(ijk[k : k + 1]), axis=0)
                        simple[k] = _orbit_ok(img, [tuple(p) for p in pts.tolist()], weights)
                if simple.any():
                    img[tuple(orbit(ijk[simple]).T)] = False
                    changed = True


@dataclass(frozen=True, eq=False)
class Region:
    id: int  # 1-based R# number
    kind: RegionKind
    voxels: np.ndarray  # flat C-order element ids, sorted
    polyline: np.ndarray  # (k, 3) world; member: skeleton branch, node: (1, 3) centre,
    # plate: (5, 3) closed outline of its in-plane extent, blob: (0, 3)
    length: float  # world units (member: along the branch, plate: in-plane extent; else 0)
    thickness_mean: float  # world units (plate: wall thickness)
    thickness_min: float
    centroid: np.ndarray  # (3,) world
    volume: float  # world units^3
    shape: tuple[int, int, int]  # element grid the voxel ids refer to
    neighbors: tuple[int, ...] = ()  # ids of touching regions (26-adjacency)
    thickness_p10: float = 0.0  # 10th percentile along the member / over the wall: robust minimum
    width: float = 0.0  # plate: extent across `length` in its plane
    normal: np.ndarray | None = None  # plate: unit normal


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


def _end_direction(points: np.ndarray, reach: float) -> np.ndarray:
    """Unit direction from points[0] to the first point at least `reach` away (or the last)."""
    d = points - points[0]
    dist = np.linalg.norm(d, axis=1)
    far = np.flatnonzero(dist >= reach)
    k = int(far[0]) if len(far) else len(points) - 1
    return d[k] / dist[k] if dist[k] > 1e-9 else np.zeros(3)


def _simplify(
    A: sparse.csr_matrix,
    pos: np.ndarray,
    dt_sk: np.ndarray,
    mask: np.ndarray,
    min_length_vox: float,
    dt_free: np.ndarray | None = None,
    keep_near: np.ndarray | None = None,
    anchored: np.ndarray | None = None,
):
    """Prune / merge / contract the skeleton graph. `dt_free`: per-vertex depth in the free
    solid (stub thickness; the void-based `dt_sk` is inflated next to a keep-in). A branch
    whose free end is held by a keep-in (tip vertex `anchored`: a keep-in within its section
    radius + ANCHOR_SLACK, or its tangent runs out of the solid into `keep_near`, the cells at
    or next to a keep-in) is a member ending on a boss, never a spur."""
    n = A.shape[0]
    dt_stub = dt_sk if dt_free is None else dt_free
    shape = np.asarray(mask.shape)

    def thick(br: _Branch) -> float:
        return 2 * float(np.median(dt_stub[br.path])) if br.path else 0.0

    def held(br: _Branch) -> bool:
        if anchored is not None and br.path and anchored[br.path[0 if br.ends[0] < 0 else -1]]:
            return True
        if keep_near is None or len(br.points) < 2:
            return False
        pts = br.points if br.ends[0] < 0 else br.points[::-1]
        d = pts[0] - pts[min(3, len(pts) - 1)]
        nd = float(np.linalg.norm(d))
        if nd < 1e-9:
            return False
        cell = np.floor(pts[0] + 0.75 * d / nd).astype(np.int64)
        return bool(np.all((cell >= 0) & (cell < shape)) and keep_near[tuple(cell)])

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
                limit = max(min_length_vox, SPUR_FACTOR * radius[c], STUB_FACTOR * thick(br))
                if cdeg[c] >= 3 and br.length < limit and not held(br):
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
        # 2) dissolve clusters that join fewer than three branch ends, unless the two branches
        # meet at an angle (a kink stays a node between two members)
        for c in np.flatnonzero((cdeg >= 1) & (cdeg <= 2)):
            if cdeg[c] == 2 and not forced[junc & (cl == c)].any():
                dirs = [
                    _end_direction(br.points if j == 0 else br.points[::-1], 2 * radius[c] + 2)
                    for br in branches
                    for j, e in enumerate(br.ends)
                    if e == c
                ]
                if float(dirs[0] @ dirs[1]) > -np.cos(np.radians(KINK_ANGLE)):
                    continue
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
                max(radius[a], radius[b], min_length_vox, STUB_FACTOR * thick(br))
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


def _keep_in(solid: np.ndarray, forced: np.ndarray) -> np.ndarray:
    """Cells that belong to the keep-in bodies (passive solid), not to any R#: the forced cells
    plus the specks of free solid that only cling to them."""
    keep = solid & forced
    if not keep.any():
        return keep
    free = solid & ~keep
    comp, n = ndimage.label(free, structure=np.ones((3, 3, 3), dtype=bool))
    if n == 0:
        return keep
    vol = np.bincount(comp.ravel(), minlength=n + 1)
    near = ndimage.binary_dilation(keep, structure=np.ones((3, 3, 3), dtype=bool))
    touch = np.zeros(n + 1, dtype=bool)
    touch[np.unique(comp[near & free])] = True
    speck = touch & (vol < SPECK_VOX)
    speck[0] = False
    return keep | speck[comp]


def keep_in_cells(
    rho: np.ndarray,
    active: np.ndarray | None = None,
    passive: np.ndarray | None = None,
    threshold: float = 0.5,
) -> np.ndarray:
    """Boolean mask of the solid cells that belong to keep-in bodies, not to any R# (what
    `segment_regions(..., passive=...)` leaves out)."""
    rho = np.asarray(rho, dtype=np.float64)
    solid = rho >= threshold
    if active is not None:
        solid &= np.asarray(active, dtype=bool).reshape(rho.shape)
    if passive is None:
        return np.zeros(rho.shape, dtype=bool)
    return _keep_in(solid, np.asarray(passive).reshape(rho.shape) == 1)


def _orientation_classes(normal: np.ndarray, min_count: float, sym: list[int]) -> np.ndarray:
    """Class per normal (sign ignored): one class when they all lie within PLATE_ANGLE of their
    mean, else the dominant directions picked greedily, each normal in its nearest. A pick brings
    its mirror images (`sym` axes) along, so mirrored plates get mirrored classes."""
    _, vec = np.linalg.eigh(normal.T @ normal)
    if np.abs(normal @ vec[:, -1]).min() >= np.cos(np.radians(PLATE_ANGLE)):
        return np.zeros(len(normal), dtype=np.int64)
    # candidates: the normals themselves, rounded (a mirror-closed set for mirrored input)
    dirs = np.unique(np.round(normal * 20), axis=0)
    dirs = dirs[np.linalg.norm(dirs, axis=1) > 0]
    dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
    dots = np.abs(normal @ dirs.T)
    close = dots > np.cos(np.radians(PLATE_ANGLE / 2))
    left = np.ones(len(normal), dtype=bool)
    peaks: list[np.ndarray] = []
    while len(peaks) < 26:
        score = close[left].sum(axis=0)
        best = int(np.argmax(score))
        if score[best] < min_count:
            break
        orbit = [dirs[best]]
        for a in sym:
            flip = np.where(np.arange(3) == a, -1.0, 1.0)
            for i, d in enumerate(list(orbit)):
                if abs(float(d @ (d * flip))) < np.cos(np.radians(PLATE_ANGLE / 2)):
                    orbit.append(d * flip)
                    continue
                # (nearly) its own mirror image: make it exactly so (in the plane / on the axis)
                e = d * (np.arange(3) != a) if abs(d[a]) < 0.5 else d * (np.arange(3) == a)
                orbit[i] = e / np.linalg.norm(e)
        for d in orbit:
            if all(abs(float(d @ q)) < 1 - 1e-9 for q in peaks):
                peaks.append(d)
            left &= np.abs(normal @ d) <= np.cos(np.radians(PLATE_ANGLE))
    if len(peaks) <= 1:
        return np.zeros(len(normal), dtype=np.int64)
    return np.argmax(np.abs(normal @ np.array(peaks).T), axis=1)


def _find_plates(mask: np.ndarray, dt: np.ndarray) -> tuple[np.ndarray, int]:
    """Plate cores of a solid: voxels whose neighbourhood (a cube of half-width r, about 1.5 x the
    typical wall) is flat, with one small and two large second moments, grouped into connected
    patches whose normals agree. Returns (plate label volume, 0 = none; r)."""
    out = np.zeros(mask.shape, dtype=np.int64)
    ridge = mask & (dt >= ndimage.maximum_filter(np.where(mask, dt, 0), 3) - 1e-9)
    if not ridge.any():
        return out, 0
    r = int(np.clip(round(PLATE_WINDOW * float(np.median(dt[ridge]))), 3, 6))
    w = 2 * r + 1
    sl = ndimage.find_objects(mask.astype(np.int8))[0]
    sym = mirror_axes(mask)
    f = np.pad(mask[sl], r).astype(np.float64)
    inside = f > 0
    if inside.sum() < w * w:
        return out, r
    X = [np.arange(n, dtype=np.float64) - n / 2 for n in f.shape]
    X = [x.reshape([-1 if i == a else 1 for i in range(3)]) for a, x in enumerate(X)]
    n = ndimage.uniform_filter(f, w, mode="constant")[inside]
    first = [ndimage.uniform_filter(f * x, w, mode="constant")[inside] / n for x in X]
    cov = np.empty((len(n), 3, 3))
    for i in range(3):
        for j in range(i, 3):
            m2 = ndimage.uniform_filter(f * X[i] * X[j], w, mode="constant")[inside] / n
            cov[:, i, j] = cov[:, j, i] = m2 - first[i] * first[j]
    ev, evec = np.linalg.eigh(cov)
    flat = (ev[:, 0] < PLATE_FLAT * ev[:, 1]) & (ev[:, 1] > PLATE_SPREAD * ev[:, 2])
    cells = np.argwhere(inside)[flat]
    if len(cells) < w * w:
        return out, r
    normal = evec[flat, :, 0]
    index = np.full(np.asarray(f.shape) + 2, -1, dtype=np.int64)
    index[tuple((cells + 1).T)] = np.arange(len(cells))
    rows, cols = [], []
    cos_max = np.cos(np.radians(PLATE_ANGLE))
    for o in _HALF:
        nb = index[tuple((cells + 1 + o).T)]
        a = np.flatnonzero(nb >= 0)
        b = nb[a]
        agree = np.abs((normal[a] * normal[b]).sum(axis=1)) > cos_max
        rows.append(a[agree])
        cols.append(b[agree])
    rr, cc = np.concatenate(rows), np.concatenate(cols)

    def components(rr: np.ndarray, cc: np.ndarray) -> np.ndarray:
        graph = sparse.coo_matrix((np.ones(len(rr)), (rr, cc)), shape=(len(cells), len(cells)))
        return csgraph.connected_components(graph, directed=False)[1]

    def normal_of(k: int) -> np.ndarray:
        nk = normal[lab == k]
        return np.linalg.eigh(nk.T @ nk)[1][:, -1]

    # agreeing neighbours chain round a rounded corner: split patches that are not planar by
    # their dominant normal directions and connect again within each direction
    lab = components(rr, cc)
    klass = lab.copy()
    for k in np.flatnonzero(np.bincount(lab) >= PLATE_MIN * w * w):
        sel = np.flatnonzero(lab == k)
        klass[sel] = (
            len(lab) + _orientation_classes(normal[sel], PLATE_MIN * w * w, sym) * len(lab) + k
        )
    same = klass[rr] == klass[cc]
    lab = components(rr[same], cc[same])
    size = np.bincount(lab)
    big = np.flatnonzero(size >= PLATE_MIN * w * w)
    # a flat strip narrower than the window is a flat bar, not a plate, unless it is part of
    # a shell: next to a wide plate (or to a strip that is)
    narrow = {int(k) for k in big if _outline(cells[lab == k], normal_of(k))[0][1] < w}
    kept = [int(k) for k in big if int(k) not in narrow]
    while narrow and kept:
        near = np.zeros(f.shape, dtype=bool)
        near[tuple(cells[np.isin(lab, kept)].T)] = True
        near = ndimage.distance_transform_edt(~near) <= w
        grow = [k for k in sorted(narrow) if near[tuple(cells[lab == k].T)].any()]
        if not grow:
            break
        kept += grow
        narrow -= set(grow)
    big = np.array(sorted(kept), dtype=np.int64)
    # number plates by their first cell (C order) so the result does not depend on scipy
    first_cell = np.full(len(size), len(cells))
    np.minimum.at(first_cell, lab, np.arange(len(cells)))
    big = big[np.argsort(first_cell[big])]
    new = np.zeros(len(size), dtype=np.int64)
    new[big] = np.arange(1, len(big) + 1)
    crop = np.zeros(f.shape, dtype=np.int64)
    crop[tuple(cells.T)] = new[lab]
    out[sl] = crop[r:-r, r:-r, r:-r]
    return out, r


def _symmetrize(labels: np.ndarray, mask: np.ndarray) -> list[tuple[int, int]]:
    """Make a partition of a mirror-symmetric mask mirror-symmetric in place: regions that map
    onto each other (or onto themselves, on the plane) get the far half copied from the near
    half. Fixes the voxel ties the nearest-seed assignment breaks one way on each side. Returns
    the (label, mirror twin label) pairs of distinct regions."""
    axes = mirror_axes(mask)
    pairs: set[tuple[int, int]] = set()
    for _round in range(4):  # a pass along one axis can break the symmetry along another
        before = labels.copy() if len(axes) > 1 else None
        pairs = set()
        for a in axes:
            sl = ndimage.find_objects(mask.astype(np.int8))[0]
            lab = labels[sl]  # a view: written below
            flip = np.flip(lab, a).copy()
            inside = mask[sl]
            n = int(labels.max()) + 1
            counts = np.bincount(lab[inside] * n + flip[inside], minlength=n * n).reshape(n, n)
            # twin = the region its mirror image overlaps most; ties go to one whose own twin
            # it is, then to itself
            own = np.arange(n)
            mutual = counts.T == counts.max(axis=1)[None, :]  # [i, j]: i is j's best
            twin = np.argmax(4 * counts + 2 * mutual + np.eye(n, dtype=np.int64), axis=1)
            paired = twin[twin] == own
            m = lab.shape[a]
            far = np.zeros(lab.shape, dtype=bool)
            idx = [slice(None)] * 3
            idx[a] = slice((m + 1) // 2, None)
            far[tuple(idx)] = True
            far &= inside
            # an unpaired region that crosses the plane (its mirror image lies in another region)
            # is made its own mirror image
            idx[a] = slice((m - 1) // 2, m // 2 + 1)
            crosses = np.zeros(n, dtype=bool)
            crosses[np.unique(lab[tuple(idx)])] = True
            crosses[0] = False
            src = flip[far]
            lab[far] = np.where(paired[src], twin[src], np.where(crosses[src], src, lab[far]))
            if m % 2:
                # a cell on an odd centre slice is its own mirror image: one held by one twin of a
                # pair goes to a neighbouring region that is its own mirror image, if there is one
                idx[a] = slice(m // 2, m // 2 + 1)
                mid = lab[tuple(idx)]  # a view
                selfish = paired & (twin == own)
                selfish[0] = False
                for _step in range(mid.size):
                    odd = (mid > 0) & paired[mid] & (twin[mid] != mid) & inside[tuple(idx)]
                    host = np.where(selfish[mid], mid, 0)
                    if not odd.any() or not host.any():
                        break
                    d, ind = ndimage.distance_transform_edt(host == 0, return_indices=True)
                    grab = odd & (d < 1.5)
                    if not grab.any():
                        break
                    mid[grab] = host[tuple(ind)][grab]
            pairs |= {(i, int(twin[i])) for i in range(1, n) if paired[i] and twin[i] > i}
        if before is None or np.array_equal(before, labels):
            break
    return sorted(pairs)


def _plate_geometry(cells: np.ndarray, core: np.ndarray, dt: np.ndarray, feat: np.ndarray):
    """(unit normal, extents (length, width), 4 in-plane corners, wall radii) of a plate in voxel
    space: normal from its flat core, wall thickness at the core cells that are deepest across
    the wall."""
    normal = _plate_normal(core)
    extent, corners = _outline(cells, normal)
    step = np.round(normal / np.abs(normal).max()).astype(np.int64)
    shape = np.asarray(dt.shape)

    def depth(q: np.ndarray) -> np.ndarray:
        ok = np.all((q >= 0) & (q < shape), axis=1)
        d = np.zeros(len(q))
        d[ok] = dt[tuple(q[ok].T)]
        return d

    base = dt[tuple(core.T)]
    medial = core[(base >= depth(core + step) - 1e-9) & (base >= depth(core - step) - 1e-9)]
    if not len(medial):
        medial = core
    rad = _path_radius(medial, dt, feat)
    return normal, extent, corners, rad


def _plate_normal(cells: np.ndarray) -> np.ndarray:
    c = cells - cells.mean(axis=0)
    return np.linalg.eigh(c.T @ c)[1][:, 0] if len(cells) > 3 else np.array([0.0, 0.0, 1.0])


def _outward(normal: np.ndarray, offset: np.ndarray) -> np.ndarray:
    """The unit normal pointing away from the solid's centre (`offset` = plate centre - solid
    centre, voxels); for a plate within half a voxel of the centre, its largest component
    positive. Float noise below 1e-6 is snapped to 0."""
    n = np.where(np.abs(normal) < 1e-6, 0.0, normal)
    n = n / np.linalg.norm(n)
    side = float(n @ offset)
    if abs(side) < 0.5:
        side = float(n[np.argmax(np.abs(n))])
    return (-n if side < 0 else n) + 0.0  # + 0.0: no -0.0


def _outline(cells: np.ndarray, normal: np.ndarray) -> tuple[tuple[float, float], np.ndarray]:
    """In-plane (length, width) of voxel cells around their principal in-plane axes, and the
    four corners of that rectangle (voxel space)."""
    c = cells + 0.5
    mean = c.mean(axis=0)
    u = np.cross(normal, np.eye(3)[np.argmin(np.abs(normal))])
    u /= np.linalg.norm(u)
    v = np.cross(normal, u)
    uv = (c - mean) @ np.stack([u, v], axis=1)
    _, pv = np.linalg.eigh(uv.T @ uv)
    major, minor = pv[:, 1], pv[:, 0]
    pu, pm = uv @ major, uv @ minor
    a0, a1, b0, b1 = pu.min() - 0.5, pu.max() + 0.5, pm.min() - 0.5, pm.max() + 0.5
    e1, e2 = major[0] * u + major[1] * v, minor[0] * u + minor[1] * v
    corners = np.array(
        [mean + a * e1 + b * e2 for a, b in ((a0, b0), (a1, b0), (a1, b1), (a0, b1))]
    )
    return (a1 - a0, b1 - b0), corners


def _twin_numbers(regions: list[dict], twins: list[tuple[int, int]]) -> None:
    """Mirror twins are the same shape: report the same numbers (the skeleton paths of two can
    differ by a voxel where they meet the mirror plane). Twins of twins (two or three mirror
    planes) form one group, which takes the numbers of its lowest label."""
    by_label = {r["label"]: r for r in regions}
    root = {lab: lab for lab in by_label}

    def find(x: int) -> int:
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x

    for a, b in twins:
        if a in by_label and b in by_label and by_label[a]["kind"] == by_label[b]["kind"]:
            ra, rb = find(a), find(b)
            root[max(ra, rb)] = min(ra, rb)
    for lab, r in by_label.items():
        rep = by_label[find(lab)]
        if rep is not r:
            for key in ("length", "thickness_mean", "thickness_min", "thickness_p10", "width"):
                if key in rep:
                    r[key] = rep[key]


def _reach_keep_ins(
    skel: np.ndarray,
    bars: np.ndarray,
    bcomp: np.ndarray,
    keep: np.ndarray,
    near_keep: np.ndarray,
    anchored: np.ndarray,
    struct: np.ndarray,
) -> np.ndarray:
    """The skeleton of a free component must end on every keep-in body it is joined to (a short
    fat arm between a hub and a boss thins away otherwise). A component whose skeleton misses
    one is thinned again together with the keep-ins, each held at its core, and cut there."""
    kl, nk = ndimage.label(keep, structure=struct)
    touch = ndimage.binary_dilation(keep, structure=struct) & bars
    joined = set(zip(bcomp[touch].tolist(), kl[tuple(near_keep[:, touch])].tolist(), strict=True))
    deg = ndimage.convolve(skel.astype(np.int8), struct.astype(np.int8), mode="constant")
    tips = skel & (deg <= 2) & anchored  # skeleton ends (deg counts the voxel itself)
    reached = set(zip(bcomp[tips].tolist(), kl[tuple(near_keep[:, tips])].tolist(), strict=True))
    redo = sorted({k for k, _ in joined - reached})
    if not redo:
        return skel
    kd = ndimage.distance_transform_edt(keep)
    core = keep & (kd == ndimage.maximum(kd, kl, np.arange(1, nk + 1))[kl - 1])
    again = _thin(bars | keep, core) & bars
    swap = np.isin(bcomp, redo)
    return np.where(swap, again, skel)


def segment_regions(
    rho: np.ndarray,
    active: np.ndarray | None = None,
    h: float = 1.0,
    origin=(0.0, 0.0, 0.0),
    threshold: float = 0.5,
    min_length_vox: float = 3,
    passive: np.ndarray | None = None,
    plates: bool = True,
) -> list[Region]:
    """Partition the solid of `rho` into numbered members / nodes / plates / blobs (see module
    doc). `passive` (int8, 1 = keep-in): keep-in cells are not part of any region."""
    rho = np.asarray(rho, dtype=np.float64)
    if rho.ndim != 3:
        raise ValueError("rho must be a 3D (nx, ny, nz) array")
    shape = (int(rho.shape[0]), int(rho.shape[1]), int(rho.shape[2]))
    origin = np.asarray(origin, dtype=np.float64).reshape(3)
    h = float(h)
    solid = rho >= threshold
    if active is not None:
        solid &= np.asarray(active, dtype=bool).reshape(shape)
    mask = solid.copy()
    if passive is not None:
        mask &= ~_keep_in(solid, np.asarray(passive).reshape(shape) == 1)
    if not mask.any():
        return []
    struct = np.ones((3, 3, 3), dtype=bool)
    comp, ncomp = ndimage.label(mask, structure=struct)
    # thickness is measured to the void: keep-in cells count as material
    dt, feat = ndimage.distance_transform_edt(np.pad(solid, 1), return_indices=True)
    dt = dt[1:-1, 1:-1, 1:-1]
    feat = feat[:, 1:-1, 1:-1, 1:-1] - 1

    # plates take their cores and everything within r of them; the rest is skeletonized
    plate_lab, reach = _find_plates(mask, dt) if plates else (np.zeros(shape, np.int64), 0)
    nplate = int(plate_lab.max())
    bars = mask
    if nplate:
        bars = mask & (ndimage.distance_transform_edt(plate_lab == 0) > reach)
    bcomp, nbar = ndimage.label(bars, structure=struct)

    keep = solid & ~mask
    skel = _thin(bars)
    dt_free = keep_near = anchored_cell = None
    if keep.any():
        dt_free = ndimage.distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1, 1:-1]
        dk, near_keep = ndimage.distance_transform_edt(~keep, return_indices=True)
        anchored_cell = dk <= dt_free + ANCHOR_SLACK
        keep_near = ndimage.binary_dilation(keep, structure=struct)
        skel = _reach_keep_ins(skel, bars, bcomp, keep, near_keep, anchored_cell, struct)
    ijk, A = _graph(skel)
    pos = ijk + 0.5
    dt_sk = dt[tuple(ijk.T)] if len(ijk) else np.zeros(0)

    if len(ijk):
        sk = tuple(ijk.T)
        junc, cl, centre, radius, branches = _simplify(
            A,
            pos,
            dt_sk,
            bars,
            min_length_vox,
            None if dt_free is None else dt_free[sk],
            keep_near,
            None if anchored_cell is None else anchored_cell[sk],
        )
    else:
        junc, cl = np.zeros(0, dtype=bool), np.zeros(0, dtype=np.int64)
        centre, radius, branches = np.zeros((0, 3)), np.zeros(0), []
    sk_comp = bcomp[tuple(ijk.T)] if len(ijk) else np.zeros(0, dtype=np.int64)
    ncl = len(radius)
    cdeg = _cluster_degree(branches, ncl)

    def radius_of(dts: np.ndarray) -> np.ndarray:
        return np.maximum(dts - 0.5, 0.5)

    def path_radius(path: list[int]) -> np.ndarray:
        return _path_radius(ijk[path], dt, feat)

    # per bar-component decision: blob, or members + nodes
    br_comp = [int(sk_comp[br.vox[0]]) for br in branches]
    cl_comp = np.zeros(ncl, dtype=np.int64)
    if ncl:
        sel = np.flatnonzero(junc)
        cl_comp[cl[sel]] = sk_comp[sel]
    blob_comp = np.ones(nbar + 1, dtype=bool)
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
    # a bar that runs along the seam of two plates (the corner of a box beam) is part of them
    if nplate:
        for k, sl in enumerate(ndimage.find_objects(bcomp), start=1):
            if blob_comp[k] or sl is None:
                continue
            pad = int(2 * reach) + 2
            box = tuple(
                slice(max(s.start - pad, 0), min(s.stop + pad, n))
                for s, n in zip(sl, shape, strict=True)
            )
            own = bcomp[box] == k
            near = 0
            for p in np.unique(plate_lab[box]):
                if (
                    p
                    and (
                        ndimage.distance_transform_edt(plate_lab[box] != p)[own] <= 2 * reach
                    ).mean()
                    > 0.8
                ):
                    near += 1
            if near >= 2:
                blob_comp[k] = True

    # seeds: label volume of skeleton voxels / plate cores, nodes first then members, plates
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
    for p in range(1, nplate + 1):
        specs.append({"kind": "plate", "core": np.argwhere(plate_lab == p)})
        seeds[plate_lab == p] = len(specs)
    # a bar bit too small for a member: its own blob, or part of the plate it hangs on
    plate_zone = ndimage.binary_dilation(mask & ~bars, structure=struct) if nplate else None
    for k in range(1, nbar + 1):
        if not blob_comp[k]:
            continue
        if plate_zone is not None and plate_zone[bcomp == k].any():
            continue
        specs.append({"kind": "blob"})
        seeds[bcomp == k] = len(specs)

    labels = np.zeros(shape, dtype=np.int64)
    slices = ndimage.find_objects(comp)
    for k in range(1, ncomp + 1):
        sl = slices[k - 1]
        inside = comp[sl] == k
        s = np.where(inside, seeds[sl], 0)
        if not s.any():  # nothing to grow from: one blob
            specs.append({"kind": "blob"})
            s = np.where(inside, len(specs), 0)
        _, ind = ndimage.distance_transform_edt(s == 0, return_indices=True)
        lab = s[tuple(ind)]
        labels[sl][inside] = lab[inside]
    twins = _symmetrize(labels, mask)

    # region geometry
    mask_centre = np.argwhere(mask).mean(axis=0)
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
        extra: dict = {}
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
            t_p10 = 2 * float(np.percentile(rr, 10)) * h
        elif spec["kind"] == "node":
            c = spec["cluster"]
            poly = (origin + h * centre[c]).reshape(1, 3)
            length = 0.0
            t_mean = t_min = t_p10 = 2 * float(radius_of(np.array([radius[c]]))[0]) * h
        elif spec["kind"] == "plate":
            normal, (length, width), corners, rr = _plate_geometry(cells, spec["core"], dt, feat)
            normal = _outward(normal, cells.mean(axis=0) - mask_centre)
            poly = origin + h * np.concatenate([corners, corners[:1]])
            length *= h
            t_mean, t_min = 2 * float(rr.mean()) * h, 2 * float(rr.min()) * h
            t_p10 = 2 * float(np.percentile(rr, 10)) * h
            extra = {"width": width * h, "normal": normal}
        else:
            poly = np.zeros((0, 3))
            length = 0.0
            t_mean = t_min = t_p10 = 2 * float(radius_of(np.array([dt.ravel()[vox].max()]))[0]) * h
        regions.append(
            {
                "kind": spec["kind"],
                "label": i + 1,
                "voxels": vox,
                "polyline": poly,
                "length": length,
                "thickness_mean": t_mean,
                "thickness_min": t_min,
                "thickness_p10": t_p10,
                "centroid": cen,
                "volume": len(vox) * h**3,
                **extra,
            }
        )

    _twin_numbers(regions, twins)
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
            thickness_p10=float(r["thickness_p10"]),
            width=float(r.get("width", 0.0)),
            normal=r.get("normal"),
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
            "thickness_p10": r.thickness_p10,
            "volume": r.volume,
            "centroid": [float(x) for x in r.centroid],
            "n_voxels": len(r.voxels),
            "neighbors": list(r.neighbors),
            **(
                {"width": r.width, "normal": [float(x) for x in r.normal]}
                if r.kind == "plate" and r.normal is not None
                else {}
            ),
        }
        for r in regions
    ]
