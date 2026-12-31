"""Post-run solid checks (core/solidcheck.py) and where they surface: RunInfo.checks (Session and
RunManager), the run summary, export_stl (fill_cavities, shell report), the stress summary
(boundary-condition singularities, per-case values) and portable mesh paths in case files."""

from __future__ import annotations

import json
import time
from pathlib import Path

import anyio
import numpy as np
import pytest
import trimesh
from mcp import Client

from topop.agent import Session, parse_selection
from topop.core.export import density_to_mesh, mesh_bodies
from topop.core.problem import Grid, IterationInfo
from topop.core.solidcheck import (
    bc_element_mask,
    enclosed_voids,
    fill_cavities,
    node_elements,
    solid_report,
    unsupported_cells,
)
from topop.mcp_server import create_server, summarize_run
from topop.server.build import build_problem
from topop.server.jobs import RunManager, iteration_record
from topop.server.schemas import LoadSpec, ProjectIn, RunInfo, SupportSpec, VoxelStats
from topop.server.store import Store

SUPPORT = {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}
TIP = {"kind": "normal", "direction": [0, 0, 1], "within": [[48, -4, 16], [64, 24, 24]]}


def nodes_of(grid: Grid, ix, iy, iz) -> np.ndarray:
    ii = np.array(np.meshgrid(ix, iy, iz, indexing="ij")).reshape(3, -1)
    return np.ravel_multi_index(ii, grid.node_shape)


# ---- core ---------------------------------------------------------------------------------------


@pytest.fixture
def bar():
    """A 12-voxel bar (support at x=0, load at x=12) with a sealed 3x2x2 cavity, plus a separate
    passive pad at x 15..17 and a load node in thin air at x=19."""
    g = Grid((0.0, 0.0, 0.0), 2.0, (20, 10, 10))
    active = np.ones(g.shape, bool)
    passive = np.zeros(g.shape, np.int8)
    rho = np.full(g.shape, 0.05)
    rho[0:12, 3:7, 3:7] = 1.0
    rho[4:7, 4:6, 4:6] = 0.0
    rho[15:18, 3:7, 3:7] = 1.0
    passive[15:18, 3:7, 3:7] = 1
    loads = {
        "L1": nodes_of(g, [12], range(3, 8), range(3, 8)),
        "L2": nodes_of(g, [19], [5], [5]),
        "L3": nodes_of(g, [12, 13], range(3, 8), range(3, 8)),  # half of it in thin air
    }
    supports = {"F1": nodes_of(g, [0], range(3, 8), range(3, 8))}
    return g, rho, active, passive, loads, supports


def test_node_elements_and_bc_mask():
    shape = (2, 3, 4)
    corner = np.ravel_multi_index((0, 0, 0), (3, 4, 5))
    inner = np.ravel_multi_index((1, 1, 1), (3, 4, 5))
    adj = node_elements(np.array([corner, inner]), shape)
    assert sorted(adj[0][adj[0] >= 0]) == [0]
    assert len(set(adj[1])) == 8 and (adj[1] >= 0).all()
    mask = bc_element_mask({"a": np.array([corner])}, shape)
    assert mask.sum() == 1 and mask[0, 0, 0]


def test_solid_report_bodies_cavities_and_bare_loads(bar):
    g, rho, active, passive, loads, supports = bar
    r = solid_report(rho, active, passive, g, loads, supports, keep_in={"B2": passive == 1})
    assert r["n_bodies"] == 2
    assert r["main_body"]["voxels"] == 12 * 16 - 12 and r["main_body"]["supports"] == ["F1"]
    (pad,) = r["other_bodies"]
    assert pad["voxels"] == 48 and pad["passive"] and pad["keep_in"] == ["B2"]
    assert pad["volume"] == pytest.approx(48 * 8.0) and pad["supports"] == []
    assert r["cavities"]["count"] == 1 and r["cavities"]["volume"] == pytest.approx(12 * 8.0)
    b = r["boundaries"]
    assert b["L1"]["off_solid"] == 0 and b["F1"]["off_solid"] == 0
    assert b["L2"]["off_solid"] == 1 and b["L2"]["max_rho_off"] == pytest.approx(0.05)
    assert b["L3"]["n_nodes"] == 50 and b["L3"]["off_solid"] == 25
    text = "\n".join(r["warnings"])
    assert "keep-in B2 is a separate body not connected to the part" in text
    assert "L2: no solid element (density >= 0.5) touches its node" in text
    assert "L3: 25 of 50 nodes touch no solid element" in text
    assert 'a ring, add_zone(target="S#", wall=...)' in text  # not a solid keep-in over a hole
    assert "1 sealed cavity, volume 96" in text and "fill_cavities" in text
    assert "1 separate body besides the main one" in text
    assert "add a load/support to floating keep-ins" in text
    json.dumps(r)  # stored in RunInfo.checks: plain JSON


