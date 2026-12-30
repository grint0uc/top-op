"""Hex8 element, rigid body modes and the voxel-grid assembler (active elements only)."""

from __future__ import annotations

import functools
import itertools

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import reverse_cuthill_mckee

from topop.core.loads import load_nodal_forces
from topop.core.problem import HEX8_OFFSETS, Problem
from topop.core.solver import _BLAS

# natural coordinates (+-1) of the 8 nodes, HEX8_OFFSETS order
_SIGNS = (2 * HEX8_OFFSETS - 1).astype(np.float64)

# (8, 8) index of the node-pair offset HEX8_OFFSETS[b] - HEX8_OFFSETS[a] in the 27-neighbour
# stencil, lexicographic over (dx, dy, dz) in {-1,0,1}^3 (== increasing full node id offset)
_PAIR_OFFSET = (HEX8_OFFSETS[None, :, :] - HEX8_OFFSETS[:, None, :] + 1) @ np.array([9, 3, 1])


def elasticity_matrix(nu: float) -> np.ndarray:
    """Isotropic D for E=1, Voigt order (xx, yy, zz, xy, yz, zx), engineering shear."""
    lam = nu / ((1 + nu) * (1 - 2 * nu))
    mu = 1 / (2 * (1 + nu))
    D = np.zeros((6, 6))
    D[:3, :3] = lam
    D[[0, 1, 2], [0, 1, 2]] += 2 * mu
    D[[3, 4, 5], [3, 4, 5]] = mu
    return D


def hex8_strain_matrix(xi: np.ndarray) -> np.ndarray:
    """(6, 24) B at natural point `xi` for the unit cube (x = (xi + 1) / 2)."""
    f = 1 + _SIGNS * np.asarray(xi, dtype=np.float64)  # (8, 3)
    dN = np.empty((8, 3))
    dN[:, 0] = _SIGNS[:, 0] * f[:, 1] * f[:, 2]
    dN[:, 1] = _SIGNS[:, 1] * f[:, 0] * f[:, 2]
    dN[:, 2] = _SIGNS[:, 2] * f[:, 0] * f[:, 1]
    dN *= 2 / 8  # N = prod(1 + s xi) / 8, d/dx = 2 d/dxi
    B = np.zeros((6, 24))
    x, y, z = (slice(k, 24, 3) for k in range(3))
    B[0, x] = dN[:, 0]
    B[1, y] = dN[:, 1]
    B[2, z] = dN[:, 2]
    B[3, x], B[3, y] = dN[:, 1], dN[:, 0]
    B[4, y], B[4, z] = dN[:, 2], dN[:, 1]
    B[5, x], B[5, z] = dN[:, 2], dN[:, 0]
    return B


def jacobi_lmax_bound(nu: float) -> float:
    """lambda_max(diag(KE)^-1 KE) of one hex8. For K = sum_e E_e KE_e (any E_e >= 0, h, free-DOF
    submatrix) x^T K x <= this * x^T diag(K) x, so it bounds lambda_max(D^-1 K) from above:
    2.25 at nu 0, 5.32 at 0.3, 10.0 at 0.45 (attained by solid/void designs)."""
    KE = hex8_stiffness(nu)
    return float(np.linalg.eigvalsh(KE / np.sqrt(np.outer(np.diag(KE), np.diag(KE)))).max())


def hex8_stiffness(nu: float) -> np.ndarray:
    """(24, 24) stiffness of the unit cube for E=1; a cube of edge h has h * KE."""
    D = elasticity_matrix(nu)
    g = 1 / np.sqrt(3)
    KE = np.zeros((24, 24))
    for xi in itertools.product((-g, g), repeat=3):
        B = hex8_strain_matrix(np.array(xi))
        KE += B.T @ D @ B / 8  # weight 1, det J = 1/8
    return (KE + KE.T) / 2


# sigma_vm^2 = s^T VON_MISES_MATRIX s for Voigt stress s = (xx, yy, zz, xy, yz, zx)
VON_MISES_MATRIX = np.zeros((6, 6))
VON_MISES_MATRIX[:3, :3] = -0.5
VON_MISES_MATRIX[[0, 1, 2], [0, 1, 2]] = 1.0
VON_MISES_MATRIX[[3, 4, 5], [3, 4, 5]] = 3.0


def von_mises(sigma6: np.ndarray) -> np.ndarray:
    """Von Mises stress of Voigt stresses (..., 6) -> (...)."""
    s = np.asarray(sigma6, dtype=np.float64)
    xx, yy, zz, xy, yz, zx = (s[..., k] for k in range(6))
    v = xx * xx + yy * yy + zz * zz - xx * yy - yy * zz - zz * xx
    v += 3.0 * (xy * xy + yz * yz + zx * zx)
    return np.sqrt(np.maximum(v, 0.0))


