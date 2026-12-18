"""Built-in sample projects: GET /api/examples, POST /api/examples/{id}/project."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from topop.server.app import app
from topop.server.routes_examples import SAMPLES, SAMPLES_DIR


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(
    "name",
    [
        "bracket.stl",
        "bracket_bosses.stl",
        "bracket_eye.stl",
        "cantilever.stl",
        "bracket.json",
        "cantilever.json",
    ],
)
def test_samples_are_copies_of_examples(examples_dir: Path, name: str):
    assert (SAMPLES_DIR / name).read_bytes() == (examples_dir / name).read_bytes()


def test_list(api: TestClient):
    res = api.get("/api/examples")
    assert res.status_code == 200
    rows = res.json()
    assert [r["id"] for r in rows] == [s.id for s in SAMPLES] == ["bracket", "cantilever", "beam"]
    bracket = rows[0]
    assert bracket["title"] == "L-bracket"
    assert (bracket["n_loads"], bracket["n_supports"], bracket["n_ref_models"]) == (1, 1, 3)
    assert all(r["n_loads"] >= 1 and r["n_supports"] >= 1 and r["description"] for r in rows)


@pytest.mark.parametrize("sample", [s.id for s in SAMPLES])
def test_open_gives_a_runnable_project(api: TestClient, sample: str):
    res = api.post(f"/api/examples/{sample}/project")
    assert res.status_code == 200, res.text
    p = res.json()
    mesh_id = p["design_mesh"]["mesh_id"]
    assert mesh_id and p["design_mesh"]["path"] is None
    assert api.get(f"/api/meshes/{mesh_id}").status_code == 200
    for ref in p["ref_models"]:
        assert ref["mesh_id"] and ref["path"] is None
        assert api.get(f"/api/meshes/{ref['mesh_id']}").status_code == 200
    for item in [*p["loads"], *p["supports"]]:
        assert item["selection"].get("mesh_id", mesh_id) == mesh_id  # "design" was rewritten
    assert api.get(f"/api/projects/{p['id']}").json()["id"] == p["id"]
    # the stored project resolves every boundary condition to nodes and voxelizes
    assert api.post(f"/api/projects/{p['id']}/voxelize").status_code == 200
    for item in [*p["loads"], *p["supports"]]:
        nodes = api.post(f"/api/projects/{p['id']}/resolve-selection", json=item["selection"])
        assert nodes.status_code == 200 and nodes.json()["count"] > 0, item["name"]


def test_open_twice_reuses_meshes(api: TestClient):
    a = api.post("/api/examples/bracket/project").json()
    b = api.post("/api/examples/bracket/project").json()
    assert a["id"] != b["id"]
    assert a["design_mesh"]["mesh_id"] == b["design_mesh"]["mesh_id"]


def test_unknown_sample(api: TestClient):
    res = api.post("/api/examples/nope/project")
    assert res.status_code == 404
    assert "available: bracket, cantilever, beam" in res.json()["detail"]


def test_sample_runs(api: TestClient):
    p = api.post("/api/examples/beam/project").json()
    p["params"]["max_iter"] = 3
    p["grid"]["elements_along_longest"] = 16
    assert api.put(f"/api/projects/{p['id']}", json=p).status_code == 200
    run = api.post("/api/runs", json={"project_id": p["id"]})
    assert run.status_code == 200, run.text
    rid = run.json()["id"]
    for _ in range(300):
        info = api.get(f"/api/runs/{rid}").json()
        if info["status"] in ("done", "error", "cancelled"):
            break
        time.sleep(0.1)
    assert info["status"] == "done", info.get("error")
    assert len(info["history"]) == 3


@pytest.mark.parametrize("res", [30, 40, 60])
def test_bracket_says_what_material_may_go(tmp_path: Path, res: int):
    """The L-bracket: bolted down through the two holes next to the wall, pulled by a pin in the wall.

    Kept solid: the two bolt bosses (Ø14 round the Ø6 bores) and the pin eye (Ø20 round the Ø12
    hole): the load and support interfaces, nothing else. Kept empty: the bores, the pin hole and
    the cable slot. Free: the rest of the plate and wall, including the far pair of holes (a linear
    model with clamped bores never loads them, so bolting them would only leave solid islands).
    """
    from topop.agent import Session
    from topop.core.voxelize import node_element_count
    from topop.server.build import resolve_project_selections
    from topop.server.schemas import ProjectIn

    session = Session(tmp_path)
    body = ProjectIn.model_validate_json((SAMPLES_DIR / "bracket.json").read_text())
    body.grid.elements_along_longest = res
    pid = session.create_project(session._materialize(body, SAMPLES_DIR)).id
    project, domain = session._domain(pid)
    loads, supports, warnings, errors = resolve_project_selections(project, domain)
    assert not warnings and not errors and not domain.warnings
    grid, active, passive = domain.grid, domain.active, domain.passive

    def at(x: float, y: float, z: float) -> tuple[int, int, int]:
        ijk = np.floor((np.array([x, y, z]) - grid.origin) / grid.h).astype(int)
        return tuple(int(i) for i in ijk)

    def solid(*p: float) -> bool:
        return bool(active[at(*p)] and passive[at(*p)] == 1)

    def empty(*p: float) -> bool:
        return not active[at(*p)]

    def free(*p: float) -> bool:
        return bool(active[at(*p)] and passive[at(*p)] == 0)

    for y in (8, 52):  # the bolted pair at x=20
        assert empty(20, y, 5)  # bore
        assert solid(25, y, 5) and solid(15, y, 5)  # boss, r=5 (mid-ring)
        assert free(30, y, 5)  # just outside the boss
    for y in (8, 52):  # the far pair at x=72: plain holes in design space
        assert empty(72, y, 5) and free(77, y, 5)
    assert empty(5, 30, 35)  # pin hole
    assert solid(5, 30, 43) and solid(5, 22, 35)  # eye, r=8 (mid-ring)
    assert empty(29, 30, 5)  # cable slot
    assert free(50, 30, 5) and free(5, 30, 54) and free(5, 5, 20)  # plate and wall at large

    # the boundary conditions sit on kept material wherever they touch material at all
    kept = node_element_count(passive == 1).ravel() > 0
    on_part = node_element_count(active).ravel() > 0
    for nodes in [*loads, *supports]:
        nodes = nodes[on_part[nodes]]
        assert len(nodes) and kept[nodes].all()

    kept_frac = (passive == 1).sum() / active.sum()
    assert 0.04 < kept_frac < 0.09  # interfaces only (about 6 %): the rest is design space