def test_solid_report_main_body_is_the_supported_one_and_keep_in_is_lazy(bar):
    g, rho, active, passive, loads, supports = bar
    rho = rho.copy()
    rho[0:12, 3:7, 3:7] = 1.0  # no cavity
    rho[15:18, 3:7, 3:7] = 0.0  # no pad
    rho[13:20, 0:10, 0:10] = 1.0  # a big unsupported block
    passive[:] = 0
    calls = []
    r = solid_report(
        rho, active, passive, g, loads, supports, keep_in=lambda: calls.append(1) or {}
    )
    assert r["main_body"]["voxels"] == 12 * 16 and r["main_body"]["supports"] == ["F1"]
    assert r["other_bodies"][0]["voxels"] == 700
    assert r["other_bodies"][0]["loads"] == ["L2", "L3"]  # L3 spans the gap
    assert calls == []  # no separate body holds passive solid: no voxelization
    assert r["cavities"]["count"] == 0
    assert any("L2 acts on a separate body" in w for w in r["warnings"])
    assert any("1 of them touches no support" in w for w in r["warnings"])
    assert not any("keep-in" in w for w in r["warnings"])  # no body holds passive solid


def test_solid_report_flags_edge_only_joins():
    g = Grid((0.0, 0.0, 0.0), 1.0, (6, 3, 3))
    rho = np.zeros(g.shape)
    rho[0:3, 0, 0] = 1.0
    rho[3:6, 1, 1] = 1.0  # touches the first bar along an edge only
    act, pas = np.ones(g.shape, bool), np.zeros(g.shape, np.int8)
    r = solid_report(rho, act, pas, g, {}, {"F1": nodes_of(g, [0], [0, 1], [0, 1])})
    assert r["n_bodies"] == 1 and r["face_pieces"] == 2
    assert any("2 face-connected pieces" in w for w in r["warnings"])


def test_enclosed_voids_and_fill(bar):
    _, rho, active, *_ = bar
    labels, n = enclosed_voids(rho >= 0.5)
    assert n == 1 and (labels > 0).sum() == 12
    # a void open to the border is not a cavity
    open_ = rho.copy()
    open_[4:7, 4:6, 0:6] = 0.0
    assert enclosed_voids(open_ >= 0.5)[1] == 0
    filled = fill_cavities(rho, 0.5, active)
    assert enclosed_voids(filled >= 0.5)[1] == 0 and filled[5, 4, 4] == 1.0
    assert rho[5, 4, 4] == 0.0  # input untouched


def test_solid_report_is_fast_at_250k_elements():
    g = Grid((0.0, 0.0, 0.0), 1.0, (100, 50, 50))
    rho = np.random.default_rng(0).random(g.shape)
    act, pas = np.ones(g.shape, bool), np.zeros(g.shape, np.int8)
    face = nodes_of(g, [0], range(51), range(51))
    t0 = time.perf_counter()
    solid_report(rho, act, pas, g, {"L1": face + 100}, {"F1": face})
    assert time.perf_counter() - t0 < 1.0


def test_mesh_bodies_counts_shells_and_drops_slivers():
    g = Grid((0.0, 0.0, 0.0), 1.0, (12, 6, 6))
    rho = np.zeros(g.shape)
    rho[1:5, 1:5, 1:5] = 1.0
    rho[2:3, 2:3, 2:3] = 0.0  # cavity
    rho[7:11, 1:5, 1:5] = 1.0  # second body
    mesh = density_to_mesh(rho, g, 0.5)
    out, info = mesh_bodies(mesh, g.h)
    assert info["bodies"] == 2 and info["cavity_shells"] == 1 and info["slivers_removed"] == 0
    sliver = trimesh.Trimesh([[50, 0, 0], [50.001, 0, 0], [50, 0.001, 0]], [[0, 1, 2]])
    out, info = mesh_bodies(trimesh.util.concatenate([mesh, sliver]), g.h)
    assert info["slivers_removed"] == 1 and len(out.faces) == len(mesh.faces)


# ---- runs ---------------------------------------------------------------------------------------


