"""Validation of the FE solver and the SIMP optimizer against independent references.

Every reference here is an analytic formula (cited where it is used), an independent
implementation written in this file (numpy only, nothing from topop.core.fem / filters /
optimize), or a property that any correct implementation must have. docs/VALIDATION.md lists the
measured numbers; `scripts/validation_report.py` re-measures them from the helpers below.
"""

from __future__ import annotations

import dataclasses
import itertools
from unittest import mock

import numpy as np
import pytest
import scipy.sparse as sp
import scipy.sparse.linalg as sla

import topop.core.optimize as opt
from topop.core.benchmarks import cantilever, l_bracket
from topop.core.fem import Assembler, hex8_stiffness
from topop.core.optimize import SimpModel, optimize
from topop.core.problem import (
    HEX8_OFFSETS,
    Grid,
    Load,
    Material,
    Problem,
    Result,
    RunParams,
    Support,
)
from topop.core.solver import LinearSolver

# ---- shared helpers ---------------------------------------------------------------------------


def box(shape, h=1.0, origin=(0.0, 0.0, 0.0), E=1.0, nu=0.3, active=None) -> Problem:
    grid = Grid(origin=origin, h=h, shape=tuple(shape))
    act = np.ones(grid.shape, dtype=bool) if active is None else np.asarray(active, dtype=bool)
    return Problem(grid, act, np.zeros(grid.shape, dtype=np.int8), Material(E=E, nu=nu))


def face_nodes(grid: Grid, axis: int, index: int) -> np.ndarray:
    """(n_a + 1, n_b + 1) full-grid node ids of the node plane `axis = index`."""
    axes = [np.arange(n) for n in grid.node_shape]
    axes[axis] = np.array([index])
    ii, jj, kk = np.meshgrid(*axes, indexing="ij")
    return np.squeeze(grid.node_ids(ii, jj, kk), axis=axis).astype(np.int64)


def trapezoid_weights(n1: int, n2: int) -> np.ndarray:
    """Consistent nodal weights (sum 1) of a uniform traction on an n1 x n2 face of bilinear quads."""
    w1, w2 = np.ones(n1 + 1), np.ones(n2 + 1)
    w1[[0, -1]] = w2[[0, -1]] = 0.5
    return np.outer(w1, w2) / (n1 * n2)


def point_loads(nodes: np.ndarray, forces: np.ndarray) -> list[Load]:
    """One Load per node: Load splits its force equally, so per-node forces need one each."""
    return [Load(np.array([n]), tuple(float(v) for v in f)) for n, f in zip(nodes, forces)]


def solve_static(p: Problem, kind: str = "direct", tol: float = 1e-10):
    """Solid (E everywhere) static solve. Returns (asm, U_free, u) with u (n_nodes_full, 3)."""
    asm = Assembler(p)
    K = asm.assemble(np.full(asm.n_elements, p.material.E))
    solver = LinearSolver(kind, tol=tol, prolongators=asm.prolongators)
    U, _ = solver.solve(K, asm.F_free)
    u = np.zeros((p.grid.n_nodes, 3))
    u[asm.node_ids] = asm.expand(U[:, 0]).reshape(-1, 3)
    return asm, U[:, 0], u


def isotropic_D(E: float, nu: float) -> np.ndarray:
    """Voigt (xx, yy, zz, xy, yz, zx), engineering shear, from the Lame constants."""
    lam = E * nu / ((1 + nu) * (1 - 2 * nu))
    mu = E / (2 * (1 + nu))
    D = np.zeros((6, 6))
    D[:3, :3] = lam
    D[:3, :3] += 2 * mu * np.eye(3)
    D[3:, 3:] = mu * np.eye(3)
    return D


def center_strain(u: np.ndarray, grid: Grid) -> np.ndarray:
    """(nx, ny, nz, 3, 3) displacement gradient at element centers of a trilinear field.

    At the center of a trilinear brick du/dx is the mean of the 4 edge differences along x / h.
    """
    U = u.reshape(*grid.node_shape, 3)
    grads = []
    for a in range(3):
        d = np.diff(U, axis=a) / grid.h
        others = [b for b in range(3) if b != a]
        sl = [slice(None)] * 3
        acc = 0.0
        for s1, s2 in itertools.product((slice(None, -1), slice(1, None)), repeat=2):
            sl[others[0]], sl[others[1]] = s1, s2
            acc = acc + d[tuple(sl)]
        grads.append(acc / 4)
    return np.stack(grads, axis=-1)  # [..., i, j] = du_i / dx_j


def von_mises_tensor(sigma: np.ndarray) -> np.ndarray:
    """sqrt(3/2 s:s) of the deviator of (..., 3, 3) stress tensors."""
    s = sigma - np.trace(sigma, axis1=-2, axis2=-1)[..., None, None] * np.eye(3) / 3
    return np.sqrt(1.5 * np.einsum("...ij,...ij->...", s, s))


# ---- 1. element and assembly ------------------------------------------------------------------