def hex8_center_stress_matrix(nu: float, h: float = 1.0) -> np.ndarray:
    """(6, 24) D B at the element center (xi = 0) of a cube of edge h, for E=1."""
    return elasticity_matrix(nu) @ hex8_strain_matrix(np.zeros(3)) / h


def rigid_body_modes(coords: np.ndarray) -> np.ndarray:
    """(3n, 6): 3 translations and 3 rotations (about the centroid) for nodes at `coords`."""
    c = np.asarray(coords, dtype=np.float64)
    c = c - c.mean(axis=0)
    n = c.shape[0]
    B = np.zeros((n, 3, 6))
    B[:, [0, 1, 2], [0, 1, 2]] = 1.0
    x, y, z = c[:, 0], c[:, 1], c[:, 2]
    B[:, 0, 3], B[:, 1, 3] = -y, x  # about z
    B[:, 1, 4], B[:, 2, 4] = -z, y  # about x
    B[:, 0, 5], B[:, 2, 5] = z, -x  # about y
    return B.reshape(3 * n, 6)


MG_COARSE_DOFS = 1000  # geometric MG coarsens until a level has at most this many unknowns
LEVEL0_BOUND_MAX_NU = 0.35  # see Assembler.level0_lmax


def interpolation_1d(n: int) -> tuple[sp.csr_matrix, int]:
    """(n+1, nc+1) linear interpolation from coarse nodes (spacing 2h) to the n+1 fine nodes.

    Axes with a single cell are not coarsened (identity, nc = n).
    """
    if n < 2:
        return sp.identity(n + 1, format="csr"), n
    nc = (n + 1) // 2
    i = np.arange(n + 1)
    ev, od = i[i % 2 == 0], i[i % 2 == 1]
    rows = np.concatenate([ev, od, od])
    cols = np.concatenate([ev // 2, od // 2, od // 2 + 1])
    vals = np.concatenate([np.ones(ev.size), np.full(2 * od.size, 0.5)])
    return sp.csr_matrix((vals, (rows, cols)), shape=(n + 1, nc + 1)), nc


def _blas_pinned(fn):
    """Run an Assembler method with OpenBLAS pinned (`solver._BLAS`, re-entrant): its chunked
    (32k x 24) GEMMs wake a multithreaded pool for ~8 ms per call under load, vs ~0.7 ms pinned."""

    @functools.wraps(fn)
    def pinned(*args, **kwargs):
        with _BLAS:
            return fn(*args, **kwargs)

    return pinned


class Assembler:
    """Global stiffness on the compressed active node set, restricted to free DOFs.

    The CSR pattern of K_free and a sparse map P with K_free.data = P @ E_e are built once;
    `assemble` only refreshes the data array. The returned matrix object is reused.
    `symmetric_map` (default): P holds only the upper-triangle entries (300 of 576 per element)
    and the lower triangle is mirrored by a gather; False keeps the full map (reference/tests).
    """

    def __init__(self, problem: Problem, dtype=np.float64, *, symmetric_map: bool = True):
        grid = problem.grid
        self.problem = problem
        self.dtype = np.dtype(dtype)
        self.symmetric_map = bool(symmetric_map)
        self.h = float(grid.h)
        self.KE = hex8_stiffness(problem.material.nu)
        self.KE_h = self.h * self.KE
        # finest-level Chebyshev bound for the multigrid smoother instead of a Lanczos estimate,
        # up to nu LEVEL0_BOUND_MAX_NU: CG +1.3 % at nu 0.3, +3.5 % at 0.35 for 8 fewer SpMVs per
        # set-up; above, the bound is too loose (+4.3 % CG at 0.45, no net gain)
        nu = float(problem.material.nu)
        self.level0_lmax = jacobi_lmax_bound(nu) if nu <= LEVEL0_BOUND_MAX_NU else None
        self.E0 = float(problem.material.E)
        self.S0 = hex8_center_stress_matrix(problem.material.nu, self.h)  # E=1
        self._KS = np.hstack([self.KE_h, self.E0 * self.S0.T])  # energies and stress, one GEMM

        active = np.asarray(problem.active, dtype=bool)
        self.element_ids = np.flatnonzero(active.ravel())
        nel = self.element_ids.size
        ijk = np.stack(np.unravel_index(self.element_ids, grid.shape), axis=1)
        corners = ijk[:, None, :] + HEX8_OFFSETS[None, :, :]
        full_nodes = np.ravel_multi_index(tuple(np.moveaxis(corners, 2, 0)), grid.node_shape)

        used = np.zeros(grid.n_nodes, dtype=bool)
        used[full_nodes] = True
        self.node_ids = np.flatnonzero(used)  # compressed -> full, increasing
        n_nodes = self.node_ids.size
        self.node_map = np.full(grid.n_nodes, -1, dtype=np.int64)
        self.node_map[self.node_ids] = np.arange(n_nodes)
        enodes = self.node_map[full_nodes]  # (nel, 8)
        self.edof = (3 * enodes[:, :, None] + np.arange(3)).reshape(nel, 24)
        self.n_dof = 3 * n_nodes
        self.node_coords_compressed = np.asarray(grid.origin, dtype=np.float64) + self.h * np.stack(
            np.unravel_index(self.node_ids, grid.node_shape), axis=1
        )

        # free DOFs
        free = np.ones(self.n_dof, dtype=bool)
        for s in problem.supports:
            cn = self.node_map[np.asarray(s.nodes, dtype=np.int64)]
            cn = cn[cn >= 0]
            for axis, fixed in enumerate(s.fix):
                if fixed:
                    free[3 * cn + axis] = False
        self.free = free
        self.free_dofs = np.flatnonzero(free)
        self.n_free = self.free_dofs.size
        free_map = np.full(self.n_dof, -1, dtype=np.int64)
        free_map[self.free_dofs] = np.arange(self.n_free)

        # loads
        self.n_cases = problem.n_cases
        F = np.zeros((self.n_dof, self.n_cases))
        for ld in problem.loads:
            cn = self.node_map[np.asarray(ld.nodes, dtype=np.int64)]
            if cn.size == 0 or (cn < 0).any():
                raise ValueError("load references nodes outside the active domain")
            f = load_nodal_forces(ld, self.node_coords_compressed[cn])  # (n, 3)
            for axis in range(3):
                np.add.at(F[:, ld.case], 3 * cn + axis, f[:, axis])
        self.F = F
        self.F_free = np.ascontiguousarray(F[free])

        self._build_pattern(enodes, free, free_map)
        self._prolongators: list[sp.csr_matrix] | None = None

    def _build_pattern(self, enodes: np.ndarray, free: np.ndarray, free_map: np.ndarray) -> None:
        # Node n couples to the nodes sharing an element with it ("slots", sorted by node id ==
        # stencil order). Free row 3n+ai holds, per slot, the free axes of the neighbour, so every
        # element-matrix entry's CSR position is a sum of small gathered tables -- no sort.
        # The assembly map P (K entries x elements, CSR) gives K entry q with node offset d
        # exactly _STENCIL_MULT[d] slots, one per corner pair (a, b) with that offset
        # (_PAIR_RANK); slots of missing elements stay (0, 0.0). With the symmetric map only
        # entries with col >= row get slots (rows of the lower triangle are empty in P) and
        # `assemble` copies K[c, r] into K[r, c] through (_mirror_dst, _mirror_src). Element and
        # row loops run in chunks so no temporary exceeds a few tens of MB (large temporaries are
        # fresh mmaps per call).
        sym = self.symmetric_map
        nel = enodes.shape[0]
        n_nodes = self.n_dof // 3
        coupled = np.zeros((n_nodes, 27), dtype=bool)
        for lo, hi in _chunks(nel, _ELEM_CHUNK):
            coupled[enodes[lo:hi, :, None], _PAIR_OFFSET[None, :, :]] = True
        cnt = coupled.sum(axis=1)
        slot_start = np.concatenate([[0], np.cumsum(cnt)[:-1]])
        slot_of = np.cumsum(coupled, axis=1) - 1 + slot_start[:, None]
        full_ids = self.node_ids[:, None] + _stencil_full_offsets(self.problem.grid)[None, :]
        nbr = self.node_map[full_ids[coupled]]  # neighbour node of every slot
        soff = np.nonzero(coupled)[1]  # stencil offset of every slot
        mult = _STENCIL_MULT[soff]  # P slots per K entry of every slot
        del full_ids

        free3 = free.reshape(n_nodes, 3)
        w = free3.sum(axis=1)[nbr]  # free columns contributed by each slot
        row_nnz = np.add.reduceat(w, slot_start)  # per node (identical for its 3 rows)
        cw = np.cumsum(w) - w
        col_before = cw - cw[slot_start][np.repeat(np.arange(n_nodes), cnt)]
        axis_before = np.cumsum(free3, axis=1) - free3

        row_len = row_nnz[self.free_dofs // 3]
        indptr = np.zeros(self.n_free + 1, dtype=np.int64)
        np.cumsum(row_len, out=indptr[1:])
        nnz = int(indptr[-1])
        fm = free_map[3 * nbr[:, None] + np.arange(3)]
        keep = fm >= 0
        cols_by_node = fm[keep]  # node n's column list, concatenated over nodes
        mult_by_node = np.broadcast_to(mult[:, None], fm.shape)[keep].astype(np.int8)
        soff_by_node = np.broadcast_to(soff[:, None], fm.shape)[keep].astype(np.int8)
        del fm, keep, nbr, mult, soff
        node_col_start = np.concatenate([[0], np.cumsum(row_nnz)[:-1]])
        # gather index of K entry q of free row r: node_col_start[node(r)] + (q - indptr[r])
        p_len = np.empty(nnz, dtype=np.int8)
        idx64 = max(self.n_dof, 8 * nnz) >= 2**31 - 1
        idx_dtype = np.int64 if idx64 else np.int32
        indices = np.empty(nnz, dtype=idx_dtype)
        row_node = self.free_dofs // 3
        row_axis = self.free_dofs % 3
        n_low = (nnz - self.n_free) // 2 if sym else 0  # strictly lower entries
        dst = np.empty(n_low, dtype=idx_dtype)
        src = np.empty(n_low, dtype=idx_dtype)
        done = 0
        for lo, hi in _chunks(self.n_free, _ROW_CHUNK):
            a, b = indptr[lo], indptr[hi]
            g = np.arange(a, b) + np.repeat(
                node_col_start[row_node[lo:hi]] - indptr[lo:hi], row_len[lo:hi]
            )
            cols = cols_by_node[g]
            indices[a:b] = cols
            pl = mult_by_node[g]
            if sym:
                rows = np.repeat(np.arange(lo, hi), row_len[lo:hi])
                k = np.flatnonzero(cols < rows)
                pl[k] = 0
                c, r = cols[k], rows[k]
                # K[r, c] (r at node n, c at its neighbour m with stencil offset s) is K[c, r]:
                # row c, slot of n in m's list (offset 26 - s), axis of r among n's free axes
                mslot = slot_of[row_node[c], 26 - soff_by_node[g[k]].astype(np.int64)]
                src[done : done + k.size] = (
                    indptr[c] + col_before[mslot] + axis_before[row_node[r], row_axis[r]]
                )
                dst[done : done + k.size] = a + k
                done += k.size
            p_len[a:b] = pl
        assert done == n_low
        del cols_by_node, mult_by_node, soff_by_node
        p_indptr = np.zeros(nnz + 1, dtype=idx_dtype)
        np.cumsum(p_len, out=p_indptr[1:], dtype=idx_dtype)
        del p_len
        nnz_p = int(p_indptr[-1])
        p_indices = np.zeros(nnz_p, dtype=idx_dtype)
        p_data = np.zeros(nnz_p, dtype=self.dtype)

        row_start = np.full(self.n_dof, -1, dtype=idx_dtype)
        row_start[self.free_dofs] = indptr[:-1]
        col_before = col_before.astype(idx_dtype)
        axis_before = axis_before.astype(idx_dtype)
        ke = self.KE_h.astype(self.dtype).reshape(8, 3, 8, 3)
        rank = _PAIR_RANK.astype(idx_dtype)[None, :, None, :, None]
        upper = (_UPPER if sym else np.ones((8, 3, 8, 3), dtype=bool))[None]
        for lo, hi in _chunks(nel, _ELEM_CHUNK):
            en = enodes[lo:hi]
            m = hi - lo
            rs = row_start[3 * en[:, :, None] + np.arange(3)]  # (m, 8, 3)
            cb = col_before[slot_of[en[:, :, None], _PAIR_OFFSET[None]]]  # (m, 8, 8)
            ab = axis_before[en]  # (m, 8, 3)
            # entry (e, a, ai, b, aj) == KE_h[3a+ai, 3b+aj]
            q = rs[:, :, :, None, None] + cb[:, :, None, :, None] + ab[:, None, None, :, :]
            valid = (rs >= 0)[:, :, :, None, None] & free3[en][:, None, None, :, :] & upper
            pos = p_indptr[q[valid]] + np.broadcast_to(rank, valid.shape)[valid]
            p_indices[pos] = np.broadcast_to(
                np.arange(lo, hi, dtype=idx_dtype)[:, None, None, None, None], valid.shape
            )[valid]
            p_data[pos] = np.broadcast_to(ke[None], (m, 8, 3, 8, 3))[valid]
        self._P = sp.csr_matrix((p_data, p_indices, p_indptr), shape=(nnz, nel))
        self._K = sp.csr_matrix(
            (np.zeros(nnz, dtype=self.dtype), indices, indptr.astype(idx_dtype)),
            shape=(self.n_free, self.n_free),
        )
        self._K.has_sorted_indices = True
        self._P_blocks = None
        self._mirror_dst, self._mirror_src = (dst, src) if sym else (None, None)

    @property
    def n_elements(self) -> int:
        return int(self.element_ids.size)

    @_blas_pinned
    def assemble(self, E_e: np.ndarray) -> sp.csr_matrix:
        """K restricted to free DOFs for per-active-element moduli E_e (h scaling included)."""
        E_e = np.asarray(E_e, dtype=self.dtype)
        if E_e.shape != (self.n_elements,):
            raise ValueError(f"E_e must have shape ({self.n_elements},), got {E_e.shape}")
        if self._P_blocks is None:
            from topop.core.solver import _Blocks, default_threads

            self._P_blocks = _Blocks(self._P, default_threads())
        data = self._K.data
        self._P_blocks.matvec(E_e, data)  # upper triangle; empty (lower) rows get 0
        if self._mirror_dst is not None:
            dst, src = self._mirror_dst, self._mirror_src

            def mirror(a: int, b: int) -> None:  # dst (lower) and src (upper) never overlap
                data[dst[a:b]] = data[src[a:b]]

            n = dst.size
            k = 1 if n < _MIRROR_PAR_MIN else 2 * self._P_blocks.threads
            bounds = np.linspace(0, n, k + 1).astype(np.int64)
            pairs = [(int(a), int(b)) for a, b in itertools.pairwise(bounds) if b > a]
            if len(pairs) <= 1:
                mirror(0, n)
            else:
                from topop.core.solver import _pool

                list(_pool(self._P_blocks.threads).map(lambda ab: mirror(*ab), pairs))
        return self._K

    def expand(self, U_free: np.ndarray) -> np.ndarray:
        """Free-DOF vector(s) -> all compressed DOFs, zeros on fixed DOFs."""
        U_free = np.asarray(U_free)
        U = np.zeros((self.n_dof, *U_free.shape[1:]), dtype=U_free.dtype)
        U[self.free] = U_free
        return U

    def prolongators(self, min_dofs: int = MG_COARSE_DOFS) -> list[sp.csr_matrix]:
        """Geometric MG transfer operators: trilinear interpolation from grids of spacing 2h, 4h...

        P[0] maps the unknowns of the next coarser level to the free DOFs (rows in free-DOF
        order); P[l] maps level l+1 to level l. Coarse unknowns are the coarse-grid DOFs whose
        interpolation reaches at least one unknown of the finer level, so supports and inactive
        regions are carried through the Galerkin products. Built once and cached.
        """
        if self._prolongators is not None:
            return self._prolongators
        shape = tuple(self.problem.grid.shape)
        nodes = self.node_ids[self.free_dofs // 3]  # full-grid node of every unknown
        axes = self.free_dofs % 3
        out: list[sp.csr_matrix] = []
        n = nodes.size
        while n > min_dofs:
            ops = [interpolation_1d(k) for k in shape]
            cshape = tuple(nc for _, nc in ops)
            if cshape == shape:
                break
            Pn = sp.kron(sp.kron(ops[0][0], ops[1][0]), ops[2][0], format="csr")
            sub = Pn[nodes]
            cdof = 3 * sub.indices.astype(np.int64) + np.repeat(axes, np.diff(sub.indptr))
            used, col = np.unique(cdof, return_inverse=True)
            idx = np.int32 if max(sub.nnz, used.size) < 2**31 - 1 else np.int64
            P = sp.csr_matrix(
                (sub.data, col.astype(idx), sub.indptr.astype(idx)), shape=(n, used.size)
            )
            out.append(P)
            nodes, axes, shape, n = used // 3, used % 3, cshape, used.size
        self._prolongators = out
        return out

    def band_ordering(self) -> np.ndarray:
        """Permutation of the free DOFs for the banded Cholesky (nodes in order, axes within).

        The narrower of two node orders: sweeping the longest axis slowest (best on beams and
        plates; reverse Cuthill-McKee is ~2x wider there) and reverse Cuthill-McKee on the node
        graph (best on rings and curved strips, ~2x narrower). Compact parts stay wide either way.
        """
        node = self.free_dofs // 3
        un, inv = np.unique(node, return_inverse=True)  # free nodes, increasing
        ijk = np.stack(np.unravel_index(self.node_ids[un], self.problem.grid.node_shape), axis=1)
        extent = ijk.max(axis=0, initial=0) - ijk.min(axis=0, initial=0)
        order = np.argsort(-extent, kind="stable")  # slowest first
        sweep = np.lexsort([ijk[:, a] for a in order[::-1]])
        best = sweep
        if un.size > 2:
            g = self._node_graph(un, inv)
            rcm = reverse_cuthill_mckee(g, symmetric_mode=True)
            if _node_bandwidth(g, rcm) < _node_bandwidth(g, sweep):
                best = rcm
        rank = np.empty(un.size, dtype=np.int64)
        rank[best] = np.arange(un.size)
        return np.lexsort([self.free_dofs % 3, rank[inv]])

    def _node_graph(self, un: np.ndarray, inv: np.ndarray) -> sp.csr_matrix:
        """Coupling graph of the free nodes `un` (K's pattern, one row per node)."""
        K = self._K
        first = np.flatnonzero(np.r_[True, inv[1:] != inv[:-1]])  # first free row of each node
        lens = (K.indptr[first + 1] - K.indptr[first]).astype(np.int64)
        idx = np.repeat(K.indptr[first].astype(np.int64) - np.cumsum(lens) + lens, lens)
        cols = inv[K.indices[np.arange(int(lens.sum())) + idx]]
        rows = np.repeat(np.arange(un.size), lens)
        g = sp.csr_matrix((np.ones(cols.size, dtype=np.int8), (rows, cols)), shape=(un.size,) * 2)
        g.sum_duplicates()
        return g

    @_blas_pinned
    def element_energies(self, U_free: np.ndarray) -> np.ndarray:
        """(nel_active,) u_e^T (h KE) u_e summed over load cases."""
        U = self.expand(U_free)
        if U.ndim == 1:
            U = U[:, None]
        out = np.zeros(self.n_elements)
        for c in range(U.shape[1]):
            u = U[:, c]
            for lo, hi in _chunks(self.n_elements, 32768):  # temporaries stay a few MB
                ue = u[self.edof[lo:hi]].astype(np.float64)
                out[lo:hi] += np.einsum("ij,ij->i", ue @ self.KE_h, ue)
        return out

    @_blas_pinned
    def element_stress(self, U_free: np.ndarray, E_e: np.ndarray | None = None) -> np.ndarray:
        """Voigt stress (xx, yy, zz, xy, yz, zx) at the element centers.

        E_e None -> solid-material stress E0 D B u_e (E0 = material.E); else E_e[e] D B u_e.
        (n_free,) -> (nel_active, 6); (n_free, n_cases) -> (n_cases, nel_active, 6).
        """
        U_free = np.asarray(U_free)
        U = U_free[:, None] if U_free.ndim == 1 else U_free
        out = np.empty((U.shape[1], self.n_elements, 6))
        S = self.S0.T * (self.E0 if E_e is None else 1.0)
        for c in range(U.shape[1]):
            u = self.expand(U[:, c])
            for lo, hi in _chunks(self.n_elements, 32768):
                out[c, lo:hi] = u[self.edof[lo:hi]].astype(np.float64) @ S
        if E_e is not None:
            out *= np.asarray(E_e, dtype=np.float64)[None, :, None]
        return out[0] if U_free.ndim == 1 else out

    @_blas_pinned
    def element_energies_and_stress(self, U_free: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """`element_energies(U_free)` and the solid stress (n_cases, nel, 6) from one gather
        and one (24 x 30) product per chunk."""
        U = self.expand(U_free)
        if U.ndim == 1:
            U = U[:, None]
        energies = np.zeros(self.n_elements)
        sigma = np.empty((U.shape[1], self.n_elements, 6))
        for c in range(U.shape[1]):
            u = U[:, c]
            for lo, hi in _chunks(self.n_elements, 32768):
                ue = u[self.edof[lo:hi]].astype(np.float64)
                t = ue @ self._KS
                energies[lo:hi] += np.einsum("ij,ij->i", t[:, :24], ue)
                sigma[c, lo:hi] = t[:, 24:]
        return energies, sigma

    @_blas_pinned
    def von_mises_gradient(self, sigma: np.ndarray, weights: np.ndarray) -> np.ndarray:
        """d/dU_free of sum_e weights[e] * von_mises(sigma[e]) for the solid stress sigma.

        sigma (nel, 6) or (n_cases, nel, 6) from `element_stress(U)`, weights of the same leading
        shape; returns the shape of U_free. Elements with zero stress contribute nothing.
        """
        sig = np.asarray(sigma, dtype=np.float64)
        single = sig.ndim == 2
        sig = sig[None] if single else sig
        w = np.asarray(weights, dtype=np.float64).reshape(sig.shape[:2])
        vm = von_mises(sig)
        coef = np.divide(w, vm, out=np.zeros_like(vm), where=vm > 0)
        S = self.E0 * self.S0  # d sigma / d u_e
        out = np.zeros((self.n_dof, sig.shape[0]))
        for c in range(sig.shape[0]):
            for lo, hi in _chunks(self.n_elements, 32768):
                ve = (sig[c, lo:hi] @ VON_MISES_MATRIX * coef[c, lo:hi, None]) @ S  # (m, 24)
                out[:, c] += np.bincount(
                    self.edof[lo:hi].ravel(), weights=ve.ravel(), minlength=self.n_dof
                )
        out = out[self.free]
        return out[:, 0] if single else out

    @_blas_pinned
    def element_cross_energies(self, U_free: np.ndarray, V_free: np.ndarray) -> np.ndarray:
        """(nel_active,) u_e^T (h KE) v_e summed over load cases (columns of U and V)."""
        U, V = self.expand(U_free), self.expand(V_free)
        if U.ndim == 1:
            U, V = U[:, None], V[:, None]
        out = np.zeros(self.n_elements)
        for c in range(U.shape[1]):
            u, v = U[:, c], V[:, c]
            for lo, hi in _chunks(self.n_elements, 32768):
                ue = u[self.edof[lo:hi]].astype(np.float64)
                ve = v[self.edof[lo:hi]].astype(np.float64)
                out[lo:hi] += np.einsum("ij,ij->i", ue @ self.KE_h, ve)
        return out

    @staticmethod
    def estimate_bytes(nel_active: int, dtype=np.float64, n_cases: int = 1) -> int:
        """Peak bytes of a run for `nel_active` elements of a box-like domain.

        Symmetric assembly map (~305 upper-triangle entries per element incl. boundary padding,
        CSR with row pointers over all K entries) + mirror index pairs + K_free + edof +
        multigrid level 1 + work vectors + interpreter, x1.15 for allocator slack and the
        Galerkin/pattern temporaries. Calibrated on peak RSS (VmHWM, docs/PERF.md v0.3: within
        3 % at 100k and 250k elements, both dtypes); ~30k-element runs peak up to 25 % above it
        and thin domains (more nodes per element) somewhat above.
        Every load case beyond the first adds dense float64 columns (F, F_free, U, the expanded
        U, warm start: ~6 x 3 DOFs per node) and its stress block (6 per element).
        """
        item = np.dtype(dtype).itemsize
        n = int(nel_active)
        nodes = n + 3 * n ** (2 / 3) + 8
        nnz = 228 * nodes  # K_free nonzeros (81 per interior DOF row)
        entries = 305 * n
        persistent = entries * (4 + item) + nnz * (8 + item)  # map, its row pointers, K
        persistent += 4 * nnz  # mirror: (nnz - n_free) / 2 int32 pairs
        persistent += 192 * n + 900 * nodes + 0.124 * nnz * 12  # edof, vectors, MG level 1
        persistent += max(0, int(n_cases) - 1) * (6 * 3 * 8 * nodes + 6 * 8 * n)
        return int(1.15 * persistent + 200_000_000)  # interpreter + chunk temporaries


# (active elements, seconds per SIMP iteration averaged over a run) on full-box cantilevers,
# 4-core CI VM without foreign load, see docs/PERF.md "Time estimate" and v0.3
_SEC_PER_ITER = np.array(
    [[0, 0.01], [4_800, 0.14], [12_000, 0.34], [30_000, 0.7], [100_000, 1.9], [250_000, 4.4]]
)
# Factors on top of the table (one load case, OC, vf 0.3, box-like), fitted to the runs in
# docs/PERF.md "v0.4: time estimate per set-up". An iteration costs a fixed part (assembly,
# filter, update: _FIXED_SHARE of the table) plus the multigrid CG solve, whose iteration count
# relative to the table's boxes (~14 per solve) grows with slenderness and low volfrac; or one
# banded factorization for all cases when that is cheaper (solver "auto").
_FIXED_SHARE = 0.1
# Every load case beyond the first adds this share of the first case's CG: the hierarchy is set
# up once per iteration and later cases warm-start well. 40x30x25 cantilever, 4 cases, 12 its:
# 41.9 CG its per 4-case solve vs 14.8 for one case; 1.82-1.94 s/it vs 0.72-0.80 on this VM,
# 0.96 s/it on the nightly runner (the per-case factor 1.0 estimated 2.59 there). Re-checked
# on compact 24k cantilevers (1 vs 4 cases, 10 its, idle VM): 30x29x28 0.64 -> 1.95 s/it (x3.0),
# 24x40x25 0.54 -> 1.35 (x2.5); the CG count of the 40x30x25 box gives 0.61 per case. 0.6
# keeps the compact case within 1.2x instead of 1.4x.
_CASE_SHARE = 0.6
_STRESS = 2.2  # adjoint solve + stress evaluation + p-norm bookkeeping
_MMA = 1.1
_OVERHANG = 1.3  # AM filter forward + adjoint sweeps, plus more CG iterations (sharper field)
_PROJECTION = 1.1
_SLENDER = 0.3  # CG count + this per unit of slenderness above 2 (longest / sqrt(others))
_SPARSE = 0.8  # CG count x (1 + this x (0.3 - vf) / 0.3), vf clipped to [0.05, 0.3]
_CG_MAX = 6.0
_CG_TABLE = 14.0  # CG iterations per solve behind the table (40x30x25 at vf 0.3)
_BW_PER_CROSS = 6.0  # band bandwidth / nodes in the cross-section (3 DOFs, ordering slack)
_SETUP_ITERS = 2.0  # first iteration: pattern, multigrid set-up, cold CG start


def estimate_seconds_per_iter(
    nel_active: int,
    n_cases: int = 1,
    *,
    stress: bool = False,
    overhang: bool = False,
    projection: bool = False,
    mma: bool = False,
    extent: tuple[int, int, int] | None = None,
    volfrac: float = 0.3,
) -> float:
    """Seconds per SIMP iteration (whole iteration, average over a run) on an idle machine.

    Base: piecewise-linear fit of box-like one-case runs on the 4-core CI VM (proxy for an M1,
    see PERF.md), extrapolated linearly above the last point. Scaled by the load cases (CG
    repeats per case, at _CASE_SHARE of the first case's cost), the CG growth of slender and
    low-volfrac domains (`extent`: the active bounding box in cells, None = a cube; slenderness
    = longest side over the geometric mean of the other two, so a plate is not charged like a
    beam), the stress constraint (adjoint solve), mma, the overhang filter and Heaviside
    projection.
    """
    from topop.core.solver import BAND_MAX_DOFS, BAND_US_OFFSET, BAND_US_PER_BW, GMG_US_PER_IT

    n = float(max(0, nel_active))
    x, y = _SEC_PER_ITER[:, 0], _SEC_PER_ITER[:, 1]
    if n > x[-1]:
        base = float(y[-1] + (n - x[-1]) * (y[-1] - y[-2]) / (x[-1] - x[-2]))
    else:
        base = float(np.interp(n, x, y))
    ext = sorted(max(1, int(e)) for e in extent) if extent is not None else None
    # beam-like slenderness: a plate (two long sides) converges far better than a beam
    aspect = ext[2] / (ext[0] * ext[1]) ** 0.5 if ext else 1.0
    cases = 1.0 + _CASE_SHARE * (max(1, int(n_cases)) - 1)
    solve = cases * _cg_ratio(aspect, volfrac, n)
    if ext and 3.6 * n < BAND_MAX_DOFS:  # auto may factor thin parts (one band for all cases)
        bw = _BW_PER_CROSS * (ext[0] + 1) * (ext[1] + 1)
        band = (BAND_US_PER_BW * bw - BAND_US_OFFSET) / (GMG_US_PER_IT * _CG_TABLE)
        solve = min(solve, max(band, 0.1))
    f = _FIXED_SHARE + (1.0 - _FIXED_SHARE) * solve
    if stress:
        f *= _STRESS
    elif mma:
        f *= _MMA
    if overhang:
        f *= _OVERHANG
    if projection:
        f *= _PROJECTION
    return base * f


def _cg_ratio(aspect: float, volfrac: float, n: float = 30_000.0) -> float:
    """CG iterations per solve relative to the table's boxes: multigrid fits slender domains
    badly (worse on bigger grids), and thin members (low volfrac) raise the contrast. 1 for
    boxes at vf 0.3."""
    grow = (max(n, 1.0) / 30_000.0) ** 0.3
    slender = 1.0 + _SLENDER * grow * max(0.0, float(aspect) - 2.0)
    vf = min(max(float(volfrac), 0.05), 0.3)
    return min(slender * (1.0 + _SPARSE * (0.3 - vf) / 0.3), _CG_MAX)


def estimate_total_seconds(nel_active: int, n_iter: int, n_cases: int = 1, **kw) -> float:
    """Expected wall time of a run of `n_iter` iterations (an upper bound for a run that may
    converge earlier): `estimate_seconds_per_iter` per iteration plus the first iteration's
    set-up."""
    per = estimate_seconds_per_iter(nel_active, n_cases, **kw)
    return per * (max(0, int(n_iter)) + _SETUP_ITERS)


_ELEM_CHUNK = 4096  # elements per pattern-building chunk (~20 MB of temporaries)
_ROW_CHUNK = 32768
_STENCIL = np.array(list(itertools.product((-1, 0, 1), repeat=3)))
# elements that can share a node pair with this offset: 8, 4, 2, 1 for 0..3 nonzero components
_STENCIL_MULT = 2 ** (3 - np.count_nonzero(_STENCIL, axis=1))
_PAIR_RANK = np.zeros((8, 8), dtype=np.int64)  # rank of corner pair (a, b) among same-offset pairs
for _s in range(27):
    _ab = np.argwhere(_PAIR_OFFSET == _s)
    _PAIR_RANK[_ab[:, 0], _ab[:, 1]] = np.arange(len(_ab))


# (8, 3, 8, 3): element-matrix entries (a, ai, b, aj) on or above K's diagonal. Free DOFs are
# ordered by (node, axis) and node ids increase with the stencil offset, so this depends only
# on the corner pair: b's node after a's, or the same node and aj >= ai (300 of 576 entries)
_UPPER = (_PAIR_OFFSET > 13)[:, None, :, None] | (
    (np.arange(8)[:, None] == np.arange(8)[None, :])[:, None, :, None]
    & (np.arange(3)[None, :, None, None] <= np.arange(3)[None, None, None, :])
)
_MIRROR_PAR_MIN = 200_000  # lower-triangle entries below which the mirror gather runs serially


def _node_bandwidth(g: sp.csr_matrix, order: np.ndarray) -> int:
    rank = np.empty(g.shape[0], dtype=np.int64)
    rank[order] = np.arange(g.shape[0])
    rows = np.repeat(rank, np.diff(g.indptr))
    return int(np.abs(rank[g.indices] - rows).max(initial=0))


def _chunks(n: int, size: int):
    for lo in range(0, n, size):
        yield lo, min(n, lo + size)


def _stencil_full_offsets(grid) -> np.ndarray:
    ny, nz = grid.node_shape[1], grid.node_shape[2]
    d = np.array(list(itertools.product((-1, 0, 1), repeat=3)))
    return d @ np.array([ny * nz, nz, 1])
