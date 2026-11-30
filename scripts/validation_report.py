"""Re-measure the numbers in docs/VALIDATION.md.

    uv run python scripts/validation_report.py            # markdown tables on stdout (~1 min)
    uv run python scripts/validation_report.py --plots    # also docs/img/validation-*.png

All problem set-ups and references come from tests/test_validation.py, so the report and the
tests cannot drift apart.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import platform
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
IMG = ROOT / "docs" / "img"


def load_tests():
    spec = importlib.util.spec_from_file_location(
        "test_validation", ROOT / "tests" / "test_validation.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look the module up
    spec.loader.exec_module(mod)
    return mod


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def element_section(tv) -> str:
    from topop.core.fem import Assembler, hex8_stiffness

    rows = []
    for nu in (0.0, 0.3, 0.49):
        ref = tv.hex8_stiffness_reference(nu)
        rows.append([nu, f"{np.abs(hex8_stiffness(nu) - ref).max() / np.abs(ref).max():.1e}"])
    s = "Hex8 stiffness vs 3x3x3 Gauss quadrature (max abs diff / max entry)\n\n"
    s += table(["nu", "rel. diff"], rows)

    p = tv.box((5, 4, 3), 0.4, (0.2, -0.5, 1.0), 3.0, 0.27, tv.irregular_domain())
    asm = Assembler(p)
    K = asm.assemble(np.full(asm.n_elements, 3.0)).toarray()
    ev = np.linalg.eigvalsh(K)
    R = tv.rigid_modes_reference(asm.node_coords_compressed)
    s += "\n\nUnsupported irregular domain (notch + cavity, 52 elements): "
    s += f"|lambda_1..6| / lambda_max <= {np.abs(ev[:6]).max() / ev[-1]:.1e}, "
    s += f"lambda_7 / lambda_max = {ev[6] / ev[-1]:.2e}, "
    s += f"max |K r| / lambda_max = {np.abs(K @ R).max() / ev[-1]:.1e}\n"

    sigma = np.array([[2.0, 0.3, -0.5], [0.3, -1.0, 0.7], [-0.5, 0.7, 0.5]])
    p = tv.traction_patch_problem(sigma)
    asm, U, u = tv.solve_static(p)
    voigt = sigma[[0, 1, 2, 0, 1, 0], [0, 1, 2, 1, 2, 2]]
    err = np.abs(asm.element_stress(U) - voigt).max() / np.abs(sigma).max()
    s += f"\nTraction patch test, same domain: max stress error / max stress = {err:.1e}\n"

    rows = []
    for nd in (1, 3):
        p = tv.axial_bar(nd)
        _, _, u = tv.solve_static(p)
        g = p.grid
        tip = tv.face_nodes(g, 0, g.nx).ravel()
        ref = 6.0 / 210.0
        hi, lo = tv.face_nodes(g, 1, g.ny).ravel(), tv.face_nodes(g, 1, 0).ravel()
        lat = (u[hi, 1] - u[lo, 1]).mean() / (-0.3 / 210.0)
        rows.append([nd, f"{u[tip, 0].mean() / ref - 1:.1e}", f"{lat - 1:.1e}"])
    s += "\nAxial bar u = FL/(EA), width change -nu eps a (relative errors)\n\n"
    s += table(["elements across", "tip displacement", "contraction"], rows)
    return s


def beam_section(tv, nds=(1, 2, 4, 8, 16)):
    data = {}
    s = ""
    for nu in (0.0, 0.3):
        ref = tv.timoshenko_tip_deflection(10.0, 1.0, 1.0, nu)
        c = [tv.cantilever_compliance(nd, nu, "amg" if nd >= 16 else "direct") for nd in nds]
        data[nu] = (np.array(nds), np.array(c), ref)
        rows = []
        for k, nd in enumerate(nds):
            order = f"{tv.observed_order(*c[k - 2 : k + 1]):.2f}" if k >= 2 else ""
            rich = f"{tv.richardson(c[k - 1], c[k]) / ref:.5f}" if k >= 1 else ""
            rows.append([nd, 10 * nd**3, f"{c[k]:.2f}", f"{c[k] / ref:.4f}", order, rich])
        s += f"\nCantilever 10 x 1 x 1, nu = {nu}, Timoshenko (Cowper kappa) = {ref:.2f}\n\n"
        s += table(
            [
                "elements across",
                "elements",
                "compliance",
                "/ Timoshenko",
                "order",
                "Richardson / T.",
            ],
            rows,
        )
        s += "\n"
    return s, data


def torsion_section(tv, nds=(2, 4, 8, 16)):
    r = [tv.torsion_twist_rate(nd) for nd in nds]
    ref = r[0][1]
    m = [a for a, _ in r]
    rows = []
    for k, nd in enumerate(nds):
        order = f"{tv.observed_order(*m[k - 2 : k + 1]):.2f}" if k >= 2 else ""
        rich = f"{tv.richardson(m[k - 1], m[k]) / ref:.5f}" if k >= 1 else ""
        rows.append([nd, 6 * nd**3, f"{m[k]:.4f}", f"{m[k] / ref:.4f}", order, rich])
    s = f"\nSquare bar torsion, T/(GJ) = {ref:.4f}, J = {tv.saint_venant_J_square(1.0):.6f} s^4\n\n"
    s += table(
        ["elements across", "elements", "twist rate", "/ Saint-Venant", "order", "Richardson / SV"],
        rows,
    )
    return s, (np.array(nds), np.array(m), ref)


def top88_section(tv):
    rows, keep = [], None
    for nu, plane in tv.MBB_CASES:
        for rmin in (1.5, 2.5):
            t0 = time.perf_counter()
            res3, rho2, hist2 = tv.compare_with_top88(60, 20, nu, plane, rmin, 300)
            wall = time.perf_counter() - t0
            c3 = np.array([h.compliance for h in res3.history])
            c2 = np.array([h[0] for h in hist2])
            n = min(c3.size, c2.size)
            rows.append([
                f"plane {plane}, nu {nu}", rmin, f"{len(c3)} / {len(c2)}", f"{c3[-1]:.4f}",
                f"{c2[-1]:.4f}", f"{np.abs(c3[:n] / c2[:n] - 1).max():.1e}",
                f"{np.abs(res3.rho[:, :, 0] - rho2).max():.1e}", f"{wall:.1f}",
            ])  # fmt: skip
            if plane == "strain" and rmin == 1.5:
                keep = (res3.rho[:, :, 0], rho2)
    s = "\nHalf MBB 60 x 20, volfrac 0.5, penal 3, OC, density filter (top88 ft = 2)\n\n"
    s += table(
        ["model", "rmin", "iterations 3D / 2D", "c 3D", "c 2D", "max rel. c diff",
         "max rho diff", "wall s (both)"],
        rows,
    )  # fmt: skip
    return s, keep


def optimizer_section(tv):
    from topop.core.optimize import SimpModel, optimize
    from topop.core.problem import RunParams

    s = ""
    worst = []
    for hv in (False, True):
        p = tv.cantilever(8, 4, 2)
        model = SimpModel(p, RunParams(volfrac=0.4, rmin=1.5, solver="direct", heaviside=hv))
        rng = np.random.default_rng(2)
        x = np.zeros(p.grid.shape)
        x[p.free] = 0.2 + 0.7 * rng.random(int(p.free.sum()))
        r = model.evaluate(model.physical(x), 3.0)
        cells, step, errs = np.argwhere(p.free), 1e-6, []
        for k in rng.choice(model.n_free, 8, replace=False):
            cs = []
            for d in (step, -step):
                xs = x.copy()
                xs[tuple(cells[k])] += d
                cs.append(model.evaluate(model.physical(xs), 3.0).compliance)
            errs.append(abs(r.dc[k] / ((cs[0] - cs[1]) / (2 * step)) - 1))
        worst.append(f"{max(errs):.1e} (heaviside={hv})")
    s += "\nCompliance gradient vs central differences, max rel. error: " + ", ".join(worst) + "\n"

    rows = []
    for opt in ("oc", "mma"):
        t0 = time.perf_counter()
        res = optimize(
            tv.mid_loaded_cantilever(),
            RunParams(volfrac=0.3, rmin=1.5, max_iter=150, optimizer=opt),
        )
        rho = res.rho
        rows.append([
            opt, len(res.history), res.status, f"{res.history[-1].compliance:.4f}",
            f"{res.history[-1].volume:.6f}", f"{np.abs(rho - rho[:, ::-1, :]).max():.1e}",
            f"{np.abs(rho - rho[:, :, ::-1]).max():.1e}", f"{time.perf_counter() - t0:.1f}",
        ])  # fmt: skip
    s += "\nMid-loaded cantilever 24 x 12 x 4, volfrac 0.3, no symmetry planes requested\n\n"
    s += table(
        ["optimizer", "iterations", "status", "compliance", "volume", "max |rho - mirror_y|",
         "max |rho - mirror_z|", "wall s"],
        rows,
    )  # fmt: skip

    p = tv.l_bracket(40, 2)
    base = RunParams(volfrac=0.5, rmin=1.5, max_iter=60, optimizer="mma")
    t0 = time.perf_counter()
    free_run = optimize(p, base)
    s0 = float(tv.relaxed_von_mises_reference(p, free_run.rho).max())
    limit = 0.7 * s0
    res = optimize(p, dataclasses.replace(base, stress_limit=limit, max_iter=120))
    s1 = float(tv.relaxed_von_mises_reference(p, res.rho).max())
    rec = np.abs(res.stress - tv.relaxed_von_mises_reference(p, res.rho)).max() / s1
    s += "\n\nL-bracket 40 x 40 x 2, volfrac 0.5, stress_limit = 0.7 x unconstrained peak\n\n"
    s += table(
        ["run", "iterations", "max relaxed von Mises", "/ limit", "volume", "compliance"],
        [
            ["no limit (MMA)", len(free_run.history), f"{s0:.4f}", f"{s0 / limit:.3f}",
             f"{free_run.history[-1].volume:.5f}", f"{free_run.history[-1].compliance:.3f}"],
            ["limit", len(res.history), f"{s1:.4f}", f"{s1 / limit:.4f}",
             f"{res.history[-1].volume:.5f}", f"{res.history[-1].compliance:.3f}"],
        ],
    )  # fmt: skip
    s += f"\n\nResult.stress vs independent recovery: max diff / peak = {rec:.1e}; "
    s += f"wall {time.perf_counter() - t0:.0f} s\n"
    return s


def plots(beam, torsion, mbb) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    blue, orange, ink, ink2 = "#257de0", "#f47230", "#191919", "#666666"
    plt.rcParams.update({"font.size": 10, "text.color": ink, "axes.labelcolor": ink,
                         "xtick.color": ink2, "ytick.color": ink2, "axes.edgecolor": ink2})  # fmt: skip
    fig, ax = plt.subplots(figsize=(6.4, 4.0), dpi=150)
    nds, c, ref = beam[0.0]
    series = [
        ("cantilever tip deflection (nu = 0)", nds, np.abs(c / ref - 1), blue),
        ("square-bar twist rate", torsion[0], np.abs(torsion[1] / torsion[2] - 1), orange),
    ]
    for label, n, err, col in series:
        ax.loglog(1.0 / n, err, "-o", color=col, lw=2, ms=6, label=label)
    h = np.array([1 / 16, 1 / 2])
    ax.loglog(h, 0.9 * (h / h[0]) ** 2 * series[0][2][-1], "--", color=ink2, lw=1)
    ax.text(h[1] * 0.75, 0.9 * (h[1] / h[0]) ** 2 * series[0][2][-1] * 0.45, "slope 2",
            color=ink2, fontsize=8)  # fmt: skip
    ax.set_xlabel("element size h / section width")
    ax.set_ylabel("relative error vs closed form")
    ax.grid(True, which="major", color="#e6e6e6", lw=0.6)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, loc="lower right")
    ax.set_title("Mesh convergence of the hex8 solver", loc="left")
    fig.tight_layout()
    fig.savefig(IMG / "validation-convergence.png")
    plt.close(fig)

    rho3, rho2 = mbb
    fig, axes = plt.subplots(3, 1, figsize=(6.4, 5.0), dpi=150)
    panels = [(rho2, "independent 2D port of top88 (Q4, plane strain)"),
              (rho3, "top-op 3D (hex8 slab, w fixed)"),
              (np.abs(rho3 - rho2), f"|difference| (max {np.abs(rho3 - rho2).max():.0e})")]  # fmt: skip
    for ax, (img, title) in zip(axes, panels):
        ax.imshow(img.T, origin="lower", cmap="Greys", vmin=0, vmax=1, interpolation="nearest")
        ax.set_title(title, loc="left", fontsize=9)
        ax.set_xticks([])
        ax.set_yticks([])
    fig.tight_layout()
    fig.savefig(IMG / "validation-mbb.png")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--plots", action="store_true", help="write docs/img/validation-*.png")
    args = ap.parse_args()
    sys.path.insert(0, str(ROOT))
    tv = load_tests()
    import numpy
    import scipy

    print(f"python {platform.python_version()}, numpy {numpy.__version__}, scipy {scipy.__version__}, "
          f"{platform.machine()}\n")  # fmt: skip
    print(element_section(tv))
    bs, beam = beam_section(tv)
    print(bs)
    ts, torsion = torsion_section(tv)
    print(ts)
    ms, mbb = top88_section(tv)
    print(ms)
    print(optimizer_section(tv))
    if args.plots:
        plots(beam, torsion, mbb)
        print("wrote", *(str(p.relative_to(ROOT)) for p in sorted(IMG.glob("validation-*.png"))))


if __name__ == "__main__":
    main()