# Hex8 node order of CLAUDE.md in natural coordinates
CLAUDE_MD_ORDER = np.array(
    [[-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
     [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]], dtype=np.float64,
)  # fmt: skip


def hex8_stiffness_reference(nu: float, n_gauss: int = 3) -> np.ndarray:
    """Unit-cube trilinear brick, E = 1, by n_gauss^3 Gauss-Legendre (exact for n_gauss >= 2)."""
    pts, wts = np.polynomial.legendre.leggauss(n_gauss)
    D = isotropic_D(1.0, nu)
    K = np.zeros((24, 24))
    for (a, wa), (b, wb), (c, wc) in itertools.product(zip(pts, wts), repeat=3):
        xi = np.array([a, b, c])
        dN = np.empty((8, 3))  # dN_i/dxi_k = s_ik / 8 * prod_{l != k} (1 + s_il xi_l)
        for k in range(3):
            f = 1 + CLAUDE_MD_ORDER * xi
            f[:, k] = CLAUDE_MD_ORDER[:, k]
            dN[:, k] = f.prod(axis=1) / 8
        dN *= 2.0  # x = (xi + 1) / 2 on the unit cube
        B = np.zeros((6, 24))
        for i in range(8):
            gx, gy, gz = dN[i]
            B[:, 3 * i : 3 * i + 3] = [
                [gx, 0, 0], [0, gy, 0], [0, 0, gz], [gy, gx, 0], [0, gz, gy], [gz, 0, gx],
            ]  # fmt: skip
        K += wa * wb * wc * B.T @ D @ B / 8  # det J = 1/8
    return K


@pytest.mark.parametrize("nu", [0.0, 0.3, 0.49])
def test_hex8_stiffness_matches_independent_quadrature(nu):
    assert np.array_equal(2 * HEX8_OFFSETS - 1, CLAUDE_MD_ORDER)
    ref = hex8_stiffness_reference(nu, n_gauss=3)
    assert np.abs(hex8_stiffness_reference(nu, n_gauss=2) - ref).max() < 1e-13
    assert np.abs(hex8_stiffness(nu) - ref).max() < 1e-13 * np.abs(ref).max()


def rigid_modes_reference(X: np.ndarray) -> np.ndarray:
    """(3n, 6): u = t + w x X for the unit translations t and rotations w."""
    n = X.shape[0]
    modes = []
    for k in range(3):
        t = np.zeros((n, 3))
        t[:, k] = 1.0
        modes.append(t.ravel())
    for k in range(3):
        w = np.zeros(3)
        w[k] = 1.0
        modes.append(np.cross(w, X).ravel())
    return np.stack(modes, axis=1)


def irregular_domain() -> np.ndarray:
    act = np.ones((5, 4, 3), dtype=bool)
    act[3:, 2:, :] = False  # notch
    act[1, 1, 1] = False  # closed interior cavity
    return act


def test_unsupported_stiffness_has_exactly_six_rigid_body_modes():
    p = box((5, 4, 3), h=0.4, origin=(0.2, -0.5, 1.0), E=3.0, nu=0.27, active=irregular_domain())
    asm = Assembler(p)
    K = asm.assemble(np.full(asm.n_elements, 3.0)).toarray()
    assert np.abs(K - K.T).max() == 0.0
    ev = np.linalg.eigvalsh(K)
    assert np.all(np.abs(ev[:6]) < 1e-12 * ev[-1])
    assert ev[6] > 1e-3 * ev[-1]  # the seventh is a real deformation mode
    R = rigid_modes_reference(asm.node_coords_compressed)
    assert np.abs(K @ R).max() < 1e-12 * ev[-1]


def traction_patch_problem(sigma: np.ndarray, E: float = 3.0, nu: float = 0.27) -> Problem:
    """Irregular domain loaded by the consistent nodal forces of the uniform stress `sigma`.

    Each boundary face (h x h, outward normal n) carries the traction sigma n; a bilinear face
    gives a quarter of its force to each corner. Supported 3-2-1 (no restraint, statically
    determinate), so the exact solution is the uniform stress everywhere.
    """
    p = box((5, 4, 3), h=0.4, origin=(0.2, -0.5, 1.0), E=E, nu=nu, active=irregular_domain())
    g, act = p.grid, p.active
    F = np.zeros((g.n_nodes, 3))
    for e in zip(*np.nonzero(act)):
        for axis, side in itertools.product(range(3), (0, 1)):
            nb = list(e)
            nb[axis] += 1 if side else -1
            if 0 <= nb[axis] < g.shape[axis] and act[tuple(nb)]:
                continue
            n = np.zeros(3)
            n[axis] = 1.0 if side else -1.0
            for c in HEX8_OFFSETS:
                if c[axis] == side:
                    F[g.node_ids(*(np.asarray(e) + c))] += sigma @ n * g.h**2 / 4
    loaded = np.flatnonzero(np.abs(F).sum(axis=1) > 0)
    p.loads = point_loads(loaded, F[loaded])
    a, b, c = g.node_ids(0, 0, 0), g.node_ids(g.nx, 0, 0), g.node_ids(0, g.ny, 0)
    p.supports = [
        Support(np.array([a]), (True, True, True)),
        Support(np.array([b]), (False, True, True)),
        Support(np.array([c]), (False, False, True)),
    ]
    return p


def test_traction_patch_test_on_irregular_domain():
    E, nu = 3.0, 0.27
    sigma = np.array([[2.0, 0.3, -0.5], [0.3, -1.0, 0.7], [-0.5, 0.7, 0.5]])
    p = traction_patch_problem(sigma, E, nu)
    assert p.validate() == [] and p.warnings() == []
    asm, U, u = solve_static(p)
    voigt = sigma[[0, 1, 2, 0, 1, 0], [0, 1, 2, 1, 2, 2]]
    assert np.abs(asm.element_stress(U) - voigt).max() < 1e-12 * np.abs(sigma).max()
    # displacement = compliance strain times x plus a rigid motion; Hooke's law written out:
    # eps_ii = (s_ii - nu (s_jj + s_kk)) / E, eps_ij = s_ij / (2 G)
    G = E / (2 * (1 + nu))
    eps = sigma / (2 * G)
    for i in range(3):
        eps[i, i] = (sigma[i, i] - nu * (np.trace(sigma) - sigma[i, i])) / E
    X = asm.node_coords_compressed
    rest = asm.expand(U).reshape(-1, 3) - X @ eps.T
    R = rigid_modes_reference(X)
    coef, *_ = np.linalg.lstsq(R, rest.ravel(), rcond=None)
    assert np.abs(R @ coef - rest.ravel()).max() < 1e-12 * np.abs(u).max()
    # the self-equilibrated loads leave zero reactions
    free_prob = box(p.grid.shape, p.grid.h, p.grid.origin, E, nu, p.active)
    K_all = Assembler(free_prob).assemble(np.full(asm.n_elements, E))
    reactions = K_all @ asm.expand(U) - asm.F[:, 0]
    assert np.abs(reactions).max() < 1e-12 * np.abs(asm.F).max() * asm.n_elements


def axial_bar(nd: int, L: float = 6.0, a: float = 1.0, E: float = 210.0, nu: float = 0.3):
    """a x a bar along x, nd elements across: x=0 face on rollers (x fixed) plus 3 DOFs against
    rigid motion, consistent uniform traction F = 1 along +x on the x=L face (L/a integer)."""
    p = box((round(L / a) * nd, nd, nd), h=a / nd, E=E, nu=nu)
    g = p.grid
    base = face_nodes(g, 0, 0)
    p.supports = [
        Support(base.ravel(), (True, False, False)),
        Support(np.array([g.node_ids(0, 0, 0)]), (True, True, True)),
        Support(np.array([g.node_ids(0, nd, 0)]), (True, False, True)),
    ]
    tip = face_nodes(g, 0, g.nx).ravel()
    w = trapezoid_weights(nd, nd).ravel()
    p.loads = point_loads(tip, np.outer(w, [1.0, 0.0, 0.0]))
    return p


@pytest.mark.parametrize("nd", [1, 3])
def test_axial_bar_stiffness_and_poisson_contraction(nd):
    L, a, E, nu, F = 6.0, 1.0, 210.0, 0.3, 1.0
    p = axial_bar(nd, L, a, E, nu)
    _, _, u = solve_static(p)
    g = p.grid
    tip = face_nodes(g, 0, g.nx).ravel()
    assert u[tip, 0] == pytest.approx(F * L / (E * a * a), rel=1e-12)  # u = F L / (E A)
    # lateral contraction: width change = -nu * strain * a
    side_hi, side_lo = face_nodes(g, 1, g.ny).ravel(), face_nodes(g, 1, 0).ravel()
    assert np.allclose(u[side_hi, 1] - u[side_lo, 1], -nu * F / (E * a * a) * a, rtol=1e-11)


# ---- 2. structural benchmarks with closed-form references -------------------------------------


def tip_sheared_cantilever(nd: int, L_over_d: int = 10, nu: float = 0.3) -> Problem:
    """d x d (d = 1) square cantilever of length L along x, E = 1: x = 0 face fully clamped,
    total P = 1 in -y as a uniform shear traction (consistent nodal forces) on the x = L face."""
    p = box((L_over_d * nd, nd, nd), h=1.0 / nd, nu=nu)
    g = p.grid
    p.supports = [Support(face_nodes(g, 0, 0).ravel())]
    w = trapezoid_weights(nd, nd).ravel()
    p.loads = point_loads(face_nodes(g, 0, g.nx).ravel(), np.outer(w, [0.0, -1.0, 0.0]))
    return p


def timoshenko_tip_deflection(L: float, d: float, E: float, nu: float, P: float = 1.0) -> float:
    """P L^3 / (3 E I) + P L / (kappa G A), square section, Cowper's (1966) kappa
    = 10 (1 + nu) / (12 + 11 nu) for a rectangle."""
    inertia, area = d**4 / 12, d * d
    G, kappa = E / (2 * (1 + nu)), 10 * (1 + nu) / (12 + 11 * nu)
    return P * L**3 / (3 * E * inertia) + P * L / (kappa * G * area)


def cantilever_compliance(nd: int, nu: float, kind: str = "direct") -> float:
    """F . U = P * (load-weighted mean tip deflection) for P = 1."""
    asm, U, _ = solve_static(tip_sheared_cantilever(nd, nu=nu), kind=kind)
    return float(asm.F_free[:, 0] @ U)


def richardson(c_coarse: float, c_fine: float, order: float = 2.0) -> float:
    return c_fine + (c_fine - c_coarse) / (2.0**order - 1.0)


def observed_order(c1: float, c2: float, c3: float) -> float:
    return float(np.log2((c2 - c1) / (c3 - c2)))


@pytest.mark.parametrize(("nu", "lo", "hi"), [(0.0, -0.005, 0.005), (0.3, -0.02, 0.0)])
def test_cantilever_converges_to_timoshenko_at_second_order(nu, lo, hi):
    ref = timoshenko_tip_deflection(10.0, 1.0, 1.0, nu)
    c = [cantilever_compliance(nd, nu) for nd in (1, 2, 4, 8)]
    # displacement FE on nested meshes with the same load functional: too stiff, monotone
    assert all(a < b < ref for a, b in itertools.pairwise(c))
    assert 1.6 < observed_order(*c[1:]) < 2.4  # energy error O(h^2) for trilinear bricks
    err = richardson(c[2], c[3]) / ref - 1
    # nu = 0: no Poisson restraint at the clamp, the 3D solution is the Timoshenko beam;
    # nu = 0.3: the clamped face blocks the lateral contraction, ~0.7 % stiffer than beam theory
    assert lo < err < hi


@pytest.mark.slow
def test_cantilever_fine_mesh_matches_timoshenko():
    ref = timoshenko_tip_deflection(10.0, 1.0, 1.0, 0.0)
    c8, c16 = cantilever_compliance(8, 0.0, "amg"), cantilever_compliance(16, 0.0, "amg")
    assert c8 == pytest.approx(cantilever_compliance(8, 0.0, "direct"), rel=1e-8)
    assert abs(richardson(c8, c16) / ref - 1) < 1e-3
    assert abs(c16 / ref - 1) < 0.005


def saint_venant_J_square(s: float, n_terms: int = 50) -> float:
    """Torsion constant of an s x s square (Timoshenko & Goodier, Theory of Elasticity, sec. 109):
    J = s^4 / 3 * (1 - 192 / pi^5 * sum_{n odd} tanh(n pi / 2) / n^5) = 0.1406 s^4."""
    n = np.arange(1, 2 * n_terms, 2)
    return s**4 / 3 * (1 - 192 / np.pi**5 * np.sum(np.tanh(n * np.pi / 2) / n**5))


def torsion_twist_rate(nd: int, L_over_s: int = 6, nu: float = 0.3) -> tuple[float, float]:
    """(measured, analytic) twist rate of a clamped 1 x 1 square bar under end torque T = 1.

    The torque is applied as in-plane nodal forces T (e_x x r) / sum r^2; the twist rate is
    measured between x = L/3 and 2L/3, away from the warping restraint at both ends."""
    p = box((L_over_s * nd, nd, nd), h=1.0 / nd, nu=nu)
    g = p.grid
    p.supports = [Support(face_nodes(g, 0, 0).ravel())]
    jj, kk = np.meshgrid(np.arange(nd + 1), np.arange(nd + 1), indexing="ij")
    y, z = ((jj.ravel() - nd / 2) * g.h, (kk.ravel() - nd / 2) * g.h)
    r2 = float(np.sum(y * y + z * z))
    forces = np.stack([np.zeros_like(y), -z / r2, y / r2], axis=1)
    p.loads = point_loads(face_nodes(g, 0, g.nx).ravel(), forces)
    _, _, u = solve_static(p, kind="amg")

    def rotation(ix: int) -> float:
        nodes = face_nodes(g, 0, ix).ravel()
        return float(np.sum(y * u[nodes, 2] - z * u[nodes, 1]) / r2)

    i1, i2 = g.nx // 3, 2 * g.nx // 3
    rate = (rotation(i2) - rotation(i1)) / ((i2 - i1) * g.h)
    G = 1.0 / (2 * (1 + nu))
    return rate, 1.0 / (G * saint_venant_J_square(1.0))


def test_square_bar_torsion_converges_to_saint_venant():
    assert saint_venant_J_square(1.0) == pytest.approx(0.1406, abs=1e-4)
    rates = [torsion_twist_rate(nd) for nd in (2, 4, 8, 16)]
    ref = rates[0][1]
    r = [m for m, _ in rates]
    assert all(a < b < ref for a, b in itertools.pairwise(r))
    assert 1.6 < observed_order(*r[1:]) < 2.4
    assert abs(richardson(r[2], r[3]) / ref - 1) < 1e-3
    assert abs(r[3] / ref - 1) < 0.005


def test_reactions_balance_the_applied_load():
    # forces and moments: sum of reactions + loads = 0 (global equilibrium of the FE solution)
    p = tip_sheared_cantilever(4, nu=0.3)
    asm, U, _ = solve_static(p)
    K_all = Assembler(box(p.grid.shape, p.grid.h, nu=0.3)).assemble(np.ones(asm.n_elements))
    r = (K_all @ asm.expand(U) - asm.F[:, 0]).reshape(-1, 3)
    f = asm.F[:, 0].reshape(-1, 3)
    X = asm.node_coords_compressed
    assert np.abs(r.sum(axis=0) + f.sum(axis=0)).max() < 1e-10
    assert np.abs(np.cross(X, r).sum(axis=0) + np.cross(X, f).sum(axis=0)).max() < 1e-9
    clamped = asm.node_map[p.supports[0].nodes]
    others = np.setdiff1d(np.arange(X.shape[0]), clamped)
    assert np.abs(r[others]).max() < 1e-10


# ---- 3. the optimizer against an independent port of the 2D 88-line code ----------------------
#
# Andreassen, Clausen, Schevenels, Lazarov, Sigmund: "Efficient topology optimization in MATLAB
# using 88 lines of code", Struct. Multidisc. Optim. 43 (2011). Ported: the closed-form Q4
# element, SIMP, the density filter (ft = 2) and the OC bisection. Node numbering here is y-up,
# node (ix, iy) = ix (nely + 1) + iy, local order LL, LR, UR, UL; element (ex, ey) = ex nely + ey.
#
# What is comparable: a one-element-thick hex8 slab with in-plane loads repeated on both faces is
# EXACTLY the Q4 model when (a) every w is fixed (plane strain; Q4 with E/(1-nu^2), nu/(1-nu)),
# or (b) nu = 0 (plane stress; w decouples and vanishes). The 3D density filter on nz = 1 is the
# 2D cone filter. With an exact OC bisection both codes then run the same iteration.


def ke88(nu: float) -> np.ndarray:
    """Plane-stress Q4 stiffness, E = 1, unit square, thickness 1 (top88 closed form)."""
    A11 = np.array([[12, 3, -6, -3], [3, 12, 3, 0], [-6, 3, 12, -3], [-3, 0, -3, 12]])
    A12 = np.array([[-6, -3, 0, 3], [-3, -6, -3, -6], [0, -3, -6, 3], [3, -6, 3, -6]])
    B11 = np.array([[-4, 3, -2, 9], [3, -4, -9, 4], [-2, -9, -4, -3], [9, 4, -3, -4]])
    B12 = np.array([[2, -3, 4, -9], [-3, 2, 9, -2], [4, 9, 2, 3], [-9, -2, 3, 2]])
    A = np.block([[A11, A12], [A12.T, A11]])
    B = np.block([[B11, B12], [B12.T, B11]])
    return (A + nu * B) / (24 * (1 - nu**2))


def q4_stiffness_reference(nu: float) -> np.ndarray:
    D = np.array([[1, nu, 0], [nu, 1, 0], [0, 0, (1 - nu) / 2]]) / (1 - nu**2)
    s = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], dtype=np.float64)
    K = np.zeros((8, 8))
    g = 1 / np.sqrt(3)
    for a, b in itertools.product((-g, g), repeat=2):
        dN = np.stack([s[:, 0] * (1 + s[:, 1] * b), s[:, 1] * (1 + s[:, 0] * a)], 1) / 2
        B = np.zeros((3, 8))
        B[0, 0::2], B[1, 1::2] = dN[:, 0], dN[:, 1]
        B[2, 0::2], B[2, 1::2] = dN[:, 1], dN[:, 0]
        K += B.T @ D @ B / 4
    return K