def _cantilever(session: Session, examples: Path, **params) -> str:
    mesh = session.load_mesh(examples / "cantilever.stl")
    body = {
        "name": "c",
        "design_mesh": {"mesh_id": mesh.id},
        "grid": {"elements_along_longest": 16},
        "params": {"max_iter": 50, **params},
    }
    pid = session.create_project(ProjectIn.model_validate(body)).id
    session.add_support(pid, SupportSpec(id="", selection=parse_selection(SUPPORT)))
    session.add_load(pid, LoadSpec(id="", selection=parse_selection(TIP), force=[0, 0, -1]))
    return pid


def _crafted_run(session: Session, pid: str, rho_of, stress_of=None, finish=None):
    """A run whose result is `rho_of(centers, built)` (no optimization)."""
    project, domain = session._domain(pid)
    built = build_problem(project, domain.meshes_world, domain)
    rec = session.store.new_run(project, built, VoxelStats(**built.stats))
    idx = np.indices(built.grid.shape).transpose(1, 2, 3, 0)
    centers = np.asarray(built.grid.origin) + built.grid.h * (idx + 0.5)
    rho = np.where(built.active, rho_of(centers, built), 0.0)
    stress = None if stress_of is None else stress_of(built)
    (finish or session._finish)(rec, "done", "crafted", rho=rho, outcome="max_iter", stress=stress)
    return rec.info.id, built


def _broken_rho(centers, built):
    """Full beam except a slab at x 44-48 (the tip with the keep-in and the load floats) and a
    sealed cavity in the middle."""
    x, y, z = (centers[..., i] for i in range(3))
    rho = np.ones(built.grid.shape)
    rho[(x > 44) & (x < 48)] = 0.0
    rho[(abs(x - 20) < 4) & (abs(y - 10) < 4) & (abs(z - 10) < 4)] = 0.0
    return np.where(built.passive == 1, 1.0, rho)


def test_session_run_stores_checks_and_summary_warns(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir, symmetry=[{"axis": "y", "position": None}])
    s.add_zone(pid, "box", [55, 10, 10], [6, 6, 6], mode="keep_in")
    rid, _ = _crafted_run(s, pid, _broken_rho)
    checks = s.get_run(rid).checks
    assert checks is not None and checks["n_bodies"] == 2 and checks["cavities"]["count"] == 1
    assert checks["other_bodies"][0]["keep_in"] == ["B2"]
    assert checks["other_bodies"][0]["loads"] == ["L1"]
    text = "\n".join(checks["warnings"])
    assert "keep-in B2 is a separate body" in text and "L1 acts on a separate body" in text
    assert "it carries L1: this load has no path to a support" in text
    assert "1 sealed cavity" in text
    # persisted with the run: a fresh session (restart) reads it back
    again = Session(tmp_path / "d").get_run(rid)
    assert again.checks == checks
    summary = summarize_run(s, again)
    assert summary["checks"]["n_bodies"] == 2 and summary["checks"]["cavities"] == 1
    # another process (get_run after a reconnect) still learns how the run ended
    other = summarize_run(Session(tmp_path / "d"), again)
    assert other["outcome"] == "max_iter" and other["message"] == "crafted"
    assert other["wall_s"] >= 0
    assert any("keep-in B2 is a separate body" in w for w in summary["warnings"])


def test_real_run_reports_a_load_on_no_solid(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir, symmetry=[{"axis": "y", "position": None}])
    info = s.run(pid, max_iter=6)  # too early: the tip load hangs on grey material
    assert info.checks is not None
    assert info.checks["boundaries"]["L1"]["n_nodes"] > 0
    assert info.checks["boundaries"]["L1"]["off_solid"] > 0
    assert any(w.startswith("L1: ") for w in summarize_run(s, info)["warnings"])


def test_run_manager_finish_stores_checks(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)
    s.add_zone(pid, "box", [55, 10, 10], [6, 6, 6], mode="keep_in")
    mgr = RunManager(s.store)
    rid, _ = _crafted_run(s, pid, _broken_rho, finish=mgr._finish)
    info = s.store.get_run(rid).snapshot()
    assert info.status == "done" and info.checks["n_bodies"] == 2
    on_disk = json.loads((tmp_path / "d" / "runs" / f"{rid}.json").read_text())
    assert on_disk["run"]["checks"]["cavities"]["count"] == 1


