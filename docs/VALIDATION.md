# Validation

This page shows what has been checked about the numbers top-op produces, how it was checked, and
what has not been checked. Every check here is a test in `tests/test_validation.py`.
`scripts/validation_report.py` measures the tables again using the same set-ups as the tests:

```
uv run pytest -q tests/test_validation.py              # 22 fast tests, ~9 s
uv run pytest -q tests/test_validation.py -m slow      # 6 more, ~50 s
uv run python scripts/validation_report.py --plots     # the tables below + docs/img/validation-*.png
```

Each reference is one of three kinds:

- a closed-form result, with its source named;
- an independent implementation written in the test file with plain numpy, sharing no code with
  `topop.core.fem`, `filters` or `optimize`;
- a property that any correct code must have.

No reference number is copied from a paper. Where a published method was ported (the 88-line
code), the port runs inside the test, and its own correctness is checked first.

Measured on a shared 4-vCPU x86_64 Linux container (Python 3.13.18, numpy 2.5.3, scipy 1.18.1),
2026-11-30. Wall times vary by up to ~2x under load; all other numbers are deterministic to the
digits shown.

## Summary

| what | reference | measured | test tolerance |
|---|---|---|---|
| Hex8 element stiffness | own Gauss quadrature | 8e-16 relative | 1e-13 |
| Rigid-body modes, unsupported part | 6 translations/rotations | 6 zero eigenvalues (3e-16), 7th at 7e-3 | 1e-12 / 1e-3 |
| Patch test (uniform stress, irregular part) | exact | stress error 3e-14 | 1e-12 |
| Axial bar u = FL/EA, Poisson contraction | exact | 3e-14 | 1e-11 |
| Cantilever tip deflection, nu = 0 | Timoshenko beam | 0.998 at 16 elements across; extrapolated 0.99999 | extrapolated within 0.1 % |
| Cantilever, nu = 0.3 | Timoshenko beam | extrapolated 0.9931 (clamp effect, see below) | -2 % ... 0 |
| Square-bar torsion | Saint-Venant J = 0.1406 s^4 | 0.9966 at 16 across; extrapolated 0.9999 | extrapolated within 0.1 % |
| Convergence rate | O(h^2) energy error | observed order 1.87-1.96 | 1.6 ... 2.4 |
| Global equilibrium (forces, moments) | sum = 0 | < 1e-10 | 1e-10 / 1e-9 |
| Whole OC run vs independent 88-line port | same algorithm | same iteration count, compliance within 5e-9, densities within 5e-7 | 1e-7 / 1e-5 |
| Compliance gradient | central differences | 1.5e-6 relative | 1e-5 |
| Symmetric load case, no symmetry imposed | mirror symmetric | 2.5e-10 | 1e-6 |
| Volume constraint | volfrac | 0.300000 (OC and MMA) | 1e-3 |
| MMA vs OC final compliance | each other | MMA +3.2 % | 5 % |
| Reported von Mises stress | own stress recovery | 1.3e-12 relative | 1e-8 |
| Stress limit at the end of a run | limit | 1.0008 x limit | 1.02 x |

## 1. Element and assembly

**Element stiffness.** The test builds the 8-node brick stiffness again from scratch: its own
trilinear shape functions in the node order given in CLAUDE.md, its own isotropic D from the Lamé
constants, and 3x3x3 Gauss-Legendre points. The integrand is a polynomial of degree 2 per axis, so
2x2x2 points are already exact. `fem.hex8_stiffness` agrees with it to round-off:

| nu | max diff / max entry |
|---|---|
| 0.0 | 5.0e-16 |
| 0.3 | 8.3e-16 |
| 0.49 | 6.7e-16 |

**Rigid-body modes.** The test assembles the stiffness of an irregular part with no supports at all
(52 voxels, h = 0.4, a notch and a closed internal cavity, origin off zero, E = 3). It has exactly
six zero eigenvalues (at most 3.3e-16 x lambda_max). The seventh, a real deformation mode, sits at
7.0e-3 x lambda_max. The test builds u = t + w x X for the three translations and three rotations
independently, and K u vanishes for all six (3.3e-16 x lambda_max).

