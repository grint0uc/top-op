"""Holes survive: keep-in rings around bores, zones that bury load/support faces, resolution."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import trimesh

from topop.agent import Session
from topop.server.schemas import IDENTITY, LoadSpec, MeshRef, ProjectIn, SupportSpec

# examples/bracket.stl: S11 / S13 = the Ø6 bolt bores at (20, 8) / (20, 52), axis Z, z 0..10;
# S9 = the Ø12 pin hole along X at y=30, z=35 through the wall x 0..10


def _project(session: Session, mesh: Path, eal: int = 36) -> str:
    info = session.load_mesh(mesh)
    body = ProjectIn(
        name=mesh.stem,
        design_mesh=MeshRef(mesh_id=info.id, transform=list(IDENTITY)),
        grid={"elements_along_longest": eal},
        params={"max_iter": 5},
    )
    return session.create_project(body).id


def _support_nodes(session: Session, pid: str) -> int:
    return session.boundaries(pid)["supports"][0]["n_nodes"]


def test_solid_keep_in_over_a_bore_is_reported_and_a_ring_keeps_it_open(tmp_path, examples_dir):
    s = Session(tmp_path)
    pid = _project(s, examples_dir / "bracket.stl")
    s.add_support(pid, SupportSpec(id="", selection=s.label_selection(pid, "S11")))
    bare = _support_nodes(s, pid)
    n_active = s.voxel_stats(pid).n_active

    ring = s.add_zone(pid, None, None, None, target="S11", wall=4)
    assert ring["body"] == "B2" and ring["mode"] == "keep_in" and ring["kind"] == "ring"
    np.testing.assert_allclose(ring["inner_radius"], 3.0, atol=0.05)
    np.testing.assert_allclose(ring["radius"], 7.0, atol=0.05)
    np.testing.assert_allclose(ring["height"], 10.0, atol=1e-4)
    np.testing.assert_allclose(np.abs(ring["axis"]), [0, 0, 1], atol=1e-6)
    np.testing.assert_allclose(ring["center"], [20, 8, 5], atol=0.05)
    assert "warnings" not in ring
    stats = s.voxel_stats(pid)
    assert stats.n_active == n_active  # the ring is inside the plate: the bore stays empty
    assert stats.n_passive_solid > 0
    assert _support_nodes(s, pid) == bare
    assert not any("buries" in w for w in stats.warnings)

    solid = s.add_zone(pid, "cylinder", [20, 8, 5], [7, 10], "keep_in", axis="z")
    assert solid["body"] == "B3"
    assert any(w.startswith("B3") and "F1's surface (S11)" in w for w in solid["warnings"])
    assert s.voxel_stats(pid).n_active > n_active  # the bore is filled
    assert _support_nodes(s, pid) < bare
    assert any("F1's surface" in w for w in s.voxel_stats(pid).warnings)


def test_bearing_error_names_the_zone_that_fills_the_bore(tmp_path, examples_dir):
    s = Session(tmp_path)
    pid = _project(s, examples_dir / "bracket.stl")
    s.add_load(
        pid,
        LoadSpec(
            id="", selection=s.label_selection(pid, "S9"), force=[0, 0, -10], distribution="bearing"
        ),
    )
    assert not any("bearing" in w for w in s.voxel_stats(pid).warnings)
    s.add_zone(pid, "cylinder", [5, 30, 35], [10, 10], "keep_in", axis="x", name="eye")
    warnings = s.voxel_stats(pid).warnings
    err = next(w for w in warnings if "bearing distribution" in w)
    assert err.endswith("B2 (eye) fills that bore")
    assert any(w.startswith("B2 (eye) buries") and "bearing load fails" in w for w in warnings)


def test_add_zone_ring_and_axis_names(tmp_path, examples_dir):
    s = Session(tmp_path)
    pid = _project(s, examples_dir / "cantilever.stl")
    out = s.add_zone(pid, "cylinder", [30, 10, 10], [6, 20], "keep_out", axis="-x", inner_radius=2)
    assert out["kind"] == "ring" and out["inner_radius"] == 2
    np.testing.assert_allclose(out["axis"], [-1, 0, 0], atol=1e-9)
    body = s.entities(pid, regions=False).bodies[1]
    b = np.asarray(body["bbox"])
    np.testing.assert_allclose(b[1] - b[0], [20, 12, 12], atol=0.05)
    with pytest.raises(ValueError, match="axis must be x, y, z"):
        s.add_zone(pid, "cylinder", [30, 10, 10], [6, 20], axis="w")
    with pytest.raises(ValueError, match="inner_radius must be"):
        s.add_zone(pid, "cylinder", [30, 10, 10], [6, 20], inner_radius=6)
    with pytest.raises(ValueError, match="inner_radius applies to cylinders"):
        s.add_zone(pid, "box", [30, 10, 10], [6, 6, 6], inner_radius=1)
    with pytest.raises(ValueError, match="target and wall go together"):
        s.add_zone(pid, None, None, None, target="S1")
    with pytest.raises(ValueError, match="not a cylinder"):
        s.add_zone(pid, None, None, None, target="S1", wall=2)  # a flat end face


def _plate_with_hole(path: Path, thick: float, r: float) -> Path:
    plate = trimesh.creation.box(extents=(120, 40, thick))
    hole = trimesh.creation.cylinder(radius=r, height=3 * thick, sections=64)
    hole.apply_translation([-45, 0, 0])
    mesh = trimesh.boolean.difference([plate, hole], engine="manifold")
    assert mesh.is_watertight
    mesh.export(path)
    return path


def test_voxel_stats_warns_about_thin_plates_and_small_holes(tmp_path):
    s = Session(tmp_path)
    pid = _project(s, _plate_with_hole(tmp_path / "plate.stl", 4.0, 4.0), eal=40)
    facets = s.describe_mesh("design", top=0, project_id=pid)["facets"]
    bore = next(f["label"] for f in facets if f["kind"] == "cylinder")
    s.add_load(
        pid,
        LoadSpec(
            id="", selection=s.label_selection(pid, bore), force=[-10, 0, 0], distribution="bearing"
        ),
    )
    warnings = s.voxel_stats(pid).warnings
    assert any("element layers thick" in w and "elements_along_longest >=" in w for w in warnings)
    assert any(w.startswith("L1 is on a hole of radius 4") for w in warnings)

    thick = Session(tmp_path / "b")
    pid = _project(thick, _plate_with_hole(tmp_path / "thick.stl", 20.0, 8.0), eal=40)
    assert not any("element layers" in w or "on a hole" in w for w in thick.voxel_stats(pid).warnings)
