"""Symmetry-plane set-up checks (core/symcheck.py) and zone labels in domain warnings."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import trimesh

from topop.agent import Session
from topop.core import symcheck
from topop.core.problem import Grid, Load, Support, SymmetryPlane
from topop.server.schemas import LoadSpec, ProjectIn, SupportSpec


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("TOPOP_DATA_DIR", str(d))
    return d


def arm(tmp_path: Path, s: Session, size=(20.0, 16.0, 6.0)) -> str:
    """Drone-arm-like box x 0..20, y -8..8, z 0..6 at h = 1 (grid origin y = -9 with padding):
    y = +-3.5 are voxel centres."""
    box = trimesh.creation.box(extents=size)
    box.apply_translation([size[0] / 2, 0.0, size[2] / 2])
    path = tmp_path / "arm.stl"
    box.export(path)
    mesh = s.load_mesh(path)
    body = {"design_mesh": {"mesh_id": mesh.id}, "grid": {"elements_along_longest": 20}}
    return s.create_project(ProjectIn.model_validate(body)).id


def boundaries(s: Session, pid: str, loads, supports=None) -> None:
    for sp in supports or [{"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}]:
        fix = sp.pop("fix", [True, True, True])
        s.add_support(pid, SupportSpec.model_validate({"id": "", "selection": sp, "fix": fix}))
    for ld in loads:
        s.add_load(pid, LoadSpec.model_validate({"id": "", **ld}))


def top(within=None) -> dict:
    sel = {"kind": "normal", "mesh_id": "design", "direction": [0, 0, 1], "angle_deg": 10}
    if within is not None:
        sel["within"] = within
    return sel


def sym_warnings(stats) -> list[str]:
    return [w for w in stats.warnings if w.startswith("symmetry")]


def test_keep_in_on_voxel_centres_is_symmetrized_and_named(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    boundaries(s, pid, [{"selection": top(), "force": [0, 0, -1]}])
    # clamp pad y -3.5..3.5: both y faces on voxel centres, so the scanline fills one side only
    s.add_zone(pid, "box", [3.0, 0.0, 3.0], [6.0, 7.0, 6.0], "keep_in", name="clamp pad")
    plain = s.store.get_domain(s.get_project(pid))
    solid = plain.passive == 1
    assert (solid != solid[:, ::-1, :]).any()  # the voxelization itself is half-open

    s.set_params(pid, symmetry=[{"axis": "y", "position": 0.0}])
    stats = s.voxel_stats(pid)
    (w,) = sym_warnings(stats)
    assert "keep_in B2 (clamp pad)" in w and "makes the mirror image" in w
    assert "voxel centres" in w and "one voxel layer" in w
    assert stats.n_passive_solid > int(solid.sum())

    info = s.run(pid, max_iter=2)
    assert any("B2 (clamp pad)" in x for x in info.stats.warnings)
    rho, _, _, passive = s.store.run_result(s.store.get_run(info.id))
    assert np.array_equal(passive, passive[:, ::-1, :])  # grid is symmetric about y = 0
    assert np.allclose(rho, rho[:, ::-1, :])


def test_one_sided_keep_in_is_not_blamed_on_voxel_centres(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    boundaries(s, pid, [{"selection": top(), "force": [0, 0, -1]}])
    # a boss on the +y side only (y 2..6): its mirror is a new zone, not a voxel layer
    s.add_zone(pid, "box", [10.0, 4.0, 3.0], [4.0, 4.0, 2.0], "keep_in", name="boss")
    s.set_params(pid, symmetry=[{"axis": "y", "position": 0.0}])
    stats = s.voxel_stats(pid)
    (w,) = sym_warnings(stats)
    assert "keep_in B2 (boss)" in w and "not symmetric about the plane" in w
    assert "voxel centres" not in w
    k = int(w.split("adds its mirror image (")[1].split(" cells")[0])
    assert k == int(w.split("[")[1].split(" cells")[0]) > 0  # its whole mirror image is added

    # two planes: the boss is copied about each plane and the copies again (4 images)
    s.set_params(pid, symmetry=[{"axis": "y", "position": 0.0}, {"axis": "x", "position": 7.0}])
    stats = s.voxel_stats(pid)
    (total,) = [w for w in sym_warnings(stats) if w.startswith("symmetry:")]
    before, after = (int(x) for x in total.split(", ")[-1].split(" passive")[0].split(" -> "))
    assert after == 4 * before == stats.n_passive_solid
    assert all("voxel centres" not in w for w in sym_warnings(stats))


def test_symmetric_keep_in_gives_no_warning(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    boundaries(s, pid, [{"selection": top(), "force": [0, 0, -1]}])
    s.add_zone(pid, "box", [3.0, 0.0, 3.0], [6.0, 8.0, 6.0], "keep_in", name="pad")
    s.set_params(pid, symmetry=[{"axis": "y", "position": None}])
    assert sym_warnings(s.voxel_stats(pid)) == []


def test_asymmetric_keep_out_is_named(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    boundaries(s, pid, [{"selection": top(), "force": [0, 0, -1]}])
    s.add_zone(pid, "box", [10.0, 5.0, 3.0], [4.0, 4.0, 10.0], "keep_out", name="bolt head")
    s.set_params(pid, symmetry=[{"axis": "y", "position": 0.0}])
    ws = sym_warnings(s.voxel_stats(pid))
    assert any("keep_out B2 (bolt head)" in w for w in ws), ws


def test_half_span_load_warns_and_full_span_does_not(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    sup = [
        {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]},
        {"kind": "plane", "point": [20, 0, 0], "normal": [1, 0, 0]},
    ]
    boundaries(s, pid, [{"selection": top(), "force": [0, 0, -1]}], sup)
    half = {"selection": top([[-1, -9, -1], [10, 9, 7]]), "force": [0, 0, -1], "case": 1}
    s.add_load(pid, LoadSpec.model_validate({"id": "", **half}))
    s.set_params(pid, symmetry=[{"axis": "x", "position": None}])
    ws = sym_warnings(s.voxel_stats(pid))
    assert len(ws) == 1 and "load case 1 (L2)" in ws[0], ws
    info = s.run(pid, max_iter=1)
    assert any("load case 1 (L2)" in w for w in info.stats.warnings)


def test_voxel_stats_checks_the_loads_as_the_run_builds_them(tmp_path, monkeypatch):
    """voxel_stats must judge the run's nodal forces (build.core_load: bearing/area weights,
    remote point), not an equal split: a +y "bearing" load on a symmetric surface puts its
    weight on the +y side, whose mirror is neither +F nor -F."""
    from topop.server import build

    def core_load(ld, nodes, domain, case):
        y = (
            domain.grid.origin[1]
            + domain.grid.h * np.unravel_index(nodes, domain.grid.node_shape)[1]
        )
        return Load(nodes=nodes, force=tuple(ld.force), case=case, weights=(y > 0) + 0.01)

    s = Session()
    pid = arm(tmp_path, s)
    boundaries(s, pid, [{"selection": top(), "force": [0, 1, 0]}])
    s.set_params(pid, symmetry=[{"axis": "y", "position": 0.0}])
    assert sym_warnings(s.voxel_stats(pid)) == []  # equal split: mirrors to -F
    monkeypatch.setattr(build, "core_load", core_load, raising=False)
    (w,) = sym_warnings(s.voxel_stats(pid))
    assert "load case 0 (L1)" in w


def test_antisymmetric_and_mirror_pair_cases_are_fine(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    boundaries(
        s,
        pid,
        [
            {"selection": top(), "force": [0, 1, 0]},  # mirrors to -F about y: same compliance
            {"selection": top([[-1, 0, -1], [21, 9, 7]]), "force": [0, 0, -1], "case": 1},
            {"selection": top([[-1, -9, -1], [21, 0, 7]]), "force": [0, 0, -1], "case": 2},
        ],
    )
    s.set_params(pid, symmetry=[{"axis": "y", "position": 0.0}])
    assert sym_warnings(s.voxel_stats(pid)) == []  # case 2 is the mirror image of case 1
    s.add_load(
        pid, LoadSpec.model_validate({"id": "", "selection": top(), "force": [0, 1, -2], "case": 3})
    )
    (w,) = sym_warnings(s.voxel_stats(pid))
    assert "load case 3 (L4)" in w


def test_pin_and_roller_supports_warn_under_a_mid_span_plane(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    pin = {"kind": "plane", "point": [0, 0, 0], "normal": [1, 0, 0]}
    roller = {"kind": "plane", "point": [20, 0, 0], "normal": [1, 0, 0], "fix": [False, True, True]}
    boundaries(s, pid, [{"selection": top(), "force": [0, 0, -1]}], [pin, roller])
    s.set_params(pid, symmetry=[{"axis": "x", "position": None}])
    (w,) = sym_warnings(s.voxel_stats(pid))
    assert "supports (F1)" in w  # F1 TTT mirrors onto the x-free roller F2
    s.set_params(pid, symmetry=[{"axis": "y", "position": None}])  # both are y-symmetric
    assert sym_warnings(s.voxel_stats(pid)) == []


def test_zone_warnings_name_the_body(tmp_path):
    s = Session()
    pid = arm(tmp_path, s)
    s.add_zone(pid, "box", [3.0, 0.0, 3.0], [6.0, 8.0, 6.0], "keep_in", name="deck")
    s.add_zone(pid, "box", [100.0, 0.0, 3.0], [4.0, 4.0, 4.0], "keep_out", name="walkway clearance")
    ws = s.voxel_stats(pid).warnings
    assert "keep_out B3 (walkway clearance) removes no elements" in ws, ws
    assert not any("keep_out 0" in w for w in ws)


# ---- core ---------------------------------------------------------------------------------------


def test_moment_load_mirror_check():
    grid = Grid(origin=(0.0, -4.0, 0.0), h=1.0, shape=(4, 8, 4))
    active = np.ones(grid.shape, dtype=bool)
    passive = np.zeros(grid.shape, dtype=np.int8)
    ix, iy, iz = np.meshgrid(np.arange(5), np.arange(9), [4], indexing="ij")
    nodes = grid.node_ids(ix.ravel(), iy.ravel(), iz.ravel()).astype(np.int64)
    plane = [SymmetryPlane("y", 0.0)]
    # a torque about y is an axial vector: mirrored about y it stays M -> symmetric
    ok = [Load(nodes, (0.0, 0.0, 0.0), moment=(0.0, 5.0, 0.0))]
    assert symcheck.check(grid, active, passive, plane, ok) == []
    # a torque about z mirrors to -M: antisymmetric, compliance unchanged
    anti = [Load(nodes, (0.0, 0.0, 0.0), moment=(0.0, 0.0, 5.0))]
    assert symcheck.check(grid, active, passive, plane, anti) == []
    # force + torque about z: mirror is (F, -M) -> neither +- the field
    bad = [Load(nodes, (0.0, 0.0, -1.0), moment=(0.0, 0.0, 5.0))]
    (w,) = symcheck.check(grid, active, passive, plane, bad, ["L1"])
    assert "load case 0 (L1)" in w
    sup = [Support(nodes[: nodes.size // 2])]
    (w,) = symcheck.check(grid, active, passive, plane, supports=sup, support_labels=["F1"])
    assert "supports (F1)" in w


def test_symmetrize_passive_closes_the_orbit_of_two_planes():
    active = np.ones((6, 6, 3), dtype=bool)
    passive = np.zeros(active.shape, dtype=np.int8)
    passive[0, 1, 0] = 1
    grid = Grid(origin=(0.0, 0.0, 0.0), h=1.0, shape=active.shape)
    planes = symcheck.snap_planes(grid, active, [SymmetryPlane("x"), SymmetryPlane("y")])
    out, added = symcheck.symmetrize_passive(active, passive, planes)
    assert added == 3 and out[5, 1, 0] == out[0, 4, 0] == out[5, 4, 0] == 1
    active[5, 4, 0] = False  # an inactive mirror is never made passive
    out, added = symcheck.symmetrize_passive(active, passive, planes)
    assert added == 2 and out[5, 4, 0] == 0