def test_export_stl_fill_cavities_and_shell_report(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)
    s.add_zone(pid, "box", [55, 10, 10], [6, 6, 6], mode="keep_in")
    rid, _ = _crafted_run(s, pid, _broken_rho)
    data, warnings, rep = s.export_stl_report(rid, trim=False)  # the raw voxel surface
    # the voxel skin sticks out of the 60 x 20 x 20 beam (h = 3.75 does not divide 20)
    (outside,) = warnings
    assert "reaches 1.25 outside the design mesh" in outside and "trim=true" in outside
    assert s.export_stl_report(rid, trim=True)[1] == []
    assert rep["bodies"] == 2 and rep["cavity_shells"] == 1
    assert rep["checks"]["cavities"]["count"] == 1
    data2, _, rep2 = s.export_stl_report(rid, trim=False, fill_cavities=True)
    assert rep2["filled_cavities"]["count"] == 1 and rep2["filled_cavities"]["volume"] > 0
    assert rep2["cavity_shells"] == 0 and rep2["checks"]["cavities"]["count"] == 0
    assert s.export_stl(rid, fill_cavities=True, trim=False)[0] == data2 != data
    assert s.export_stl_report(rid)[2]["trimmed"]  # default: trimmed (watertight design)
    # after a restart the boundaries are resolved again from the project
    fresh = Session(tmp_path / "d")
    assert fresh.export_stl_report(rid)[2]["checks"]["boundaries"] == rep["checks"]["boundaries"]
    files = s.write_outputs(rid, tmp_path / "out", trim=False)
    assert any("sealed cavity" in w for w in files["checks"]) and files["warnings"] == [outside]


def test_mcp_export_stl_reports_bodies_and_fills(examples_dir: Path, tmp_path: Path, monkeypatch):
    data = tmp_path / "d"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(data))
    s = Session(data)
    pid = _cantilever(s, examples_dir)
    s.add_zone(pid, "box", [55, 10, 10], [6, 6, 6], mode="keep_in")
    rid, _ = _crafted_run(s, pid, _broken_rho)

    async def main():
        async with Client(create_server()) as client:
            out = []
            for fill in (False, True):
                path = str(tmp_path / f"r{int(fill)}.stl")
                res = await client.call_tool(
                    "export_stl",
                    {"run_id": rid, "path": path, "fill_cavities": fill, "trim": False},
                )
                assert not res.is_error, res.content[0].text
                out.append(json.loads(res.content[0].text))
            res = await client.call_tool(
                "export_files",
                {"run_id": rid, "directory": str(tmp_path / "bundle"), "fill_cavities": True},
            )
            assert not res.is_error, res.content[0].text
            out.append(json.loads(res.content[0].text))
            return out

    plain, filled, bundle = anyio.run(main)
    assert bundle["filled_cavities"]["count"] == 1
    assert not any("sealed" in w for w in bundle.get("checks", []))
    shells = mesh_bodies(trimesh.load(tmp_path / "bundle" / "result.stl"), 1.0)[1]
    assert shells["cavity_shells"] == 0
    assert plain["bodies"] == 2 and plain["cavity_shells"] == 1
    assert any("keep-in B2" in w for w in plain["warnings"])
    assert any("separate shells" in w for w in plain["warnings"])
    assert filled["cavity_shells"] == 0 and filled["filled_cavities"]["count"] == 1
    assert not any("sealed" in w for w in filled["warnings"])


def test_stress_summary_flags_bc_singularity_and_per_case(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)

    def stress_of(built):
        st = np.where(built.active, 1.0, 0.0)
        sup = bc_element_mask([sp.nodes for sp in built.problem.supports], built.grid.shape)
        corner = tuple(np.argwhere(sup & built.active)[0])
        st[corner] = 50.0  # the singular peak at the clamp
        st[8, 3, 3] = 7.0  # the design's real hot spot
        return st

    rid, built = _crafted_run(s, pid, lambda c, b: np.ones(b.grid.shape), stress_of)
    rec = s.store.get_run(rid)
    rec.info.history.append(
        iteration_record(
            IterationInfo(1, 3.0, 0.4, 0.1, 0.0, case_compliance=(1.0, 2.0), case_stress_max=None)
        )
    )
    out = s.stress_summary(rid)
    assert out["max"] == 50.0 and out["at_bc"] is True
    assert out["max_excluding_bc"] == 7.0 and out["cell_excluding_bc"] == [8, 3, 3]
    where = np.asarray(built.grid.origin) + built.grid.h * (np.array([8, 3, 3]) + 0.5)
    assert np.allclose(out["location_excluding_bc"], where)
    assert out["case_compliance"] == [1.0, 2.0] and "case_stress_max" not in out
    assert out["rho_at_max"] == 1.0 and out["max_solid"] == 50.0
    # after a restart the boundary conditions are resolved again
    again = Session(tmp_path / "d").stress_summary(rid)
    assert again["at_bc"] is True and again["max_excluding_bc"] == 7.0