**Patch test, through the whole pipeline.** On the same irregular part, every boundary face
carries the consistent nodal forces of a uniform, fully populated stress tensor. Each face splits
the force sigma n h^2 equally over its 4 corners, which is exact for bilinear faces. The part is
held by a 3-2-1 support (statically determinate, no restraint), and the problem is solved with
`Problem` / `Load` / `Support` / `Assembler` / `LinearSolver`. Results:

- The element stresses equal the applied tensor to 2.8e-14 (relative).
- The displacement equals the strain from Hooke's law, written out in the test, times x plus a
  rigid motion, to 1e-12.
- All reactions are zero.

The displacement check matters: under traction loading the stress alone is fixed by equilibrium,
so a wrong E or nu would still pass the stress check. It would not pass the displacement check.

**Axial bar.** A bar on rollers with a consistent end traction. The tip displacement F L / (E A)
and the width change -nu (F / EA) a are exact for 1 and 3 elements across the section (relative
error 2e-15 and 3e-14).

**Equilibrium.** On a 4-across cantilever, reactions plus applied loads give zero total force
(< 1e-10) and zero total moment (< 1e-9). Reactions are zero at every unsupported node.

## 2. Beams and bars against closed-form results

![relative error vs element size, log-log, both lines parallel to slope 2](img/validation-convergence.png)

**Cantilever.** Square section d x d (d = 1), length L = 10 d, E = 1, P = 1. The x = 0 face is
fully clamped. The end load is a uniform shear traction with consistent nodal weights, so every
mesh sees the same load. The reference is the Timoshenko beam:

delta = P L^3 / (3 E I) + P L / (kappa G A)

with Cowper's (1966) kappa = 10 (1 + nu) / (12 + 11 nu) for a rectangle. The table reports the
compliance F . u, which for P = 1 is the load-weighted mean tip deflection.

For a displacement-based finite element model on nested meshes, the compliance must grow
monotonically towards the exact value from below. The FE model is too stiff, never too soft. It
does, at the second order expected for trilinear bricks. "Richardson" is the order-2
extrapolation from that row and the row above it.

nu = 0, Timoshenko = 4024.00:

| elements across | elements | compliance | / Timoshenko | observed order | Richardson / T. |
|---|---|---|---|---|---|
| 1 | 10 | 2680.00 | 0.6660 | | |
| 2 | 80 | 3573.33 | 0.8880 | | 0.96201 |
| 4 | 640 | 3900.81 | 0.9694 | 1.45 | 0.99651 |
| 8 | 5 120 | 3992.48 | 0.9922 | 1.84 | 0.99976 |
| 16 | 40 960 | 4016.10 | 0.9980 | 1.96 | 0.99999 |

nu = 0.3, Timoshenko = 4030.60:

| elements across | elements | compliance | / Timoshenko | observed order | Richardson / T. |
|---|---|---|---|---|---|
| 1 | 10 | 2591.19 | 0.6429 | | |
| 2 | 80 | 3503.16 | 0.8691 | | 0.94456 |
| 4 | 640 | 3859.44 | 0.9575 | 1.36 | 0.98700 |
| 8 | 5 120 | 3964.59 | 0.9836 | 1.76 | 0.99232 |
| 16 | 40 960 | 3993.26 | 0.9907 | 1.87 | 0.99311 |

With nu = 0 the converged 3D answer is the beam-theory answer to 1e-5. With nu = 0.3 it settles
0.7 % below beam theory. That gap is real 3D physics, not a discretization error: the fully
clamped face stops the Poisson contraction that beam theory ignores. The test therefore asserts
"within 0.5 %" for nu = 0 (fast, meshes up to 8 across) and "between -2 % and 0" for nu = 0.3.

**Rule of thumb for users:** with 4 voxels across a bending member, the solid-part deflection is
about 3-4 % too stiff. With 8 across, about 1 %.

**Torsion.** A 1 x 1 square bar of length 6, clamped at x = 0, with torque T = 1 applied at the free
end as in-plane nodal forces. The twist rate is measured between L/3 and 2L/3, away from the
warping restraint at both ends. The reference is Saint-Venant torsion:

