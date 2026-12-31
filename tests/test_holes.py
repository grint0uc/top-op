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


def test_trimmed_bores_keep_their_size_off_the_grid_and_go_through_a_taller_boss(
    tmp_path, examples_dir
):
    # at eal 36 the voxel faces miss the Ø6 bore wall: the trim alone left it up to Ø7.3
    s = Session(tmp_path)
    pid, rid = _bracket_run(s, examples_dir, 36)
    part = _stl(s.export_stl_report(rid)[0])
    for z in (3.0, 5.0, 7.0):
        assert not part.contains(_ring_points(20, 8, 2.9, z)).any()
        assert part.contains(_ring_points(20, 8, 3.1, z)).all()
    assert part.volume == pytest.approx(s.store.design_world(s.store.get_run(rid)).volume, 1e-3)
    # a keep-in boss over S11 that stands 5 above the plate (z 0..10): the hole goes through it
    zone = s.add_zone(pid, "cylinder", [20, 8, 7.5], [7, 15], "keep_in", axis="z", name="boss")
    assert any("S11" in w for w in zone["warnings"])
    part = _stl(s.export_stl_report(_solid_run(s, pid))[0])
    for z in (5.0, 12.5):
        assert not part.contains(_ring_points(20, 8, 2.9, z)).any()
        assert part.contains(_ring_points(20, 8, 5.0, z)).all()
    assert part.bounds[1][2] == pytest.approx(60, abs=1e-6)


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


def test_rest_download_trims_like_the_mcp_export(tmp_path, examples_dir, monkeypatch):
    from fastapi.testclient import TestClient

    from topop.server.app import app

    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path))
    s = Session(tmp_path)
    pid = _project(s, examples_dir / "bracket.stl", 40)
    s.add_support(pid, SupportSpec(id="", selection=s.label_selection(pid, "S11,S13")))
    s.add_load(pid, LoadSpec(id="", selection=s.label_selection(pid, "S9"), force=[0, 0, -1]))
    s.add_zone(pid, "box", [20, 8, 5], [12, 12, 10], "keep_in", name="boss")  # over the bore S11
    s.add_zone(pid, "box", [85, 30, 5], [10, 20, 10], "keep_in", name="pad")
    rid = _solid_run(s, pid)
    with TestClient(app) as api:
        res = api.get(f"/api/runs/{rid}/result.stl", params={"smooth": 0})
        assert res.status_code == 200 and "x-topop-warnings" not in res.headers
        raw = api.get(f"/api/runs/{rid}/result.stl", params={"smooth": 0, "trim": False})
    part = _stl(res.content)
    assert part.bounds[1][0] == pytest.approx(90, abs=1e-6)  # the pad is kept
    assert not part.contains(_ring_points(20, 8, 2.85)).any()  # the boss does not fill the bore
    assert _stl(raw.content).contains(_ring_points(20, 8, 2.6)).any()
    assert len(part.faces) == len(_stl(s.export_stl_report(rid)[0]).faces)  # as export_stl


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


def test_solid_keep_in_over_a_bare_hole_warns_and_the_export_keeps_the_hole(tmp_path, examples_dir):
    s = Session(tmp_path)
    pid = _project(s, examples_dir / "bracket.stl", 40)
    s.add_support(pid, SupportSpec(id="", selection=s.label_selection(pid, "S13")))
    s.add_load(pid, LoadSpec(id="", selection=s.label_selection(pid, "S9"), force=[0, 0, -1]))
    assert not any("fills the hole" in w for w in s.voxel_stats(pid).warnings)
    ring = s.add_zone(pid, None, None, None, target="S11", wall=4)
    assert "warnings" not in ring  # a ring leaves the bore empty
    solid = s.add_zone(pid, "cylinder", [20, 8, 5], [7, 10], "keep_in", axis="z", name="boss")
    assert [w for w in solid["warnings"] if w.startswith("B3 (boss) fills the hole S11 ")]
    assert any(w.startswith("B3 (boss) fills the hole S11 ") for w in s.voxel_stats(pid).warnings)
    rid = _solid_run(s, pid)
    data, warnings, report = s.export_stl_report(rid)
    assert report["trimmed"] and warnings == [], warnings
    part = _stl(data)
    assert not part.contains(_ring_points(20, 8, 2.85)).any()  # the bore is open again
    assert part.contains(_ring_points(20, 8, 3.3)).all()
    raw = _stl(s.export_stl_report(rid, trim=False)[0])
    assert raw.contains(_ring_points(20, 8, 1.5)).all()  # the optimizer had it solid


