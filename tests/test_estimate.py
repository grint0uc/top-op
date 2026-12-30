"""Run-time estimate (fem.estimate_seconds_per_iter / estimate_total_seconds, VoxelStats)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np
import pytest
import trimesh

from topop.agent import Session
from topop.core.benchmarks import cantilever, cantilever_params
from topop.core.fem import estimate_seconds_per_iter, estimate_total_seconds
from topop.core.optimize import optimize
from topop.core.problem import Load
from topop.server.build import build_problem
from topop.server.schemas import LoadSpec, ProjectIn, SupportSpec


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(d))
    return d


def test_estimate_counts_cases_stress_overhang_and_shape():
    n = 25_000
    one = estimate_seconds_per_iter(n)
    four = estimate_seconds_per_iter(n, 4)
    # CG repeats per case (later cases warm-start better); assembly and MG set-up do not
    assert 2.0 * one < four < 3.0 * one
    assert estimate_seconds_per_iter(n, 4, stress=True) > 1.8 * four
    assert estimate_seconds_per_iter(n, 4, mma=True) > four
    assert estimate_seconds_per_iter(n, overhang=True) > 1.2 * one
    assert estimate_seconds_per_iter(n, projection=True) > one
    slender = (120, 32, 14)  # drone arm: CG grows late, and the band is no cheaper
    assert estimate_seconds_per_iter(n, extent=slender) > 1.5 * one
    assert estimate_seconds_per_iter(n, volfrac=0.1) > 1.2 * one
    assert estimate_seconds_per_iter(n, extent=(300, 40, 40), volfrac=0.01) <= 6 * one  # capped
    assert estimate_seconds_per_iter(n) == estimate_seconds_per_iter(n, extent=(35, 30, 25))
    # a thin beam is factored once for all load cases instead of solved per case
    beam = {"extent": (80, 10, 16), "volfrac": 0.12}  # the footbridge at 80 elements
    two, one = (estimate_seconds_per_iter(12_800, k, **beam) for k in (2, 1))
    assert two < 1.3 * one
    total = estimate_total_seconds(n, 100, 4, stress=True)
    assert 100 * estimate_seconds_per_iter(n, 4, stress=True) < total
    assert total < 110 * estimate_seconds_per_iter(n, 4, stress=True)


def test_plates_are_not_charged_like_beams():
    # quiet box, cantilever_params, 25 iterations: 100x100x4 1.19 s/it (in-plane load), 100x4x100
    # 2.46 (out-of-plane bending), 160x80x4 2.08; beams 120x16x24 1.91, 120x30x12 2.44
    for n, ext, measured in [
        (40_000, (100, 100, 4), 1.19),
        (40_000, (100, 4, 100), 2.46),
        (51_200, (160, 80, 4), 2.08),
        (46_080, (120, 16, 24), 1.91),
        (43_200, (120, 30, 12), 2.44),
    ]:
        est = estimate_seconds_per_iter(n, extent=ext)
        assert measured / 2 <= est <= 2 * measured, (ext, est, measured)
    plate = estimate_seconds_per_iter(160_000, extent=(200, 200, 4))
    cube = estimate_seconds_per_iter(240_000)
    assert plate < 3 * cube


def test_voxel_stats_description_states_the_estimators_halving_factor():
    import re

    import anyio
    from mcp import Client

    from topop.mcp_server import create_server

    async def main():
        async with Client(create_server()) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            return tools["voxel_stats"].description

    doc = " ".join(anyio.run(main).split())
    claimed = float(re.search(r"Halving elements_along_longest cuts the time about (\d+)x", doc)[1])
    for n in (30_000, 240_000):  # a cube at the default and at a fine resolution
        factor = estimate_seconds_per_iter(n) / estimate_seconds_per_iter(n // 8)
        assert abs(claimed - factor) < 1.0, (claimed, factor)
    assert "est_total_s" in doc and "set_grid" in doc


def _project(tmp_path: Path, s: Session, cases: int, **params) -> str:
    box = trimesh.creation.box(extents=(40.0, 20.0, 20.0))  # too thick for the banded solver
    box.apply_translation([20.0, 0.0, 10.0])
    box.export(tmp_path / "beam.stl")
    mesh = s.load_mesh(tmp_path / "beam.stl")
    body = {
        "design_mesh": {"mesh_id": mesh.id},
        "grid": {"elements_along_longest": 40},
        "params": {"max_iter": 50, **params},
    }
    pid = s.create_project(ProjectIn.model_validate(body)).id
    wall = {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}
    s.add_support(pid, SupportSpec.model_validate({"id": "", "selection": wall}))
    tip = {"kind": "plane", "point": [40, 0, 0], "normal": [1, 0, 0]}
    for c in range(cases):
        f = [[0, 0, -1], [0, 1, 0], [1, 0, 0], [0, 1, 1]][c]
        s.add_load(
            pid, LoadSpec.model_validate({"id": "", "selection": tip, "force": f, "case": c})
        )
    return pid


def test_voxel_stats_and_run_report_the_estimate_for_the_set_up(tmp_path):
    s = Session()
    one = s.voxel_stats(_project(tmp_path, s, 1))
    pid = _project(tmp_path, s, 4, stress_limit=10.0, overhang="+z")
    four = s.voxel_stats(pid)
    assert one.n_active == four.n_active
    assert four.est_sec_per_iter > 2 * 2 * 1.2 * one.est_sec_per_iter
    assert four.est_total_s is not None and four.est_total_s > 50 * four.est_sec_per_iter
    s.set_params(pid, max_iter=10)
    assert s.voxel_stats(pid).est_total_s < four.est_total_s / 3
    project = s.get_project(pid)
    domain = s.store.get_domain(project)
    built = build_problem(project, domain.meshes_world, domain)  # what a run records as stats
    assert built.stats["est_sec_per_iter"] == pytest.approx(four.est_sec_per_iter)
    assert built.stats["est_total_s"] == pytest.approx(s.voxel_stats(pid).est_total_s)


def _four_cases(shape):
    p = cantilever(*shape)
    ld = p.loads[0]
    p.loads = [
        Load(ld.nodes, f, case=c)
        for c, f in enumerate([(0, -1, 0), (0, 0, 1), (0, 1, 0.5), (0, -0.5, -1)])
    ]
    return p


@pytest.mark.slow
def test_four_case_iteration_time_within_2x_of_the_estimate():
    p = _four_cases((40, 30, 25))
    res = optimize(p, dataclasses.replace(cantilever_params(), max_iter=12))
    t = float(np.mean([h.t_iter for h in res.history[1:]]))
    est = estimate_seconds_per_iter(p.n_active, 4)
    assert est / 2 <= t <= 2 * est, f"measured {t:.2f} s/iter, estimate {est:.2f}"