theta' = T / (G J), with J = s^4 / 3 (1 - 192 / pi^5 sum_{n odd} tanh(n pi / 2) / n^5) = 0.140577 s^4

(Timoshenko & Goodier, *Theory of Elasticity*, sec. 109; 50 terms of the series in the test).

| elements across | elements | twist rate | / Saint-Venant | observed order | Richardson / SV |
|---|---|---|---|---|---|
| 2 | 48 | 15.6002 | 0.8435 | | |
| 4 | 384 | 17.5775 | 0.9504 | | 0.98602 |
| 8 | 3 072 | 18.2482 | 0.9866 | 1.56 | 0.99873 |
| 16 | 24 576 | 18.4321 | 0.9966 | 1.87 | 0.99990 |

The iterative solver (geometric multigrid CG, rtol 1e-10) matches the direct solver to 1e-8 on the
8-across cantilever. The 16-across rows use the iterative solver.

## 3. The optimizer against an independent port of the 88-line code

![2D port, top-op 3D and their difference: the same layout](img/validation-mbb.png)

The test file contains a compact numpy port of the classic 2D SIMP code (Andreassen, Clausen,
Schevenels, Lazarov, Sigmund, "Efficient topology optimization in MATLAB using 88 lines of code",
*Struct. Multidisc. Optim.* 43, 2011). It includes the closed-form Q4 element matrix, SIMP with
Emin = 1e-9, the density filter (ft = 2) and the OC bisection. The port is checked first: its Q4
matrix equals an independent 2x2 Gauss-point Q4 to 1e-15 and has exactly 3 rigid modes.

**What is actually comparable.** A 2D code and a 3D code solve different problems in general. They
solve *exactly* the same one in two cases. Take a hex8 slab one element thick, with every
in-plane load and support repeated on both faces:

- **Every out-of-plane displacement w fixed:** plane strain. This is the Q4 model with
  E' = E / (1 - nu^2) and nu' = nu / (1 - nu).
- **nu = 0 and w free:** plane stress. w decouples and is zero.

The 3D density filter on one layer is the 2D cone filter. With the port's bisection tightened from
the original 1e-3 to 1e-12, both codes run the same iteration. So the comparison is
iteration-by-iteration, not "the pictures look alike".

Half MBB beam, 60 x 20, volfrac 0.5, penal 3, OC, tol 0.01, run to convergence:

| model | rmin | iterations 3D / 2D | final c 3D | final c 2D | max rel. c diff, any iteration | max density diff | wall s (both) |
|---|---|---|---|---|---|---|---|
| plane stress, nu 0 | 1.5 | 192 / 192 | 219.0056 | 219.0056 | 5.1e-09 | 5.2e-07 | 7.8 |
| plane stress, nu 0 | 2.5 | 219 / 219 | 241.7777 | 241.7777 | 4.4e-09 | 5.3e-09 | 8.4 |
| plane strain, nu 0.3 | 1.5 | 117 / 117 | 198.9698 | 198.9698 | 4.4e-09 | 6.8e-08 | 2.8 |
| plane strain, nu 0.3 | 2.5 | 151 / 151 | 216.0038 | 216.0038 | 3.8e-09 | 1.1e-08 | 3.6 |

rmin 2.5 exercises the FFT convolution path of the 3D filter (used for rmin > 2), and rmin 1.5
exercises the direct convolution path. A fast test compares the first 30 iterations, and a slow
test compares complete runs.

For any random density field, the FE compliance of the two codes also agrees to the round-off of
two sparse direct solves (asserted at 1e-8).

The 2D numbers are not the ones printed in the 2011 paper. That paper's examples use other
settings, such as the sensitivity filter, and these tests never compare against printed figures.

## 4. Optimizer properties

**Gradients.** On a random design, dc/dx and dV/dx from `SimpModel.evaluate` agree with central
finite differences (step 1e-6) to at most 7.2e-7 relative without projection and 1.5e-6 with the
Heaviside projection on. Tolerance: 1e-5.