def test_trim_leaves_out_keep_ins_that_only_add_a_voxel_staircase(tmp_path):
    from trimesh.proximity import signed_distance

    from topop.core.export import density_to_mesh, trim_to_zones
    from topop.core.problem import Grid

    design = trimesh.creation.cylinder(radius=10, height=20, sections=64)
    h = 1.3
    grid = Grid(origin=(-11.7, -11.7, -11.7), h=h, shape=(18, 18, 18))
    c = np.asarray(grid.origin) + h * (np.indices(grid.shape).reshape(3, -1).T + 0.5)
    inside = design.contains(c).reshape(grid.shape)
    region = inside & (c[:, 0].reshape(grid.shape) > 2)  # a "thickened R#" against the skin
    keep_in = density_to_mesh(region.astype(np.float32), grid, 0.5, 0)
    full = density_to_mesh(inside.astype(np.float32), grid, 0.5, 0)
    assert -signed_distance(design, keep_in.vertices).min() > 0.3 * h  # it pokes out

    out, warnings = trim_to_zones(full, design, [("B2", keep_in)], tol=h)
    assert warnings == []
    assert -signed_distance(design, out.sample(3000, seed=0)).min() < 1e-5
    pad = trimesh.creation.box(extents=(4, 4, 4))
    pad.apply_translation([11, 0, 0])  # a real pad outside the design is still kept
    both = trimesh.boolean.union([full, pad], engine="manifold")
    out, warnings = trim_to_zones(both, design, [("B2", keep_in), ("B3", pad)], tol=h)
    assert warnings == [] and out.bounds[1][0] == pytest.approx(13, abs=1e-6)


def test_find_bores_takes_closed_concave_cylinders_only():
    from topop.core.loads import find_bores

    plate = trimesh.creation.box(extents=(60, 30, 10))
    hole = trimesh.creation.cylinder(radius=4, height=30, sections=32)
    hole.apply_translation([-15, 0, 0])
    boss = trimesh.creation.cylinder(radius=5, height=10, sections=32)
    boss.apply_translation([15, 0, 10])
    mesh = trimesh.boolean.union(
        [trimesh.boolean.difference([plate, hole], engine="manifold"), boss], engine="manifold"
    )
    n = np.asarray(mesh.face_normals)
    ctr = np.asarray(mesh.triangles_center)
    side = np.abs(n[:, 2]) < 1e-6
    bore = np.flatnonzero(side & (np.linalg.norm(ctr[:, :2] - [-15, 0], axis=1) < 4.5))
    outer = np.flatnonzero(
        side & (np.linalg.norm(ctr[:, :2] - [15, 0], axis=1) < 5.5) & (ctr[:, 2] > 5)
    )
    half = bore[ctr[bore, 1] > 0], bore[ctr[bore, 1] <= 0]
    arc = bore[ctr[bore, 0] > -15]  # half a bore alone is an arc, no bore
    found = find_bores(mesh, [bore, outer])
    assert [b.groups for b in found] == [(0,)]
    b = found[0]
    np.testing.assert_allclose(b.axis.radius, 4, rtol=0.01)
    assert b.hi - b.lo == pytest.approx(10, abs=1e-6) and b.outer >= 4 - 1e-9
    assert b.volume().contains([[-15, 0, 0], [-15, 3.9, 0]]).all()
    assert [b.groups for b in find_bores(mesh, [*half])] == [(0, 1)]  # a STEP split bore
    assert find_bores(mesh, [arc]) == []


