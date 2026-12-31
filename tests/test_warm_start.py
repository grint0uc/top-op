"""Warm-started re-runs: coarse-to-fine resampling (optimize.resample_density) and
Session.run(warm_start=...) choosing a compatible previous run."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np
import pytest
import trimesh

from topop.agent import Session
from topop.core.benchmarks import cantilever
from topop.core.optimize import optimize, resample_density
from topop.core.problem import Grid, RunParams
from topop.server.schemas import LoadSpec, ProjectIn, SupportSpec


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(d))
    return d


def test_resample_density_is_trilinear_in_world_coordinates():
    coarse = Grid((0.0, 0.0, 0.0), 2.0, (4, 3, 2))
    fine = Grid((0.0, 0.0, 0.0), 1.0, (8, 6, 4))
    ix = np.arange(4)[:, None, None] * np.ones((4, 3, 2))
    rho = 0.1 + 0.2 * ix  # linear in x: centers at 1, 3, 5, 7
    active = np.ones(coarse.shape, dtype=bool)
    out = resample_density(rho, coarse, active, fine, 0.3)
    x = 0.5 + np.arange(8)  # fine centers
    expect = np.clip(0.1 + 0.2 * (x - 1.0) / 2.0, 0.1, 0.7)  # clamped beyond the outer centers
    assert out.shape == fine.shape
    assert np.allclose(out[:, 2, 1], expect)
    # inactive old cells do not dilute their neighbours; nothing nearby -> fill
    active[3] = False
    out = resample_density(rho, coarse, active, fine, 0.3)
    assert np.allclose(out[:5, 2, 1], expect[:5])
    assert np.allclose(out[5:7, 2, 1], 0.5) and out[7, 2, 1] == 0.3  # next to cell 2 only
    far = Grid((100.0, 0.0, 0.0), 1.0, (2, 2, 2))
    assert np.all(resample_density(rho, coarse, active, far, 0.3) == 0.3)


@pytest.mark.slow
def test_warm_fine_run_stops_earlier_than_a_cold_one():
    params = RunParams()
    coarse = cantilever(20, 8, 6)
    rc = optimize(coarse, params)
    fine = cantilever(40, 16, 12)
    world = dataclasses.replace(coarse.grid, h=2 * fine.grid.h)  # same box, half the cells
    x0 = resample_density(rc.rho, world, coarse.active, fine.grid, params.volfrac)
    cold = optimize(fine, params)
    warm = optimize(fine, params, x0=x0)
    # measured: cold 100 its (max_iter) c=21.46, warm 76 its (converged) c=21.11
    assert warm.status == "converged"
    assert len(warm.history) < 0.85 * len(cold.history)
    assert warm.history[-1].compliance < 1.01 * cold.history[-1].compliance


def _project(tmp_path: Path, s: Session, n: int) -> str:
    box = trimesh.creation.box(extents=(40.0, 10.0, 10.0))
    box.apply_translation([20.0, 0.0, 5.0])
    box.export(tmp_path / "beam.stl")
    mesh = s.load_mesh(tmp_path / "beam.stl")
    body = {
        "design_mesh": {"mesh_id": mesh.id},
        "grid": {"elements_along_longest": n},
        "params": {"max_iter": 150, "rmin": 1.5},
    }
    pid = s.create_project(ProjectIn.model_validate(body)).id
    wall = {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}
    s.add_support(pid, SupportSpec.model_validate({"id": "", "selection": wall}))
    tip = {"kind": "plane", "point": [40, 0, 0], "normal": [1, 0, 0]}
    s.add_load(pid, LoadSpec.model_validate({"id": "", "selection": tip, "force": [0, 0, -1]}))
    return pid


def test_auto_warm_starts_only_from_a_compatible_converged_run(tmp_path):
    s = Session()
    pid = _project(tmp_path, s, 12)
    smoke = s.run(pid, max_iter=3)
    assert smoke.outcome == "max_iter"
    assert s.warm_source(s.get_project(pid)) is None  # a smoke test is no start
    first = s.run(pid)
    assert first.outcome == "converged", first.message
    again = s.run(pid, warm_start="auto")  # identical set-up: cold, so the same result
    assert "warm-started" not in again.message
    assert again.history[-1].compliance == pytest.approx(first.history[-1].compliance)
    s.set_grid(pid, elements_along_longest=16)
    finer = s.run(pid, warm_start="auto", max_iter=5)
    assert f"warm-started from run {again.id}" in finer.message  # the newest one
    assert finer.stats.nx > first.stats.nx
    cold = s.run(pid, warm_start="off", max_iter=5)
    assert "warm-started" not in cold.message
    # the warm run starts from the coarse layout, not from uniform density
    assert finer.history[0].compliance < 0.8 * cold.history[0].compliance
    # a changed load: the old layout is a bad start, so auto runs cold
    tip = {"kind": "plane", "point": [40, 0, 0], "normal": [1, 0, 0]}
    s.add_load(pid, LoadSpec.model_validate({"id": "", "selection": tip, "force": [0, 1, 0]}))
    assert s.warm_source(s.get_project(pid)) is None
    # an explicit run id is used as given
    forced = s.run(pid, max_iter=2, warm_start=first.id)
    assert f"warm-started from run {first.id}" in forced.message
    with pytest.raises(ValueError, match="no density result"):
        s.run(pid, warm_start=s.store.new_run(s.get_project(pid), None, None).info.id)


@pytest.mark.slow
def test_warm_coarse_to_fine_session_run_takes_fewer_iterations(tmp_path):
    s = Session()
    pid = _project(tmp_path, s, 24)
    coarse = s.run(pid)
    assert coarse.outcome == "converged"
    s.set_grid(pid, elements_along_longest=36)
    warm = s.run(pid, warm_start="auto")
    cold = s.run(pid, warm_start="off")
    # measured (38x11x11): warm 51 its, c=84.2; cold 117 its, c=89.9
    assert f"warm-started from run {coarse.id}" in warm.message
    assert len(warm.history) < 0.7 * len(cold.history)
    assert warm.history[-1].compliance < 1.02 * cold.history[-1].compliance


def test_identical_rerun_repeats_the_start_of_the_run_it_matches(tmp_path, data_dir):
    s = Session()
    pid = _project(tmp_path, s, 12)
    coarse = s.run(pid)
    assert coarse.outcome == "converged", coarse.message
    s.set_grid(pid, elements_along_longest=16)
    assert s.warm_origin(coarse.id) is None  # Session.run default: cold
    warm = s.run(pid, warm_start="auto")
    assert warm.outcome == "converged", warm.message
    assert s.warm_origin(warm.id) == coarse.id
    # the same set-up again: the matching (newest) run was warm-started from `coarse`, so this
    # one is too, and gives the same part
    again = s.run(pid, warm_start="auto")
    assert s.warm_origin(again.id) == coarse.id
    assert f"warm-started from run {coarse.id}" in again.message
    assert again.history[-1].compliance == pytest.approx(warm.history[-1].compliance)
    assert len(again.history) == len(warm.history)
    # persisted next to the run: a new process knows it too
    assert Session().warm_origin(again.id) == coarse.id
    # back to the coarse grid: `coarse` has this very set-up and ran cold, so this runs cold
    # too (not warm from the newer fine runs) and repeats `coarse`
    s.set_grid(pid, elements_along_longest=12)
    assert s.warm_source(s.get_project(pid)) is None
    s.set_grid(pid, elements_along_longest=16)
    assert s.warm_source(s.get_project(pid)).info.id == coarse.id
    # auto: a source whose result is gone falls back to a cold start instead of failing
    (data_dir / "runs" / f"{coarse.id}.npz").unlink()
    s.store._results.clear()
    cold = s.run(pid, warm_start="auto", max_iter=2)
    assert "warm-started" not in cold.message and s.warm_origin(cold.id) is None
    with pytest.raises(ValueError, match="no density result"):
        s.run(pid, warm_start=coarse.id)


def test_a_new_zone_warm_starts_but_renaming_or_hiding_it_does_not(tmp_path):
    s = Session()
    pid = _project(tmp_path, s, 12)
    s.add_zone(pid, "box", [36.0, 0.0, 5.0], [4.0, 4.0, 4.0], mode="keep_in")
    first = s.run(pid)
    assert first.outcome == "converged", first.message
    s.add_zone(pid, "sphere", [20.0, 0.0, 5.0], [2.5], mode="keep_out")
    zoned = s.run(pid, warm_start="auto", max_iter=3)
    assert f"warm-started from run {first.id}" in zoned.message
    # same zones, other id / name / viewer visibility: the set-up is unchanged, so it runs cold
    p = s.get_project(pid)
    p.ref_models = p.ref_models[:1]
    renamed = [m.model_copy(update={"id": "other", "name": "x", "visible": False})
               for m in p.ref_models]  # fmt: skip
    assert s.warm_source(p.model_copy(update={"ref_models": renamed})) is None


def test_min_feature_warm_starts_across_a_resolution_change(tmp_path):
    s = Session()
    pid = _project(tmp_path, s, 12)
    s.set_params(pid, min_feature=9.0)  # rmin follows the grid: 9 / (2 h)
    coarse = s.run(pid)
    assert coarse.outcome == "converged", coarse.message
    coarse_rmin = s.store.get_run(coarse.id).project.params.rmin
    s.set_grid(pid, elements_along_longest=16)
    assert s.get_project(pid).params.rmin > coarse_rmin
    assert s.warm_source(s.get_project(pid)).info.id == coarse.id
    # another min_feature is another design: no warm start
    s.set_params(pid, min_feature=12.0)
    assert s.warm_source(s.get_project(pid)) is None
    # an explicit rmin drops min_feature, so rmin has to match again
    s.set_params(pid, rmin=coarse_rmin)
    assert s.warm_source(s.get_project(pid)).info.id == coarse.id
    s.set_params(pid, rmin=coarse_rmin + 0.5)
    assert s.warm_source(s.get_project(pid)) is None