**Symmetry without being told.** A cantilever (24 x 12 x 4, volfrac 0.3) is loaded on the
mid-height line of its free end, which makes the problem mirror symmetric about y and z. With no
symmetry planes set, and with the default solver, both optimizers return layouts that are mirror
symmetric to round-off:

| optimizer | iterations | status | compliance | volume | max \|rho - mirror_y\| | max \|rho - mirror_z\| |
|---|---|---|---|---|---|---|
| OC | 104 | converged | 47.1660 | 0.300000 | 3.1e-11 | 1.3e-10 |
| MMA | 71 | converged | 48.6790 | 0.300000 | 2.3e-10 | 2.5e-10 |

**OC vs MMA.** On this problem the two optimizers converge to different local optima, and MMA ends
3.2 % higher. Compliance minimization is non-convex, so neither result is "the" optimum. The test
allows 5 %. The `symmetry` option, which forces mirror symmetry, is tested separately in
`tests/test_symmetry.py`.

**Reported stress.** The test recovers the stress independently: the strain at the element center
comes from nodal-displacement edge differences, Hooke's law is written out, and von Mises comes from
the deviator. `Result.stress` (relaxed: sqrt(rho) x solid von Mises, see `docs/STRESS.md`) matches
this recovery to 1.3e-12 of the peak.

**Stress limit met.** L-bracket 40 x 40 x 2, volfrac 0.5, rmin 1.5. stress_limit is set to 0.7 x
the peak stress of an unconstrained MMA run. Stresses are measured by the independent recovery
above.

| run | iterations | max relaxed von Mises | / limit | volume | compliance |
|---|---|---|---|---|---|
| no limit (MMA) | 60 | 0.6993 | 1.429 | 0.50000 | 85.589 |
| stress_limit | 120 | 0.4899 | 1.0008 | 0.49993 | 92.110 |

The volume is held, the peak is cut by 30 %, and stiffness pays for it (+7.6 % compliance). The
p-norm only approximates the maximum, so the limit is met to within a fraction of a percent, not
exactly. The test allows 2 % over. Harder cases (near-infeasible limits, coarser meshes) end
further above the limit. The measurements are in `docs/STRESS.md`. In one run made while writing
this page (not a test), a 20 x 20 x 2 L-bracket at the same settings ended at 1.31 x the limit
after 100 iterations. At that resolution the re-entrant corner is only a few voxels wide.

## Known limitations

These hold for every result top-op produces. None of them is shown away by the tests above.

- **Not a substitute for verification.** Check every design in a qualified FE tool, on the real
  geometry and with the real loads and material data, before you make or use it. Treat top-op
  results as concept geometry.
- **Voxel staircase.** The part, loads and supports live on a cubic voxel grid. Curved and slanted
  surfaces become staircases. Stresses at those surfaces, at re-entrant corners and at point-like
  loads or supports are not reliable: they are mesh-dependent and singular in the limit. The
  stress constraint controls a smoothed (p-norm, element-center) measure, not a certified peak
  stress.
- **Coarse resolution stiffens.** With few voxels across a member, bending stiffness is
  overestimated: about 3-4 % at 4 across and 1 % at 8 across (tables above). Thin members in an
  optimized layout are often only 2-3 voxels thick.
- **Linear elastic, small deformations, isotropic, static.** There is no plasticity, contact,
  large displacement, anisotropy (for example printed or fibre materials), dynamics or thermal
  load.
- **No buckling, fatigue or fracture checks.** Slender optimized members can buckle well below the
  stress limit.
- **Grey and intermediate densities.** SIMP penalizes intermediate densities but does not remove
  them. What you export is a thresholded surface of a density field. Its stiffness differs from the
  optimizer's compliance, and the stiffness of the exported STL is not validated here.
- **Local optima.** Results depend on the optimizer, filter radius, start design and solver
  tolerance. Different settings give different valid designs (OC vs MMA above: 3.2 %).
- **Units are whatever the input is in.** Nothing checks that E, the loads and the geometry use
  consistent units.
- **The checks are on regular, mostly box-shaped domains.** Imported meshes add voxelization error.
  `tests/test_voxelize.py` and `tests/test_selection.py` test that error. It is not quantified as a
  stress or stiffness error on this page.