def test_write_outputs_says_an_open_design_was_not_trimmed(tmp_path):
    box = trimesh.creation.box(extents=(40, 10, 10))
    box.update_faces(np.arange(len(box.faces)) != 0)
    box.export(tmp_path / "open.stl")
    s = Session(tmp_path / "d")
    pid = _project(s, tmp_path / "open.stl", 16)
    s.add_support(pid, SupportSpec(id="", selection=parse("box", [[-21, -6, -6], [-19, 6, 6]])))
    s.add_load(
        pid, LoadSpec(id="", selection=parse("box", [[19, -6, -6], [21, 6, 6]]), force=[0, 0, -1])
    )
    result = s.write_outputs(_solid_run(s, pid), tmp_path / "out")
    assert not result.get("trimmed")
    assert any(
        w.startswith("not trimmed to the design (the design mesh is not watertight)")
        for w in result["warnings"]
    )


def test_preview_is_trimmed_like_the_export(tmp_path, examples_dir):
    s = Session(tmp_path)
    _, rid = _bracket_run(s, examples_dir, 24)
    png, warnings = s.render_result(rid)
    assert warnings == [] and png == s.render_result(rid, trim=True)[0]
    assert png != s.render_result(rid, trim=False)[0]


def test_trim_after_a_restart_survives_a_missing_reference_mesh(tmp_path, examples_dir):
    from topop.server.store import NotFoundError

    s = Session(tmp_path)
    pid, _ = _bracket_run(s, examples_dir, 24)
    zone = s.add_zone(pid, "box", [85, 30, 5], [10, 20, 10], "keep_in", name="pad")
    rid = _solid_run(s, pid)
    rec = s.store.get_run(rid)
    rec.built = None  # as after a restart: meshes reload from the store
    gone = zone["ref_model"].mesh_id
    real = s.store.get_mesh

    def get_mesh(mesh_id):
        if mesh_id == gone:
            raise NotFoundError(mesh_id)
        return real(mesh_id)

    s.store.get_mesh = get_mesh
    data, warnings, report = s.export_stl_report(rid)
    assert report["trimmed"], warnings
    assert warnings == ["keep-in B2 (pad): its mesh is gone, not used"]
    assert _stl(data).bounds[1][0] == pytest.approx(80, abs=1e-6)


def test_thin_plate_warning_is_not_hidden_by_a_boss(tmp_path):
    plate = trimesh.creation.box(extents=(120, 40, 4))
    boss = trimesh.creation.box(extents=(12, 12, 14))
    boss.apply_translation([40, 0, 9])
    mesh = trimesh.boolean.union([plate, boss], engine="manifold")
    mesh.export(tmp_path / "boss.stl")
    s = Session(tmp_path / "s")
    pid = _project(s, tmp_path / "boss.stl", 40)
    assert any(w.startswith("most of the part is at most 2 element layers thick") for w in
               s.voxel_stats(pid).warnings)  # fmt: skip


def test_default_export_without_the_design_mesh_says_it_is_gone(tmp_path, examples_dir):
    from topop.server.store import NotFoundError

    s = Session(tmp_path)
    _, rid = _bracket_run(s, examples_dir, 16)
    rec = s.store.get_run(rid)
    rec.built = None  # as after a restart, with the design mesh file deleted
    gone, real = rec.project.design_mesh.mesh_id, s.store.get_mesh

    def get_mesh(mesh_id):
        if mesh_id == gone:
            raise NotFoundError(mesh_id)
        return real(mesh_id)

    s.store.get_mesh = get_mesh
    _, warnings, report = s.export_stl_report(rid)
    assert not report["trimmed"]
    assert any("(the design mesh is not available)" in w for w in warnings), warnings
    assert not any("not watertight" in w for w in warnings)