@dataclasses.dataclass
class Top88:
    nelx: int
    nely: int
    nu: float = 0.3
    E0: float = 1.0
    Emin: float = 1e-9

    def __post_init__(self):
        nelx, nely = self.nelx, self.nely
        self.KE = ke88(self.nu)
        self.n_dof = 2 * (nelx + 1) * (nely + 1)
        ex, ey = (a.ravel() for a in np.meshgrid(np.arange(nelx), np.arange(nely), indexing="ij"))
        corners = np.stack(
            [self.node(ex, ey), self.node(ex + 1, ey), self.node(ex + 1, ey + 1),
             self.node(ex, ey + 1)], axis=1,
        )  # fmt: skip
        self.edof = np.stack([2 * corners, 2 * corners + 1], axis=2).reshape(-1, 8)
        self.iK = np.repeat(self.edof, 8, axis=1).ravel()
        self.jK = np.tile(self.edof, (1, 8)).ravel()
        self.ex, self.ey = ex, ey

    def node(self, ix, iy):
        return np.asarray(ix) * (self.nely + 1) + np.asarray(iy)

    def filter_matrix(self, rmin: float) -> tuple[sp.csr_matrix, np.ndarray]:
        r = int(np.ceil(rmin)) - 1
        rows, cols, vals = [], [], []
        for dx, dy in itertools.product(range(-r, r + 1), repeat=2):
            w = max(0.0, rmin - np.hypot(dx, dy))
            jx, jy = self.ex + dx, self.ey + dy
            ok = (jx >= 0) & (jx < self.nelx) & (jy >= 0) & (jy < self.nely) & (w > 0)
            rows.append(np.flatnonzero(ok))
            cols.append(jx[ok] * self.nely + jy[ok])
            vals.append(np.full(int(ok.sum()), w))
        n = self.nelx * self.nely
        H = sp.csr_matrix(
            (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n)
        )
        return H, np.asarray(H.sum(axis=1)).ravel()

    def compliance(self, xPhys, penal, F, fixed) -> tuple[float, np.ndarray]:
        Ee = self.Emin + xPhys**penal * (self.E0 - self.Emin)
        sK = (self.KE.ravel()[None, :] * Ee[:, None]).ravel()
        K = sp.coo_matrix((sK, (self.iK, self.jK)), shape=(self.n_dof,) * 2).tocsc()
        free = np.setdiff1d(np.arange(self.n_dof), fixed)
        U = np.zeros(self.n_dof)
        U[free] = sla.spsolve(K[free][:, free], F[free])
        ue = U[self.edof]
        ce = np.einsum("ij,jk,ik->i", ue, self.KE, ue)
        return float(np.sum(Ee * ce)), ce

    def run(self, F, fixed, volfrac, penal, rmin, max_iter, tol=0.01, bisect_tol=1e-3):
        H, Hs = self.filter_matrix(rmin)
        x = np.full(self.nelx * self.nely, volfrac)
        xPhys = x.copy()
        history = []
        for _ in range(max_iter):
            c, ce = self.compliance(xPhys, penal, F, fixed)
            dc = -penal * (self.E0 - self.Emin) * xPhys ** (penal - 1) * ce
            dc, dv = H @ (dc / Hs), H @ (np.ones_like(x) / Hs)
            l1, l2, move = 0.0, 1e9, 0.2
            while (l2 - l1) / (l1 + l2) > bisect_tol:
                lmid = 0.5 * (l1 + l2)
                xnew = np.clip(
                    x * np.sqrt(-dc / dv / lmid),
                    np.maximum(0.0, x - move),
                    np.minimum(1.0, x + move),
                )
                xPhys = (H @ xnew) / Hs
                if xPhys.sum() > volfrac * x.size:
                    l1 = lmid
                else:
                    l2 = lmid
            change = float(np.abs(xnew - x).max())
            x = xnew
            history.append((c, float(xPhys.mean()), change))
            if change < tol:
                break
        return xPhys.reshape(self.nelx, self.nely), history


