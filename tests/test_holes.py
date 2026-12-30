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
    assert not any(
        "element layers" in w or "on a hole" in w for w in thick.voxel_stats(pid).warnings
    )


def _solid_run(s: Session, pid: str) -> str:
    """A finished run whose density is 1 on every active element (no optimization)."""
    from topop.server.build import build_problem
    from topop.server.schemas import VoxelStats

    project, domain = s._domain(pid)
    built = build_problem(project, domain.meshes_world, domain)
    rec = s.store.new_run(project, built, VoxelStats(**built.stats))
    s._finish(rec, "done", "crafted", rho=built.active.astype(float), outcome="max_iter")
    return rec.info.id


def _bracket_run(s: Session, examples_dir: Path, eal: int = 40) -> tuple[str, str]:
    pid = _project(s, examples_dir / "bracket.stl", eal)
    s.add_support(pid, SupportSpec(id="", selection=s.label_selection(pid, "S11,S13")))
    s.add_load(pid, LoadSpec(id="", selection=s.label_selection(pid, "S9"), force=[0, 0, -1]))
    return pid, _solid_run(s, pid)


def _stl(data: bytes) -> trimesh.Trimesh:
    import io

    return trimesh.load(io.BytesIO(data), file_type="stl")


def _ring_points(cx: float, cy: float, r: float, z: float = 5.0) -> np.ndarray:
    a = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    return np.column_stack([cx + r * np.cos(a), cy + r * np.sin(a), np.full(a.size, z)])


def test_default_export_is_trimmed_so_bolt_holes_keep_their_size(tmp_path, examples_dir):
    s = Session(tmp_path)
    _, rid = _bracket_run(s, examples_dir)
    data, warnings, report = s.export_stl_report(rid)
    assert report["trimmed"] and not any("not trimmed" in w for w in warnings)
    part = _stl(data)
    assert not part.contains(_ring_points(20, 8, 2.85)).any()  # the Ø6 bore is open to r 3
    assert part.contains(_ring_points(20, 8, 3.3)).all()  # and its wall is right outside it
    assert part.bounds[0][2] == pytest.approx(0, abs=1e-6)  # the seat is the CAD face
    raw = _stl(s.export_stl_report(rid, trim=False)[0])
    assert raw.contains(_ring_points(20, 8, 2.6)).any()  # the voxel skin narrows the bore


def test_trim_keeps_keep_ins_outside_the_design_and_clears_keep_outs(tmp_path, examples_dir):
    s = Session(tmp_path)
    pid = _project(s, examples_dir / "bracket.stl", 40)
    s.add_support(pid, SupportSpec(id="", selection=s.label_selection(pid, "S11,S13")))
    s.add_load(pid, LoadSpec(id="", selection=s.label_selection(pid, "S9"), force=[0, 0, -1]))
    s.add_zone(pid, "box", [85, 30, 5], [10, 20, 10], "keep_in", name="pad")
    s.add_zone(pid, "cylinder", [50, 30, 5], [4.3, 30], "keep_out", axis="z", name="pin")
    rid = _solid_run(s, pid)
    data, warnings, report = s.export_stl_report(rid)
    assert report["trimmed"] and warnings == [], warnings
    part = _stl(data)
    assert part.bounds[1][0] == pytest.approx(90, abs=1e-6)  # the pad reaches past x = 80
    assert not part.contains(_ring_points(50, 30, 4.2)).any()  # nothing inside the keep-out
    assert part.contains(_ring_points(50, 30, 6.0)).all()
    _, raw_warnings, _ = s.export_stl_report(rid, trim=False)
    assert not any("outside the design" in w for w in raw_warnings)  # the pad explains it


def test_export_of_an_open_design_says_it_is_not_trimmed(tmp_path):
    box = trimesh.creation.box(extents=(40, 10, 10))
    box.update_faces(np.arange(len(box.faces)) != 0)  # a missing triangle: not watertight
    box.export(tmp_path / "open.stl")
    s = Session(tmp_path / "d")
    pid = _project(s, tmp_path / "open.stl", 16)
    s.add_support(pid, SupportSpec(id="", selection=parse("box", [[-21, -6, -6], [-19, 6, 6]])))
    s.add_load(
        pid, LoadSpec(id="", selection=parse("box", [[19, -6, -6], [21, 6, 6]]), force=[0, 0, -1])
    )
    rid = _solid_run(s, pid)
    _, warnings, report = s.export_stl_report(rid)
    assert not report["trimmed"]
    assert any(
        w.startswith("not trimmed to the design (the design mesh is not watertight)")
        for w in warnings
    )


def parse(kind: str, box: list) -> object:
    from topop.agent import parse_selection

    return parse_selection({"kind": kind, "min": box[0], "max": box[1]})


def test_mcp_add_zone_ring_and_bearing_error_names_the_zone(tmp_path, examples_dir, monkeypatch):
    import json

    import anyio
    from mcp import Client

    from topop.mcp_server import create_server

    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path / "data"))

    async def data(client, tool, **args):
        res = await client.call_tool(tool, args)
        assert not res.is_error, res.content[0].text
        return json.loads(res.content[0].text)

    async def scenario(client):
        mesh = await data(client, "load_mesh", path=str(examples_dir / "bracket.stl"))
        made = await data(client, "create_project", name="b", design_mesh_id=mesh["id"],
                          elements_along_longest=36, max_iter=5)  # fmt: skip
        pid = made["project_id"]
        ring = await data(client, "add_zone", project_id=pid, target="S9", wall=4)
        assert ring["body"] == "B2" and ring["kind"] == "ring" and ring["mode"] == "keep_in"
        load = await data(client, "add_load", project_id=pid, target="S9", force=[0, 0, -10],
                          distribution="bearing")  # fmt: skip
        assert "error" not in load
        solid = await data(client, "add_zone", project_id=pid, kind="cylinder",
                           center=[5, 30, 35], size=[10, 10], mode="keep_in", axis="x")  # fmt: skip
        assert any(w.startswith("B3") and "bearing load fails" in w for w in solid["warnings"])
        again = await data(client, "add_load", project_id=pid, target="S9", force=[0, 0, -10],
                           distribution="bearing")  # fmt: skip
        assert "B3 (keep-in cylinder) fills that bore" in again["error"]

    async def main():
        async with Client(create_server()) as client:
            await scenario(client)

    anyio.run(main)
