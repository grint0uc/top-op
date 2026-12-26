"""Problem definition shared by core, server and CLI. Pure numpy. See CLAUDE.md for index conventions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

# Hex8 local node offsets in the order (-,-,-) (+,-,-) (+,+,-) (-,+,-) (-,-,+) (+,-,+) (+,+,+) (-,+,+)
HEX8_OFFSETS = np.array(
    [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
    dtype=np.int64,
)


@dataclass(frozen=True)
class Grid:
    """Regular cubic voxel grid. Element (ix,iy,iz) spans [origin + h*ix, origin + h*(ix+1)] etc."""

    origin: tuple[float, float, float]
    h: float
    shape: tuple[int, int, int]

    @property
    def nx(self) -> int:
        return self.shape[0]

    @property
    def ny(self) -> int:
        return self.shape[1]

    @property
    def nz(self) -> int:
        return self.shape[2]

    @property
    def nel(self) -> int:
        return self.nx * self.ny * self.nz

    @property
    def node_shape(self) -> tuple[int, int, int]:
        return (self.nx + 1, self.ny + 1, self.nz + 1)

    @property
    def n_nodes(self) -> int:
        a, b, c = self.node_shape
        return a * b * c

    @property
    def bounds(self) -> np.ndarray:
        o = np.asarray(self.origin, dtype=np.float64)
        return np.stack([o, o + self.h * np.asarray(self.shape, dtype=np.float64)])

    def node_coords(self) -> np.ndarray:
        """(n_nodes, 3) float64, rows in C-order flat node id order."""
        ii, jj, kk = np.meshgrid(*[np.arange(n) for n in self.node_shape], indexing="ij")
        idx = np.stack([ii.ravel(), jj.ravel(), kk.ravel()], axis=1).astype(np.float64)
        return np.asarray(self.origin, dtype=np.float64) + self.h * idx

    def element_centers(self) -> np.ndarray:
        """(nel, 3) float64, rows in C-order flat element id order."""
        ii, jj, kk = np.meshgrid(*[np.arange(n) for n in self.shape], indexing="ij")
        idx = np.stack([ii.ravel(), jj.ravel(), kk.ravel()], axis=1).astype(np.float64)
        return np.asarray(self.origin, dtype=np.float64) + self.h * (idx + 0.5)

    def element_nodes(self) -> np.ndarray:
        """(nel, 8) int64 full-grid node ids per element, HEX8_OFFSETS order, C-order element ids."""
        ii, jj, kk = np.meshgrid(*[np.arange(n) for n in self.shape], indexing="ij")
        base = np.stack([ii.ravel(), jj.ravel(), kk.ravel()], axis=1)  # (nel, 3)
        corners = base[:, None, :] + HEX8_OFFSETS[None, :, :]  # (nel, 8, 3)
        return np.ravel_multi_index(
            (corners[..., 0], corners[..., 1], corners[..., 2]), self.node_shape
        ).astype(np.int64)

    def node_ids(self, ix, iy, iz) -> np.ndarray:
        return np.ravel_multi_index((ix, iy, iz), self.node_shape)

    def element_ids(self, ix, iy, iz) -> np.ndarray:
        return np.ravel_multi_index((ix, iy, iz), self.shape)

    @classmethod
    def from_bounds(cls, bounds: np.ndarray, elements_along_longest: int, padding: int = 1) -> Grid:
        """Fit a grid around (2,3) bounds; `padding` empty voxels on every side."""
        bounds = np.asarray(bounds, dtype=np.float64)
        extent = bounds[1] - bounds[0]
        h = float(extent.max() / elements_along_longest)
        if not np.isfinite(h) or h <= 0:
            raise ValueError("degenerate bounds")
        n_inner = np.maximum(np.ceil(extent / h - 1e-9).astype(int), 1)
        shape = tuple(int(n + 2 * padding) for n in n_inner)
        # center the model inside the (possibly slightly larger) grid
        slack = h * np.asarray(n_inner) - extent
        origin = bounds[0] - padding * h - slack / 2
        return cls(origin=tuple(float(v) for v in origin), h=h, shape=shape)


@dataclass(frozen=True)
class Material:
    E: float = 1.0
    nu: float = 0.3
    emin_ratio: float = 1e-9  # Emin = emin_ratio * E


@dataclass
class Load:
    nodes: np.ndarray  # int64 full-grid node ids
    force: tuple[float, float, float]  # TOTAL force, split over nodes by `weights`
    case: int = 0
    # TOTAL moment. With `point` = None it acts about the (weighted) node centroid; otherwise both
    # force and moment act at `point` (a remote load: adds (point - centroid) x force).
    moment: tuple[float, float, float] = (0.0, 0.0, 0.0)
    point: tuple[float, float, float] | None = None
    weights: np.ndarray | None = None  # float64 >= 0, one per node; None -> equal split


@dataclass
class Support:
    nodes: np.ndarray  # int64 full-grid node ids
    fix: tuple[bool, bool, bool] = (True, True, True)


@dataclass
class Problem:
    grid: Grid
    active: np.ndarray  # bool (nx,ny,nz)
    passive: np.ndarray  # int8 (nx,ny,nz): 0 free, 1 solid, -1 void
    material: Material = field(default_factory=Material)
    loads: list[Load] = field(default_factory=list)
    supports: list[Support] = field(default_factory=list)

    @property
    def free(self) -> np.ndarray:
        """bool (nx,ny,nz): design variables (active and not passive)."""
        return self.active & (self.passive == 0)

    @property
    def n_active(self) -> int:
        return int(self.active.sum())

    @property
    def n_cases(self) -> int:
        return 1 + max((ld.case for ld in self.loads), default=0)

    def active_node_mask(self) -> np.ndarray:
        """bool (n_nodes,): nodes touched by at least one active element.

        OR of the 8 shifted copies of the zero-padded active mask: ~2 bytes per node, no
        (nel, 8) connectivity table.
        """
        nx, ny, nz = self.grid.shape
        pad = np.pad(np.asarray(self.active, dtype=bool), 1)
        mask = np.zeros(self.grid.node_shape, dtype=bool)
        for dx, dy, dz in HEX8_OFFSETS.tolist():
            mask |= pad[dx : dx + nx + 1, dy : dy + ny + 1, dz : dz + nz + 1]
        return mask.ravel()

    def validate(self) -> list[str]:
        """Return human-readable problems. Empty list == runnable."""
        issues: list[str] = []
        if self.active.shape != self.grid.shape or self.passive.shape != self.grid.shape:
            return ["active/passive shape does not match grid"]
        if self.n_active == 0:
            return ["no active elements (voxelization produced nothing)"]
        if not self.loads:
            issues.append("no loads defined")
        if not self.supports:
            issues.append("no supports defined")
        nm = self.active_node_mask()
        for i, ld in enumerate(self.loads):
            if ld.nodes.size == 0:
                issues.append(f"load {i} resolves to zero nodes")
            elif not nm[ld.nodes].all():
                issues.append(f"load {i} has nodes not attached to active elements")
        for i, sp in enumerate(self.supports):
            if sp.nodes.size == 0:
                issues.append(f"support {i} resolves to zero nodes")
            elif not nm[sp.nodes].all():
                issues.append(f"support {i} has nodes not attached to active elements")
            if not any(sp.fix):
                issues.append(f"support {i} fixes no DOF")
        if self.free.sum() == 0:
            issues.append("no free design elements (everything is passive)")
        if self.supports and self.loads and not issues:
            issues.extend(self._check_rigid_body())
            issues.extend(self._check_lost_force(blocking=True))
        return issues

    def warnings(self) -> list[str]:
        """Non-blocking advice (e.g. part of a load acting on fixed DOFs). Valid problems only."""
        if not self.supports or not self.loads:
            return []
        return self._check_lost_force(blocking=False)

    def fixed_dof_mask(self) -> np.ndarray:
        """bool (3*n_nodes,): DOFs fixed by any support (full-grid numbering)."""
        fixed = np.zeros((self.grid.n_nodes, 3), dtype=bool)
        for sp in self.supports:
            if sp.nodes.size:
                fixed[sp.nodes] |= np.asarray(sp.fix, dtype=bool)
        return fixed.ravel()

    def _check_rigid_body(self) -> list[str]:
        """Supports must block all 6 rigid-body modes, else K is singular and results are garbage."""
        fixed = self.fixed_dof_mask().reshape(-1, 3)
        nodes = np.flatnonzero(fixed.any(axis=1))
        if nodes.size == 0:
            return ["supports fix no DOF"]
        ijk = np.stack(np.unravel_index(nodes, self.grid.node_shape), axis=1)
        xyz = self.grid.h * ijk.astype(np.float64)  # the origin drops out of the centering
        xyz -= xyz.mean(axis=0)
        x, y, z = xyz.T
        zero = np.zeros_like(x)
        # rigid modes restricted to the fixed DOFs: 3 translations + 3 rotations (r x e_k);
        # rotation about x: (0, -z, y); about y: (z, 0, -x); about z: (-y, x, 0)
        rows = np.zeros((nodes.size, 3, 6))
        rows[:, [0, 1, 2], [0, 1, 2]] = 1.0
        rows[:, :, 3:] = np.stack(
            [np.stack([zero, z, -y], 1), np.stack([-z, zero, x], 1), np.stack([y, -x, zero], 1)],
            axis=2,
        )
        rows = rows[fixed[nodes]]
        rank = np.linalg.matrix_rank(rows, tol=1e-9 * max(1.0, float(np.abs(xyz).max())))
        if rank < 6:
            msg = f"supports leave {6 - rank} rigid-body mode(s) free (rank {rank}/6)"
            return [msg + ": fix more directions or a second region"]
        return []

    def _check_lost_force(self, blocking: bool) -> list[str]:
        """Load components on fixed DOFs go straight into the reactions and never load the part.

        blocking=True returns only the fatal cases (no force reaches the part); False only the
        advisory one (more than 1 % of a case's force is lost to the supports).
        """
        fixed = self.fixed_dof_mask().reshape(-1, 3)
        issues: list[str] = []
        for case in range(self.n_cases):
            total = 0.0
            applied = 0.0
            for ld in self.loads:
                if ld.case != case or ld.nodes.size == 0:
                    continue
                fn = np.abs(_nodal(self.grid, ld))  # (n, 3): moments count too
                total += float(fn.sum())
                applied += float((fn * ~fixed[ld.nodes]).sum())
            if total == 0.0:
                if blocking:
                    issues.append(f"load case {case} has zero total force")
            elif applied == 0.0:
                if blocking:
                    issues.append(
                        f"load case {case} acts only on fixed DOFs (nothing loads the part)"
                    )
            elif applied < 0.99 * total and not blocking:
                issues.append(
                    f"load case {case}: {100 * (1 - applied / total):.0f}% of the force acts on "
                    "fixed DOFs and is lost to the supports"
                )
        return issues


def _nodal(grid: Grid, ld: Load) -> np.ndarray:
    from topop.core.loads import load_nodal_forces, node_xyz  # loads imports this module

    try:
        return load_nodal_forces(ld, node_xyz(grid, np.asarray(ld.nodes, dtype=np.int64)))
    except ValueError:  # a moment the nodes cannot carry is reported by the load validation
        f = np.asarray(ld.force, dtype=np.float64)
        return np.broadcast_to(f / ld.nodes.size, (ld.nodes.size, 3))


SolverKind = Literal["auto", "amg", "direct"]
Axis = Literal["x", "y", "z"]
Direction = Literal["+x", "-x", "+y", "-y", "+z", "-z"]


@dataclass(frozen=True)
class SymmetryPlane:
    """Mirror densities about the plane `axis = position` (world units).

    position None -> center of the active region's bounding box. The plane is snapped to the
    nearest element boundary or element center so that mirrored cells land on the grid.
    """

    axis: Axis
    position: float | None = None


@dataclass
class RunParams:
    volfrac: float = 0.3
    penal: float = 3.0
    rmin: float = 2.0  # filter radius in voxels
    max_iter: int = 100
    tol: float = 0.01  # stop when max |delta rho| < tol
    move: float = 0.2
    heaviside: bool = False
    continuation: bool = False  # penal 1 -> penal over the first 20 iterations
    solver: SolverKind = "auto"
    dtype: Literal["float64", "float32"] = "float64"
    memory_cap_bytes: int = 6_000_000_000
    optimizer: Literal["oc", "mma"] = "oc"  # oc: volume constraint only; mma: any constraints
    symmetry: tuple[SymmetryPlane, ...] = ()
    # von Mises stress constraint (same units as E); None -> compliance-only. Forces optimizer=mma.
    stress_limit: float | None = None
    # final p-norm exponent: the constraint starts at min(8, stress_pnorm) and doubles up to this value
    stress_pnorm: float = 64.0
    # Additive-manufacturing overhang filter (Langelaar 2017, 45 deg): build direction, or None.
    overhang: Direction | None = None


@dataclass
class IterationInfo:
    it: int
    compliance: float
    volume: float  # fraction of free elements
    change: float
    t_iter: float
    stress_max: float | None = None  # max element von Mises (when computed)
    constraint: float | None = None  # stress constraint value g <= 0 (when active)
    case_compliance: tuple[float, ...] | None = None  # per load case (compliance is their sum)
    case_stress_max: tuple[float, ...] | None = None  # per load case max von Mises (when computed)


RunStatus = Literal["converged", "max_iter", "cancelled", "error"]


@dataclass
class Result:
    rho: np.ndarray  # (nx,ny,nz) float64, 0 on inactive elements
    history: list[IterationInfo]
    status: RunStatus
    message: str = ""
    stress: np.ndarray | None = None  # (nx,ny,nz) von Mises at element centers, 0 on inactive


# callback(info, rho) -> False to cancel. rho is the physical (filtered/projected) density, full grid.
ProgressCallback = Callable[[IterationInfo, np.ndarray], bool]