def half_mbb_2d(m: Top88) -> tuple[np.ndarray, np.ndarray]:
    """top88's half MBB beam: x fixed on the left edge, y at the bottom-right node, F = -1 in y
    at the top-left node."""
    fixed = np.union1d(2 * m.node(0, np.arange(m.nely + 1)), [2 * m.node(m.nelx, 0) + 1])
    F = np.zeros(m.n_dof)
    F[2 * m.node(0, m.nely) + 1] = -1.0
    return F, fixed


def half_mbb_3d(nelx: int, nely: int, nu: float, plane: str) -> Problem:
    """The same beam as a one-element-thick hex8 slab (h = 1); `plane` strain or stress."""
    p = box((nelx, nely, 1), nu=nu)
    g = p.grid
    ii, jj, kk = np.meshgrid(*[np.arange(n) for n in g.node_shape], indexing="ij")
    nodes = g.node_ids(ii, jj, kk)
    p.supports = [
        Support(nodes[0].ravel(), (True, False, plane == "stress")),  # z only against rigid modes
        Support(nodes[nelx, 0].ravel(), (False, True, False)),
    ]
    if plane == "strain":
        p.supports.append(Support(nodes.ravel(), (False, False, True)))
    p.loads = [Load(nodes[0, nely].ravel(), (0.0, -1.0, 0.0))]
    return p


