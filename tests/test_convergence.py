"""Stopping rules and per-iteration cost of the optimizer: the objective-plateau stop, OC move
damping of flip-flopping cells, the dropped stress row and per-load-case responses."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from topop.core import optimize as opt
from topop.core.benchmarks import cantilever, cantilever_params
from topop.core.optimize import Responses, StressControl, optimize
from topop.core.problem import Load, RunParams

# ---- objective plateau ------------------------------------------------------------------------


def test_flat_objective_stops_as_converged_before_max_iter():
    # tol so small that the max-change test never fires: only the plateau can stop the run
    p = cantilever(20, 8, 4)
    params = dataclasses.replace(cantilever_params(), max_iter=200, tol=1e-6)
    res = optimize(p, params)
    assert res.status == "converged", res.message
    assert len(res.history) < 200
    assert "objective plateau" in res.message and "cells still change" in res.message
    c = np.array([h.compliance for h in res.history[-opt.PLATEAU_ITERS :]])
    assert (c.max() - c.min()) / c[-1] < opt.PLATEAU_RTOL
    assert abs(res.history[-1].volume - 0.3) < 1e-3
    # the stop costs at most a fraction of a percent against running on to max_iter
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(opt, "PLATEAU_RTOL", 0.0)
        full = optimize(p, params)
    assert full.status == "max_iter" and len(full.history) == 200
    assert res.history[-1].compliance == pytest.approx(full.history[-1].compliance, rel=1e-2)


def _window(c) -> list:
    return [opt.IterationInfo(i + 1, float(v), 0.3, 0.1, 0.0) for i, v in enumerate(c)]


def test_plateau_needs_no_downward_trend():
    # a steady 0.01 %/it decline spreads 0.09 % over the window, under PLATEAU_RTOL, yet 20 more
    # iterations gain 0.2 %: not settled (bike-mount trial: "converged" at change 0.2)
    falling = 1.0 - 1e-4 * np.arange(opt.PLATEAU_ITERS)
    assert (falling.max() - falling.min()) / falling[-1] < opt.PLATEAU_RTOL
    assert not opt._plateau(_window(falling))
    noisy = 1.0 + 4e-4 * (-1.0) ** np.arange(opt.PLATEAU_ITERS)  # flip-flop, no trend
    assert opt._plateau(_window(noisy))
    assert opt._plateau(_window(1.0 - 2e-6 * np.arange(opt.PLATEAU_ITERS)))  # a creep


def test_plateau_message_tells_flip_flop_from_drift():
    p = cantilever(20, 8, 4)
    res = optimize(p, dataclasses.replace(cantilever_params(), max_iter=200, tol=1e-6))
    assert res.status == "converged" and "no downward trend" in res.message
    assert "flip-flop between two values" in res.message and " drift)" in res.message


def test_plateau_waits_for_the_final_penalization():
    p = cantilever(24, 8, 2)
    params = dataclasses.replace(cantilever_params(), max_iter=150, tol=1e-6, continuation=True)
    res = optimize(p, params)
    assert res.status == "converged" and "objective plateau" in res.message
    # penal reaches its final value at iteration CONTINUATION_ITERS + 1; the whole window after
    assert len(res.history) >= opt.CONTINUATION_ITERS + opt.PLATEAU_ITERS


def test_beta_doublings_fit_into_max_iter():
    doublings = int(np.log2(opt.BETA_MAX))
    for max_iter in (100, 150, 250, 400):
        early, late = opt.beta_intervals(max_iter)
        assert early <= late and doublings * late + 1 <= opt.BETA_FINISH * max_iter + 1
    assert opt.beta_intervals(1000) == opt.BETA_EVERY  # long runs keep the full schedule
    assert opt.beta_intervals(20) == (opt.BETA_EVERY_MIN, opt.BETA_EVERY_MIN)


def _betas(monkeypatch) -> list[float]:
    betas: list[float] = []
    orig = opt.SimpModel.evaluate

    def spy(self, *a, **k):
        betas.append(self.beta)
        return orig(self, *a, **k)

    monkeypatch.setattr(opt.SimpModel, "evaluate", spy)
    return betas


def test_plateau_waits_for_the_final_projection(monkeypatch):
    # with heaviside on and the default max_iter=100 the projection finishes (beta = 64) by
    # ~70 % of the run, so a stop rule can fire; the plateau window lies entirely at beta = 64
    betas = _betas(monkeypatch)
    p = cantilever(20, 8, 4)
    params = dataclasses.replace(cantilever_params(), max_iter=100, tol=1e-6, heaviside=True)
    res = optimize(p, params)
    assert res.status == "converged" and "objective plateau" in res.message, res.message
    first = betas.index(opt.BETA_MAX) + 1  # first iteration at the final projection
    assert first <= opt.BETA_FINISH * params.max_iter + 1
    assert len(res.history) >= first + opt.PLATEAU_ITERS - 1


def test_short_run_says_the_projection_is_unfinished(monkeypatch):
    betas = _betas(monkeypatch)
    p = cantilever(16, 6, 2)
    params = dataclasses.replace(cantilever_params(), max_iter=30, heaviside=True)
    res = optimize(p, params)
    assert res.status == "max_iter" and betas[-1] < opt.BETA_MAX
    assert f"projection unfinished (beta={betas[-1]:g} of 64)" in res.message
    plain = optimize(p, dataclasses.replace(params, heaviside=False))
    assert "projection" not in plain.message


def test_mma_projection_run_survives_the_fitted_beta_doublings():
    # MMA's move shrinks with beta like OC's: at the full move the doublings to beta 16-64 within
    # 100 iterations threw the design around until the stiffness matrix was singular
    p = cantilever(16, 6, 2)
    params = dataclasses.replace(cantilever_params(), max_iter=100, optimizer="mma", heaviside=True)
    res = optimize(p, params)
    c = np.array([h.compliance for h in res.history])
    assert len(c) == 100 and np.isfinite(c).all()
    assert "projection unfinished" not in res.message
    assert c[-1] < 0.15 * c[0] and abs(res.history[-1].volume - 0.3) < 5e-3


# ---- OC move damping --------------------------------------------------------------------------


def test_oc_damps_cells_that_flip_flop_at_the_move_limit():
    # the overhang filter makes cells at the print front alternate between their move bounds, so
    # without damping the max change sits at the move limit (0.2) for the whole run
    p = cantilever(20, 6, 8)
    params = dataclasses.replace(cantilever_params(), max_iter=60, overhang="+z")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(opt, "OC_FLIPS", 10**9)  # damping off
        plain = optimize(p, params)
    res = optimize(p, params)
    assert min(h.change for h in plain.history[-10:]) > 0.9 * params.move  # pinned
    assert max(h.change for h in res.history[-10:]) < 0.8 * params.move
    assert res.history[-1].compliance <= 1.005 * plain.history[-1].compliance
    assert abs(res.history[-1].volume - 0.3) < 1e-3


# ---- dropped stress row -----------------------------------------------------------------------


def fake(g: float, n: int = 4) -> Responses:
    """Responses whose stress row is g for ck = 1 (stress_max == p-norm) and limit 1."""
    z = np.zeros(n)
    return Responses(1.0, z, 0.5, z, np.zeros((1, n)), 1.0 + g, stress_pnorm=1.0 + g)


def test_stress_row_drop_and_resume_schedule():
    warm, k = opt.STRESS_WARMUP, opt.STRESS_DROP_ITERS
    ctl = StressControl(RunParams(stress_limit=1.0), 4)
    ctl.max_iter = 60

    def it(g: float) -> bool:
        ctl.begin(1.0)
        return ctl.observe(fake(g))

    assert all(it(-0.9) for _ in range(warm))  # warm-up: always with the gradient
    assert [it(-0.5) for _ in range(k)] == [True] * (k - 1) + [False]
    assert ctl.dropped and ctl.move() == pytest.approx(0.2)  # the normal move, not 0.1
    assert any("constraint inactive" in n for n in ctl.notes)
    assert not it(-0.25)  # hysteresis: stays dropped between -0.3 and -0.2
    assert it(-0.15) and not ctl.dropped  # back as soon as g > -0.2
    assert ctl.move() == pytest.approx(opt.STRESS_MOVE[0])
    assert [it(-0.5) for _ in range(k)] == [True] * (k - 1) + [False]
    assert it(0.3) and ctl.move() == pytest.approx(opt.STRESS_MOVE[1])  # active again
    assert ctl.observe(fake(-0.9))  # a second observe in the same iteration changes nothing
    while ctl.it < ctl.max_iter - k:
        it(-0.9)
    assert ctl.dropped
    # the last STRESS_DROP_ITERS steps always see the stress gradient
    assert [it(-0.9) for _ in range(k)] == [True] * k


def test_dropped_rows_skip_the_adjoint_and_keep_the_design_feasible(monkeypatch):
    p = cantilever(24, 8, 2)
    base = RunParams(volfrac=0.4, rmin=1.5, max_iter=60, optimizer="mma")
    s0 = float(optimize(p, base).stress.max())
    calls = []
    orig = opt.SimpModel.stress_gradient

    def counted(self, r):
        calls.append(r)
        return orig(self, r)

    monkeypatch.setattr(opt.SimpModel, "stress_gradient", counted)
    limit = 3.0 * s0
    res = optimize(p, dataclasses.replace(base, stress_limit=limit, max_iter=50))
    n = len(res.history)
    assert n == 50
    assert len(calls) < 0.5 * n  # adjoint skipped on most iterations
    k = opt.STRESS_DROP_ITERS
    assert len(calls) >= opt.STRESS_WARMUP + k  # warm-up, the drop window and the final steps
    assert "constraint inactive" in res.message
    assert all(h.constraint is not None for h in res.history)
    assert all(h.constraint < opt.STRESS_DROP_G for h in res.history[opt.STRESS_WARMUP :])
    assert float(res.stress.max()) <= limit
    assert abs(res.history[-1].volume - 0.4) < 1e-3
    # an active constraint never drops: every iteration pays for its gradient
    calls.clear()
    tight = optimize(p, dataclasses.replace(base, stress_limit=1.1 * s0, max_iter=30))
    assert len(calls) == len(tight.history) == 30
    assert "constraint inactive" not in tight.message


def test_dropped_row_resumes_when_stress_rises_and_never_ends_the_run_unchecked(monkeypatch):
    # heaviside: each beta doubling sharpens the design and raises the stress, so a row dropped
    # in a quiet stretch has to come back and pull the design under the limit again
    p = cantilever(24, 8, 2)
    base = RunParams(volfrac=0.4, rmin=1.5, max_iter=60, optimizer="mma")
    limit = 1.3 * float(optimize(p, base).stress.max())
    calls = []
    orig = opt.SimpModel.stress_gradient

    def counted(self, r):
        calls.append(r)
        return orig(self, r)

    monkeypatch.setattr(opt.SimpModel, "stress_gradient", counted)
    seen = []  # adjoint calls so far, after each iteration
    params = dataclasses.replace(base, stress_limit=limit, max_iter=250, heaviside=True)
    res = optimize(p, params, callback=lambda info, xp: seen.append(len(calls)))
    grad = np.diff([0, *seen]) > 0  # iteration's step used the stress gradient
    g = np.array([h.constraint for h in res.history])
    assert not grad.all() and "constraint inactive" in res.message
    resumed = [i for i in range(1, len(grad)) if grad[i] and not grad[i - 1]]
    assert any(g[i] > 0 for i in resumed)  # the stress rose past the limit while dropped
    assert res.status == "converged" and len(res.history) < params.max_iter
    assert grad[-1]  # the run never stops on a step that ignored the stress row
    assert float(res.stress.max()) <= limit * (1 + opt.STRESS_FEAS_TOL)


# ---- per load case ----------------------------------------------------------------------------


def test_per_case_compliance_and_stress_in_every_iteration():
    p = cantilever(16, 6, 2)
    top = p.grid.node_ids(*np.meshgrid(16, 6, range(3), indexing="ij")).ravel()
    p.loads.append(Load(top, (0.0, 0.0, 0.5), case=1))
    res = optimize(p, dataclasses.replace(cantilever_params(), max_iter=6))
    for h in res.history:
        assert len(h.case_compliance) == len(h.case_stress_max) == 2
        assert sum(h.case_compliance) == pytest.approx(h.compliance, rel=1e-12)
        assert max(h.case_stress_max) == pytest.approx(h.stress_max, rel=1e-12)
        assert min(h.case_compliance) > 0
    # the first iteration (uniform start) of each case alone gives the same numbers
    for case in (0, 1):
        q = cantilever(16, 6, 2)
        q.loads = [dataclasses.replace(ld, case=0) for ld in p.loads if ld.case == case]
        one = optimize(q, dataclasses.replace(cantilever_params(), max_iter=1)).history[0]
        first = res.history[0]
        assert first.case_compliance[case] == pytest.approx(one.compliance, rel=1e-6)
        assert first.case_stress_max[case] == pytest.approx(one.stress_max, rel=1e-6)
        assert one.case_compliance == pytest.approx((one.compliance,), rel=1e-12)