def test_iteration_record_and_summary_carry_per_case_values():
    info = IterationInfo(3, 5.0, 0.3, 0.02, 0.1, 2.0, None, (2.0, 3.0), (1.5, 2.0))
    rec = iteration_record(info)
    assert rec.case_compliance == [2.0, 3.0] and rec.case_stress_max == [1.5, 2.0]
    assert iteration_record(IterationInfo(1, 1.0, 0.3, 0.1, 0.0)).case_compliance is None
    run = RunInfo(id="x", project_id="p", status="done", created_at="t", history=[rec])

    class S:  # summarize_run needs run_outcome, run_cases, warm_origin and stress_summary only
        def run_outcome(self, rid):
            return {}

        def run_cases(self, rid):
            return [0, 1]

        def warm_origin(self, rid):
            return None

        def stress_summary(self, rid):
            raise ValueError("no stress field")

    stub = S()
    out = summarize_run(stub, run)
    assert out["case_compliance"] == [2.0, 3.0] and out["case_stress_max"] == [1.5, 2.0]


# ---- portable mesh paths ------------------------------------------------------------------------


def test_case_and_run_json_keep_mesh_paths_across_restart(examples_dir: Path, tmp_path: Path):
    src = tmp_path / "geom" / "beam.stl"
    src.parent.mkdir()
    src.write_bytes((examples_dir / "cantilever.stl").read_bytes())
    a = Session(tmp_path / "d1")
    mesh = a.load_mesh(src)
    body = {"name": "c", "design_mesh": {"mesh_id": mesh.id}, "grid": {"elements_along_longest": 8}}
    pid = a.create_project(ProjectIn.model_validate(body)).id
    assert a.get_project(pid).design_mesh.path == str(src.resolve())
    a.add_support(pid, SupportSpec(id="", selection=parse_selection(SUPPORT)))
    a.add_load(pid, LoadSpec(id="", selection=parse_selection(TIP), force=[0, 0, -1]))

    b = Session(tmp_path / "d1")  # restart: nothing in memory
    assert b.store.mesh_source(mesh.id) == str(src.resolve())
    case = Path(b.save_case(pid, tmp_path / "cases" / "case.json"))
    saved = json.loads(case.read_text())
    assert saved["design_mesh"]["path"] == str(src.resolve())  # outside the case dir: absolute
    inside = json.loads(Path(b.save_case(pid, tmp_path / "geom" / "c.json")).read_text())
    assert inside["design_mesh"]["path"] == "beam.stl"
    # a fresh data dir: the case file finds its mesh by path
    c = Session(tmp_path / "d2")
    assert c.load_case(case).design_mesh.mesh_id == mesh.id

    info = b.run(pid, max_iter=2)
    out = b.write_outputs(info.id, tmp_path / "geom")
    run_json = json.loads(Path(out["files"]["run.json"]).read_text())
    assert run_json["project"]["design_mesh"]["path"] == "beam.stl"
    d = Session(tmp_path / "d3")
    assert d.load_case(out["files"]["run.json"]).design_mesh.mesh_id == mesh.id


def test_mesh_source_survives_reupload_without_source(tmp_path: Path, examples_dir: Path):
    store = Store(tmp_path / "d")
    data = (examples_dir / "cantilever.stl").read_bytes()
    info = store.add_mesh(data, "a.stl", source="/abs/a.stl")
    store.add_mesh(data, "a.stl")  # e.g. a viewer upload of the same bytes
    assert store.mesh_source(info.id) == "/abs/a.stl"
    assert Store(tmp_path / "d").mesh_source(info.id) == "/abs/a.stl"
    assert store.mesh_source("0123456789abcdef") is None


# ---- review follow-ups --------------------------------------------------------------------------