def mbb_pair(nelx: int, nely: int, nu: float, plane: str) -> tuple[Top88, Problem]:
    """2D model equivalent to the 3D slab: plane strain is plane stress with E', nu'."""
    if plane == "strain":
        E2, nu2 = 1.0 / (1 - nu**2), nu / (1 - nu)
    else:
        assert nu == 0.0, "the slab is plane stress only for nu = 0"
        E2, nu2 = 1.0, 0.0
    return Top88(nelx, nely, nu2, E0=E2, Emin=1e-9 * E2), half_mbb_3d(nelx, nely, nu, plane)


def test_88_line_element_is_the_plane_stress_q4():
    for nu in (0.0, 0.3):
        KE = ke88(nu)
        assert np.abs(KE - q4_stiffness_reference(nu)).max() < 1e-15
        ev = np.linalg.eigvalsh(KE)
        assert np.all(np.abs(ev[:3]) < 1e-15) and ev[3] > 0.1  # 3 rigid modes in 2D


MBB_CASES = [(0.0, "stress"), (0.3, "strain")]


@pytest.mark.parametrize(("nu", "plane"), MBB_CASES)
def test_fe_compliance_matches_the_2d_code_for_any_density(nu, plane):
    m, p = mbb_pair(24, 8, nu, plane)
    F, fixed = half_mbb_2d(m)
    asm = Assembler(p)
    rng = np.random.default_rng(1)
    for _ in range(3):
        x = 0.05 + 0.95 * rng.random((24, 8))
        c2, _ = m.compliance(x.ravel(), 3.0, F, fixed)
        xe = x.reshape(-1)  # (nx, ny, 1) C-order == the 2D element order
        U, _ = LinearSolver("direct").solve(asm.assemble(1e-9 + xe**3 * (1 - 1e-9)), asm.F_free)
        # equal up to the round-off of two sparse direct solves (condition number ~1e6)
        assert float(asm.F_free[:, 0] @ U[:, 0]) == pytest.approx(c2, rel=1e-8)


