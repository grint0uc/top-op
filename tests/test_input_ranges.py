"""Out-of-range numbers give a readable refusal, not a numpy error, a misdiagnosis or a 500."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from topop.core.filters import DensityFilter, cone_kernel
from topop.core.voxelize import load_mesh
from topop.server.app import app
from topop.server.build import ProblemInvalid, build_problem, load_project_meshes, load_summary
from topop.server.schemas import (
    FacetSelection,
    GridSpec,
    LoadSpec,
    MeshRef,
    ParamsSpec,
    PlaneSelection,
    ProjectIn,
    SupportSpec,
)


def resolver(key: str):
    return load_mesh(key)


@pytest.fixture
def project(examples_dir: Path) -> ProjectIn:
    path = str(examples_dir / "bracket.stl")
    return ProjectIn(
        name="bracket",
        design_mesh=MeshRef(path=path),
        grid=GridSpec(elements_along_longest=16),
        supports=[
            SupportSpec(id="base", selection=PlaneSelection(point=[0, 0, 0], normal=[0, 0, 1]))
        ],
        loads=[
            LoadSpec(
                id="top", selection=FacetSelection(mesh_id=path, facet_ids=[6]), force=[0, 0, -1]
            )
        ],
    )


def test_out_of_range_numbers_are_a_422_not_a_500():
    with TestClient(app, raise_server_exceptions=False) as c:
        res = c.post(
            "/api/projects",
            content=b'{"name": "x", "grid": {"elements_along_longest": 1e999}}',
            headers={"Content-Type": "application/json"},
        )
    assert res.status_code == 422, res.text
    assert "elements_along_longest" in res.text and "inf" in res.text


@pytest.mark.parametrize(
    "change, match",
    [
        ({"force": [1e200, 0, 0]}, r"force \(1e\+200, 0.0, 0.0\) is out of range"),
        ({"moment": [0, 0, 1e300]}, r"moment .* is out of range"),
        ({"point": [1e300, 0, 0]}, r"point .* is far outside the part"),
    ],
)
def test_absurd_load_numbers_are_refused_by_name(project, change, match):
    for k, v in change.items():
        setattr(project.loads[0], k, v)
    with pytest.raises(ProblemInvalid, match=r"load 'top': " + match):
        build_problem(project, load_project_meshes(project, resolver))


def test_load_summary_survives_non_finite_forces(project):
    from topop.server.build import build_domain_from_project, resolve_project_selections

    meshes = load_project_meshes(project, resolver)
    domain = build_domain_from_project(project, meshes)
    nodes = resolve_project_selections(project, domain)[0][0]
    project.loads[0].force = [1e308, 1e308, 0]  # |F| overflows to inf
    project.loads[0].point = [0, 0, 0]
    summary = load_summary(project.loads[0], nodes, domain)
    assert summary == {} or summary["n_loaded"] == nodes.size


def test_rmin_above_the_bound_says_it_is_in_voxels(project):
    project.params = ParamsSpec(rmin=400)
    with pytest.raises(ProblemInvalid, match=r"rmin 400 is too large: it is in voxels"):
        build_problem(project, load_project_meshes(project, resolver))
    project.params = ParamsSpec(rmin=50)
    assert build_problem(project, load_project_meshes(project, resolver)).problem.n_active > 0


def test_filter_kernel_is_clamped_to_the_grid_and_gives_the_same_result():
    rng = np.random.default_rng(0)
    shape = (6, 4, 3)
    assert cone_kernel(40.0, shape).shape == (11, 7, 5)
    assert cone_kernel(1.5, shape).shape == (5, 5, 5)
    active = rng.random(shape) > 0.2
    x = rng.random(shape)
    clamped = DensityFilter(shape, 9.5, active)
    full = DensityFilter(shape, 9.5, active)
    full.kernel = cone_kernel(9.5)  # the unclamped 21^3 kernel
    full.Hs = np.where(active, full._conv(full._mask), 1.0)
    np.testing.assert_allclose(clamped.apply(x), full.apply(x), rtol=1e-10, atol=1e-12)


def test_large_rmin_counts_towards_the_memory_cap(project, monkeypatch):
    from topop.server import build

    meshes = load_project_meshes(project, resolver)
    base = build_problem(project, meshes).stats
    project.params = ParamsSpec(rmin=50)
    assert build_problem(project, meshes).stats["est_bytes"] > base["est_bytes"]
    assert build.filter_extra_bytes(project, (30, 20, 20)) > 0
    assert build.filter_extra_bytes(ProjectIn(), (30, 20, 20)) == 0
    monkeypatch.setenv("TOPOP_MEMORY_CAP_GB", str(base["est_bytes"] / 1e9 * 1.001))
    project.grid = GridSpec(elements_along_longest=16)
    with pytest.raises(ProblemInvalid, match="memory cap"):
        build_problem(project, meshes)