def test_partly_used_support_is_data_not_a_warning(bar):
    g, rho, active, passive, loads, _ = bar
    wide = {"F1": nodes_of(g, [0], range(11), range(11))}  # clamp face wider than the bar
    r = solid_report(rho, active, passive, g, {"L1": loads["L1"]}, wide)
    assert r["boundaries"]["F1"]["off_solid"] == 121 - 25
    assert not any(w.startswith("F1") for w in r["warnings"]), r["warnings"]
    # a load half on void still warns; a support on no solid at all still warns
    r = solid_report(rho, active, passive, g, {"L3": loads["L3"]}, {"F2": loads["L2"]})
    assert any(w.startswith("L3: 25 of 50 nodes") for w in r["warnings"])
    assert any(w.startswith("F2: no solid element") for w in r["warnings"])


def test_max_rho_off_never_prints_as_the_threshold(bar):
    g, rho, active, passive, loads, supports = bar
    rho = rho.copy()
    rho[12:20] = 0.4996  # just below 0.5 around the far half of L3
    r = solid_report(rho, active, passive, g, {"L3": loads["L3"]}, supports)
    assert r["boundaries"]["L3"]["max_rho_off"] == 0.499
    assert any("max nearby 0.499)" in w for w in r["warnings"])


def test_face_pieces_warning_ignores_a_few_corner_voxels():
    g = Grid((0.0, 0.0, 0.0), 1.0, (30, 12, 12))
    rho = np.zeros(g.shape)
    rho[0:30, 2:10, 2:10] = 1.0  # 1920 voxels
    rho[10, 10, 10] = rho[20, 1, 1] = 1.0  # two voxels hanging on by an edge
    act, pas = np.ones(g.shape, bool), np.zeros(g.shape, np.int8)
    r = solid_report(rho, act, pas, g, {}, {"F1": nodes_of(g, [0], range(13), range(13))})
    assert r["face_pieces"] == 3 and r["face_weak_voxels"] == 2
    assert not any("face-connected" in w for w in r["warnings"])


def test_sealed_keep_out_cavity_is_not_offered_to_fill_cavities():
    g = Grid((0.0, 0.0, 0.0), 1.0, (10, 10, 10))
    rho = np.ones(g.shape)
    act, pas = np.ones(g.shape, bool), np.zeros(g.shape, np.int8)
    act[4:6, 4:6, 4:6] = False  # keep-out sealed inside the part
    rho[1:3, 1:3, 1:3] = 0.0  # a fillable cavity
    r = solid_report(rho, act, pas, g, {}, {"F1": nodes_of(g, [0], range(11), range(11))})
    cav = r["cavities"]
    assert cav["count"] == 2 and cav["fillable"] == 1 and cav["in_keep_out"] == 1
    text = "\n".join(r["warnings"])
    assert "1 sealed cavity, volume 8 " in text and "fill_cavities=true) fills it" in text
    assert "keep-out or non-design space" in text and "cannot fill" in text
    filled = fill_cavities(rho, 0.5, act)
    assert filled[1, 1, 1] == 1.0 and filled[4, 4, 4] == 1.0  # inactive cells untouched (rho=1)
    rho2 = rho.copy()
    rho2[~act] = 0.0
    assert fill_cavities(rho2, 0.5, act)[4, 4, 4] == 0.0


def test_export_fill_counts_only_cavities_it_filled(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)
    s.add_zone(pid, "box", [20, 10, 10], [6, 6, 6], mode="keep_out")  # sealed in a full beam
    rid, _ = _crafted_run(s, pid, lambda c, b: np.ones(b.grid.shape))
    before = s.get_run(rid).checks
    assert before["cavities"]["count"] == 1 and before["cavities"]["in_keep_out"] == 1
    _, _, rep = s.export_stl_report(rid, fill_cavities=True)
    assert rep["filled_cavities"] == {"count": 0, "volume": 0.0}
    assert not any("fill_cavities=true) fills" in w for w in rep["checks"]["warnings"])
    assert any("cannot fill" in w for w in rep["checks"]["warnings"])


def test_exports_reuse_the_run_boundaries(examples_dir: Path, tmp_path: Path, monkeypatch):
    import topop.agent as agent_mod

    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)
    rid, _ = _crafted_run(s, pid, _broken_rho, stress_of=lambda b: np.ones(b.grid.shape))
    calls = []
    real = agent_mod.resolve_project_selections
    monkeypatch.setattr(
        agent_mod, "resolve_project_selections", lambda *a: calls.append(1) or real(*a)
    )
    first = s.export_stl_report(rid)[2]["checks"]
    s.export_stl_report(rid)
    s.stress_summary(rid)
    assert calls == []  # the finished run kept its load/support nodes
    fresh = Session(tmp_path / "d")
    assert fresh.export_stl_report(rid)[2]["checks"]["boundaries"] == first["boundaries"]
    fresh.export_stl_report(rid)
    fresh.stress_summary(rid)
    assert calls == [1]  # after a restart: resolved once, then reused