def compare_with_top88(nelx, nely, nu, plane, rmin, max_iter, volfrac=0.5):
    """(3D Result, 2D (rho, history)) for the half MBB with identical settings."""
    m, p = mbb_pair(nelx, nely, nu, plane)
    F, fixed = half_mbb_2d(m)
    params = RunParams(volfrac=volfrac, penal=3.0, rmin=rmin, max_iter=max_iter, tol=0.01)
    # top88 is plain OC that stops on max change < tol only: compare without the per-cell move
    # damping and the objective-plateau stop (test_default_oc_rules_reach_the_88_line_optimum)
    with mock.patch.multiple(opt, PLATEAU_RTOL=0.0, OC_FLIPS=10**9):
        res3 = optimize(p, dataclasses.replace(params, solver="direct"))
    rho2, hist2 = m.run(F, fixed, volfrac, 3.0, rmin, max_iter, bisect_tol=1e-12)
    return res3, rho2, hist2


def assert_same_run(res3: Result, rho2: np.ndarray, hist2: list) -> None:
    c3 = np.array([h.compliance for h in res3.history])
    c2 = np.array([h[0] for h in hist2])
    assert c3.size == c2.size  # same iteration count (same stopping rule)
    assert np.abs(c3 / c2 - 1).max() < 1e-7
    assert np.abs(res3.rho[:, :, 0] - rho2).max() < 1e-5
    assert abs(res3.history[-1].volume - hist2[-1][1]) < 1e-8


@pytest.mark.parametrize(("nu", "plane"), MBB_CASES)
def test_oc_iterations_match_the_88_line_port(nu, plane):
    res3, rho2, hist2 = compare_with_top88(60, 20, nu, plane, rmin=1.5, max_iter=30)
    assert_same_run(res3, rho2, hist2)
    assert hist2[-1][0] < 0.4 * hist2[0][0]  # it is optimizing, not standing still


@pytest.mark.slow
@pytest.mark.parametrize("rmin", [1.5, 2.5])  # 2.5: the FFT convolution path of the 3D filter
@pytest.mark.parametrize(("nu", "plane"), MBB_CASES)
def test_converged_mbb_matches_the_88_line_port(nu, plane, rmin):
    res3, rho2, hist2 = compare_with_top88(60, 20, nu, plane, rmin=rmin, max_iter=300)
    assert res3.status == "converged"
    assert_same_run(res3, rho2, hist2)


@pytest.mark.slow
@pytest.mark.parametrize(("nu", "plane"), MBB_CASES)
def test_default_oc_rules_reach_the_88_line_optimum(nu, plane):
    # with the OC move damping and the objective-plateau stop (both on by default) the run
    # converges to within 1 % of the compliance top88 reaches with plain OC (in fewer iterations:
    # the plateau stop trades the last fraction of a percent for the slow OC tail)
    m, p = mbb_pair(60, 20, nu, plane)
    F, fixed = half_mbb_2d(m)
    _, hist2 = m.run(F, fixed, 0.5, 3.0, 1.5, 300, bisect_tol=1e-12)
    params = RunParams(volfrac=0.5, penal=3.0, rmin=1.5, max_iter=300, tol=0.01, solver="direct")
    res = optimize(p, params)
    assert res.status == "converged" and len(res.history) < len(hist2)
    assert res.history[-1].compliance == pytest.approx(hist2[-1][0], rel=1e-2)
    assert abs(res.history[-1].volume - 0.5) < 1e-6


# ---- 4. optimizer properties ------------------------------------------------------------------


@pytest.mark.parametrize("heaviside", [False, True])
def test_compliance_and_volume_sensitivities_match_central_differences(heaviside):
    p = cantilever(8, 4, 2)
    params = RunParams(volfrac=0.4, rmin=1.5, solver="direct", heaviside=heaviside)
    model = SimpModel(p, params)
    rng = np.random.default_rng(2)
    x = np.zeros(p.grid.shape)
    x[p.free] = 0.2 + 0.7 * rng.random(int(p.free.sum()))
    r = model.evaluate(model.physical(x), 3.0)
    step, cells = 1e-6, np.argwhere(p.free)  # C-order, the order of x[free]
    for k in rng.choice(model.n_free, 8, replace=False):
        vals = []
        for s in (step, -step):
            xs = x.copy()
            xs[tuple(cells[k])] += s
            rs = model.evaluate(model.physical(xs), 3.0)
            vals.append((rs.compliance, rs.volume))
        dc_fd = (vals[0][0] - vals[1][0]) / (2 * step)
        dv_fd = (vals[0][1] - vals[1][1]) / (2 * step)
        assert r.dc[k] == pytest.approx(dc_fd, rel=1e-5, abs=1e-9 * abs(r.compliance))
        assert r.dv[k] == pytest.approx(dv_fd, rel=1e-5, abs=1e-12)