def test_per_case_values_name_their_project_cases(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)
    s.add_load(pid, LoadSpec(id="", selection=parse_selection(TIP), force=[0, 1, 0], case=3))
    rid, _ = _crafted_run(
        s, pid, lambda c, b: np.ones(b.grid.shape), lambda b: np.ones(b.grid.shape)
    )
    rec = s.store.get_run(rid)
    rec.info.history.append(
        iteration_record(IterationInfo(1, 3.0, 0.4, 0.1, 0.0, case_compliance=(1.0, 2.0)))
    )
    assert s.stress_summary(rid)["cases"] == [0, 3]
    assert summarize_run(s, s.get_run(rid))["cases"] == [0, 3]


# ---- weighted loads (bearing): nodes that carry no force are not load nodes -------------------


def test_solid_report_ignores_load_nodes_without_force(bar):
    g, rho, active, passive, loads, supports = bar
    l3 = loads["L3"]
    on_part = np.unravel_index(l3, g.node_shape)[0] == 12
    zero_off = {"L3": np.where(on_part, 1.0, 0.0)}  # the thin-air half carries nothing
    r = solid_report(rho, active, passive, g, loads, supports, load_forces_by_label=zero_off)
    b = r["boundaries"]["L3"]
    assert b["n_nodes"] == 25 and b["n_selected"] == 50 and b["off_solid"] == 0
    assert not any(w.startswith("L3:") for w in r["warnings"])
    small = {"L3": np.where(on_part, 1.0, 0.01)}  # 25 x 0.01 of 25.25 on thin air
    r = solid_report(rho, active, passive, g, loads, supports, load_forces_by_label=small)
    assert r["boundaries"]["L3"]["off_solid_force"] == pytest.approx(0.25 / 25.25)
    assert any(
        "L3: 25 of 50 loaded nodes (0.99 % of the force) touch no" in w for w in r["warnings"]
    )


def test_bearing_run_checks_count_only_the_loaded_half(tmp_path: Path):
    tube = trimesh.creation.annulus(r_min=5.0, r_max=10.0, height=10.0, sections=64)
    path = tmp_path / "tube.stl"
    tube.export(path)
    s = Session(tmp_path / "d")
    mesh = s.load_mesh(path)
    body = {
        "name": "t",
        "design_mesh": {"mesh_id": mesh.id},
        "grid": {"elements_along_longest": 20},
    }
    pid = s.create_project(ProjectIn.model_validate(body)).id
    base = {"kind": "plane", "point": [0, 0, -5], "normal": [0, 0, 1]}
    s.add_support(pid, SupportSpec(id="", selection=parse_selection(base)))
    t = [1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1]  # local Y -> world Z
    bore = {"kind": "cylinder", "transform": t, "size": [6.5, 12.0, 1.0]}
    spec = LoadSpec(id="", selection=parse_selection(bore), force=[100.0, 0, 0])
    s.add_load(pid, spec.model_copy(update={"distribution": "bearing"}))

    def stress_of(built):
        st = np.where(built.active, 1.0, 0.0)
        c = np.asarray(built.grid.origin) + built.grid.h * (np.indices(st.shape).T + 0.5)
        far = (c.T[0] < -5) & (np.abs(c.T[2]) < 2)  # the unloaded bore wall, off the base
        return np.where(far & built.active, 9.0, st)

    # material only on the +x half: the half the pin pushes into
    rid, _ = _crafted_run(s, pid, lambda c, b: np.where(c[..., 0] > -1.0, 1.0, 0.0), stress_of)
    checks = s.get_run(rid).checks
    row = checks["boundaries"]["L1"]
    assert row["n_selected"] > row["n_nodes"] > 0 and row["off_solid"] == 0
    assert not any(w.startswith("L1:") for w in checks["warnings"])
    # the same after a restart (selections resolved again)
    fresh = Session(tmp_path / "d")
    assert fresh.export_stl_report(rid)[2]["checks"]["boundaries"]["L1"] == row
    # the unloaded wall is not a boundary-condition singularity
    out = fresh.stress_summary(rid)
    assert out["max"] == 9.0 and out["at_bc"] is False