def mid_loaded_cantilever(nx: int = 24, ny: int = 12, nz: int = 4) -> Problem:
    """x = 0 clamped, total (0, -1, 0) on the line of free-end nodes at mid height: the problem is
    mirror symmetric about y = ny/2 (the load flips sign, compliance does not) and z = nz/2."""
    p = cantilever(nx, ny, nz)
    k = np.arange(nz + 1)
    nodes = p.grid.node_ids(np.full_like(k, nx), np.full_like(k, ny // 2), k).astype(np.int64)
    p.loads = [Load(nodes, (0.0, -1.0, 0.0))]
    return p


@pytest.fixture(scope="module")
def symmetric_runs() -> dict[str, Result]:
    params = RunParams(volfrac=0.3, rmin=1.5, max_iter=150)  # both converge (OC 104, MMA 71)
    return {
        opt: optimize(mid_loaded_cantilever(), dataclasses.replace(params, optimizer=opt))
        for opt in ("oc", "mma")
    }


@pytest.mark.parametrize("optimizer", ["oc", "mma"])
def test_symmetric_problem_gives_a_symmetric_layout_unprompted(symmetric_runs, optimizer):
    res = symmetric_runs[optimizer]  # no symmetry planes requested
    rho = res.rho
    assert res.status == "converged"
    assert np.abs(rho - rho[:, ::-1, :]).max() < 1e-6
    assert np.abs(rho - rho[:, :, ::-1]).max() < 1e-6
    assert abs(res.history[-1].volume - 0.3) < 1e-3
    assert rho.min() >= 0.0 and rho.max() <= 1.0
    c = [h.compliance for h in res.history]
    assert c[-1] < 0.5 * c[0]


def test_oc_and_mma_reach_the_same_compliance(symmetric_runs):
    c_oc = symmetric_runs["oc"].history[-1].compliance
    c_mma = symmetric_runs["mma"].history[-1].compliance
    # different local optima of a non-convex problem: measured MMA +3.2 % over OC here
    assert abs(c_mma / c_oc - 1) < 0.05


def relaxed_von_mises_reference(p: Problem, rho: np.ndarray, penal: float = 3.0) -> np.ndarray:
    """rho^0.5 * solid von Mises at element centers, with the strain recovered from nodal
    displacements by edge differences and Hooke's law written out (not fem.py's B or D)."""
    E, nu = p.material.E, p.material.nu
    asm = Assembler(p)
    xe = rho.ravel()[asm.element_ids]
    Emin = p.material.emin_ratio * E
    U, _ = LinearSolver("direct").solve(asm.assemble(Emin + xe**penal * (E - Emin)), asm.F_free)
    u = np.zeros((p.grid.n_nodes, 3))
    u[asm.node_ids] = asm.expand(U[:, 0]).reshape(-1, 3)
    grad = center_strain(u, p.grid)
    eps = 0.5 * (grad + np.swapaxes(grad, -1, -2))
    lam, mu = E * nu / ((1 + nu) * (1 - 2 * nu)), E / (2 * (1 + nu))
    sigma = lam * np.trace(eps, axis1=-2, axis2=-1)[..., None, None] * np.eye(3) + 2 * mu * eps
    return np.where(p.active, np.sqrt(np.maximum(rho, 0.0)) * von_mises_tensor(sigma), 0.0)


def test_reported_stress_matches_an_independent_recovery():
    p = cantilever(12, 6, 2)
    p.active[4:7, 2:4, :] = False
    res = optimize(p, RunParams(volfrac=0.4, rmin=1.5, max_iter=8, solver="direct"))
    ref = relaxed_von_mises_reference(p, res.rho)
    assert np.abs(res.stress - ref).max() < 1e-8 * ref.max()


@pytest.mark.slow
def test_stress_limit_is_met_at_the_end():
    p = l_bracket(40, 2)
    base = RunParams(volfrac=0.5, rmin=1.5, max_iter=60, optimizer="mma")
    free_run = optimize(p, base)
    s0 = float(relaxed_von_mises_reference(p, free_run.rho).max())
    limit = 0.7 * s0
    res = optimize(p, dataclasses.replace(base, stress_limit=limit, max_iter=120))
    s1 = float(relaxed_von_mises_reference(p, res.rho).max())
    assert s1 <= 1.02 * limit, f"max stress {s1 / limit:.4f} x limit"
    assert abs(res.history[-1].volume - 0.5) < 1e-3
    assert res.history[-1].compliance > free_run.history[-1].compliance  # stress costs stiffness