def test_symmetric_run_names_the_mirrored_keep_in_by_its_body(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir, symmetry=[{"axis": "y", "position": None}])
    s.add_zone(pid, "box", [30, 4, 10], [4, 4, 4], mode="keep_in")  # one side of y = 10 only

    def rho_of(centers, built):  # the beam stops at x = 20; the pad and its image float
        return np.where((centers[..., 0] < 20) | (built.passive == 1), 1.0, 0.0)

    rid, _ = _crafted_run(s, pid, rho_of)
    checks = s.get_run(rid).checks
    named = sorted(k for b in checks["other_bodies"] for k in b.get("keep_in", []))
    assert named == ["B2", "B2 (mirror image)"]
    text = "\n".join(checks["warnings"])
    assert "keep-in B2 (mirror image) is a separate body" in text
    assert "a keep-in (passive solid) body" not in text


def test_stress_summary_names_a_max_in_grey_material(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)

    def rho_of(centers, built):
        rho = np.ones(built.grid.shape)
        rho[10, 3, 3] = 0.2  # grey: void in the exported part
        return rho

    def stress_of(built):
        st = np.where(built.active, 1.0, 0.0)
        st[10, 3, 3], st[8, 3, 3] = 30.0, 7.0
        return st

    rid, _ = _crafted_run(s, pid, rho_of, stress_of)
    out = s.stress_summary(rid)
    assert out["max"] == 30.0 and out["rho_at_max"] == pytest.approx(0.2)
    assert out["max_solid"] == 7.0 and out["cell_solid"] == [8, 3, 3]
    assert out["max_solid_excluding_bc"] == 7.0


def test_unsupported_cells_follow_the_45_degree_rule():
    solid = np.zeros((5, 5, 4), bool)
    solid[:, :, 0] = True  # base plate
    solid[2, 2, 1] = True  # on the plate
    solid[1:4, 2, 2] = True  # a shelf: only its middle has the cell below
    act = np.ones_like(solid)
    bad = unsupported_cells(solid, act, "+z")
    assert np.argwhere(bad).tolist() == []  # the shelf ends have a face neighbour below
    solid[0, 0, 3] = True  # nothing below it, nor beside that
    assert np.argwhere(unsupported_cells(solid, act, "+z")).tolist() == [[0, 0, 3]]
    # printed downward (-z): the top layer is the base plate; of the old plate only the cell
    # under (2, 2, 1) and its 4 neighbours hang on something
    assert unsupported_cells(solid, act, "-z")[:, :, 0].sum() == 25 - 5


def test_overhanging_keep_in_is_named_before_and_after_the_run(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir, overhang="+z")
    s.add_zone(pid, "box", [30, 10, 18], [8, 8, 4], mode="keep_in")  # under the top face: B2
    s.add_zone(pid, "box", [30, 26, 12], [8, 8, 4], mode="keep_in")  # off the side, over air: B3
    stats = s.voxel_stats(pid)
    pre = [w for w in stats.warnings if w.startswith("overhang +z: keep-in")]
    assert len(pre) == 1 and "B3" in pre[0] and "B2" not in pre[0], stats.warnings

    def rho_of(centers, built):  # a support column at the clamp; both keep-ins float in void
        return np.where((centers[..., 0] < 10) | (built.passive == 1), 1.0, 0.0)

    rid, _ = _crafted_run(s, pid, rho_of)
    checks = s.get_run(rid).checks
    assert set(checks["overhang"]["by_body"]) == {"B2", "B3"}
    assert any(w.startswith("overhang +z: keep-in B2 (") for w in checks["warnings"])


def test_export_drops_debris_that_carries_nothing(examples_dir: Path, tmp_path: Path):
    s = Session(tmp_path / "d")
    pid = _cantilever(s, examples_dir)

    def rho_of(centers, built):
        rho = np.ones(built.grid.shape)
        x, y, z = (centers[..., i] for i in range(3))
        rho[(x > 20) & (x < 40) & (z > 12)] = 0.0  # a notch
        rho[(abs(x - 30) < 2) & (abs(y - 10) < 2) & (abs(z - 18) < 2)] = 1.0  # a speck in it
        return rho

    rid, _ = _crafted_run(s, pid, rho_of)
    _, _, plain = s.export_stl_report(rid)
    assert plain["bodies"] == 2
    _, _, clean = s.export_stl_report(rid, drop_debris=True)
    assert clean["bodies"] == 1 and clean["debris_dropped"]["count"] == 1
    assert clean["checks"]["n_bodies"] == 1
