"""Numbered entities (topop.entities): label grammar, deterministic numbering, regions, the shared
selection, viewer payloads, and the REST API the browser viewer uses."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from topop import entities as ent
from topop.agent import Session
from topop.server.app import app
from topop.server.schemas import (
    IDENTITY,
    FacetSelection,
    LoadSpec,
    MeshRef,
    PlaneSelection,
    ProjectIn,
    SupportSpec,
)
from topop.server.ui_resource import PLACEHOLDER


def _decode(s: str, dtype: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(s), dtype=dtype)


def _project(session: Session, mesh: Path, transform: list[float] | None = None, **params) -> str:
    info = session.load_mesh(mesh)
    body = ProjectIn(
        name=mesh.stem,
        design_mesh=MeshRef(mesh_id=info.id, transform=transform or list(IDENTITY)),
        grid={"elements_along_longest": 16},
        params={"max_iter": 20, **params},
    )
    return session.create_project(body).id


def _setup_cantilever(session: Session, pid: str) -> None:
    session.add_support(pid, SupportSpec(id="", selection=session.label_selection(pid, "S5")))
    session.add_load(
        pid, LoadSpec(id="", selection=session.label_selection(pid, "S6"), force=[0, 0, -1])
    )


@pytest.fixture(scope="module")
def solved(tmp_path_factory, examples_dir) -> tuple[Session, str, str]:
    """A tiny finished cantilever run (16 elements, 20 iterations) shared by the module."""
    session = Session(tmp_path_factory.mktemp("solved"))
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    info = session.run(pid)
    assert info.status == "done"
    return session, pid, info.id


# ---- labels -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("S3", ["S3"]),
        ("s3, S5-S7", ["S3", "S5", "S6", "S7"]),
        ("S5-7 L1;F2", ["S5", "S6", "S7", "L1", "F2"]),
        ("R2 - R4", ["R2", "R3", "R4"]),
        ("B1,B1,S2", ["B1", "S2"]),
        (["S3", "R1-2"], ["S3", "R1", "R2"]),
        ("", []),
    ],
)
def test_parse_labels(text, want):
    assert ent.parse_labels(text) == want


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("X3", "unknown label kind"),
        ("S", "cannot read label"),
        ("S0", "numbers start at 1"),
        ("S7-S5", "low to high"),
        ("S3-L5", "one kind"),
        ("surface 3", "cannot read label"),
        ("S1-S99999", "too long"),
    ],
)
def test_parse_labels_errors(text, needle):
    with pytest.raises(ent.LabelError, match=needle):
        ent.parse_labels(text)


def test_compress_labels():
    assert ent.compress_labels(["S1", "S2", "S3", "S5", "L1", "L2"]) == "S1-S3, S5, L1-L2"
    assert ent.compress_labels(["R4"]) == "R4"


# ---- numbering ----------------------------------------------------------------------------------


def test_surface_numbers_are_deterministic_and_match_facet_ids(tmp_path, examples_dir):
    mesh = examples_dir / "bracket.stl"
    a, b = Session(tmp_path / "a"), Session(tmp_path / "b")
    ma = a.entities(_project(a, mesh), regions=False)
    mb = b.entities(_project(b, mesh), regions=False)
    assert ma.surfaces == mb.surfaces  # fresh store, same mesh -> same numbers and geometry
    desc = a.describe_mesh(a.load_mesh(mesh).id, top=0)
    assert [s["label"] for s in ma.surfaces] == [f"S{f['id'] + 1}" for f in desc["facets"]]
    assert ma.surfaces[0]["area"] >= ma.surfaces[-1]["area"]  # largest first
    holes = [s for s in ma.surfaces if s["kind"] == "cylinder"]
    assert {round(s["radius"]) for s in holes} >= {3, 6}  # the bracket's bolt holes and bore
    assert all("axis" in s and "normal" not in s for s in holes)
    # every design triangle belongs to exactly one surface
    assert ma.triangle_facet is not None
    assert sum(s["n_triangles"] for s in ma.surfaces) == len(ma.triangle_facet)
    tris = ma.surface_triangles(holes[0]["label"])
    assert tris.size == holes[0]["n_triangles"]


def test_numbers_survive_a_transform_and_geometry_is_world(tmp_path, examples_dir):
    session = Session(tmp_path)
    mesh = examples_dir / "cantilever.stl"
    plain = session.entities(_project(session, mesh), regions=False)
    moved_t = list(IDENTITY)
    moved_t[12:15] = [100.0, 0.0, 0.0]
    moved = session.entities(_project(session, mesh, moved_t), regions=False)
    assert [s["label"] for s in plain.surfaces] == [s["label"] for s in moved.surfaces]
    for p, m in zip(plain.surfaces, moved.surfaces, strict=True):
        assert m["centroid"][0] == pytest.approx(p["centroid"][0] + 100)
        assert m["area"] == pytest.approx(p["area"])
    assert moved.bodies[0]["bbox"][0][0] == pytest.approx(100)


def test_bodies_loads_supports(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    import trimesh

    from topop.server.schemas import RefModel

    clearance = trimesh.creation.box(extents=[8, 8, 8])
    clearance.apply_translation([30, 10, 10])
    clearance.export(tmp_path / "clearance.stl")
    box = session.load_mesh(tmp_path / "clearance.stl")

    session.add_ref_model(pid, RefModel(id="", mesh_id=box.id, mode="keep_out", name="clearance"))
    model = session.entities(pid)
    assert [b["label"] for b in model.bodies] == ["B1", "B2"]
    assert model.bodies[0]["role"] == "design" and model.bodies[1]["role"] == "keep_out"
    assert model.bodies[1]["name"] == "clearance" and model.bodies[1]["ref_id"] == "ref1"
    (f1,) = model.supports
    (l1,) = model.loads
    assert f1["label"] == "F1" and f1["targets"] == ["S5"] and f1["n_nodes"] == 49
    assert f1["normal"] == pytest.approx([-1, 0, 0])
    assert f1["anchor"][0] == pytest.approx(0, abs=2.0)
    assert l1["label"] == "L1" and l1["targets"] == ["S6"] and l1["direction"] == [0, 0, -1]
    assert l1["magnitude"] == pytest.approx(1) and l1["anchor"][0] == pytest.approx(60, abs=2.0)
    assert model.regions == [] and model.run_id is None
    lines = ent.entities_text(model)
    assert "L1 force (0, 0, -1) on S6" in lines and "F1 support fixing xyz on S5" in lines


def test_anchor_one_per_node_patch():
    """A load / support on two separate faces gets an anchor on each, never one floating in the
    gap between them; a ring of nodes (a bore) is anchored on the ring, not at its empty centre."""
    from topop.core.problem import Grid

    grid = Grid(shape=(20, 10, 4), h=1.0, origin=(0.0, 0.0, 0.0))

    def ids(pts):
        return np.ravel_multi_index(np.array(pts).T, grid.node_shape)

    left = [(x, y, 4) for x in range(2, 5) for y in range(2, 5)]
    right = [(x, y, 4) for x in range(15, 17) for y in range(3, 5)]
    a = ent._anchor(grid, ids(left + right))
    assert a["n_nodes"] == 13 and len(a["anchors"]) == 2
    assert a["anchors"][0] == [3.0, 3.0, 4.0]  # largest patch first, its centre node
    assert a["anchors"][1][0] in (15.0, 16.0) and a["anchors"][1][1] in (3.0, 4.0)
    assert a["anchor"] == a["anchors"][0]
    assert a["bbox"] == [[2.0, 2.0, 4.0], [16.0, 4.0, 4.0]]
    ring = [
        (5 + dx, 5 + dy, 0)
        for dx in range(-3, 4)
        for dy in range(-3, 4)
        if 2 <= max(abs(dx), abs(dy))
    ]
    (r,) = ent._anchor(grid, ids(ring))["anchors"]
    assert tuple(r) in {tuple(map(float, p)) for p in ring}
    assert ent._anchor(grid, np.zeros(0, dtype=np.int64)) == {
        "n_nodes": 0,
        "anchor": None,
        "anchors": [],
    }


def test_bracket_bolt_support_anchors_on_both_holes(tmp_path):
    """The bracket sample's F1 fixes two bolt bores: one anchor in each bore."""
    from topop.server.routes_examples import SAMPLES_DIR

    session = Session(tmp_path)
    pid = session.load_case(SAMPLES_DIR / "bracket.json").id
    (f1,) = session.entities(pid).supports
    assert len(f1["anchors"]) == 2
    holes = [s for s in session.entities(pid).surfaces if s["label"] in f1["targets"]]
    for a in f1["anchors"]:
        # on (the wall of) one of the two bores, not in the 44-unit gap between them
        assert any(
            np.all(np.array(a) >= np.array(h["bbox"][0]) - 1.5)
            and np.all(np.array(a) <= np.array(h["bbox"][1]) + 1.5)
            for h in holes
        ), (a, [h["bbox"] for h in holes])
    assert abs(f1["anchors"][0][1] - f1["anchors"][1][1]) > 30


def test_regions_leave_the_keep_ins_out(tmp_path):
    """Keep-in cells (the bracket's bosses and pin eye) are B# bodies, not parts of R# regions."""
    from topop.server.routes_examples import SAMPLES_DIR

    session = Session(tmp_path)
    pid = session.load_case(SAMPLES_DIR / "bracket.json").id
    session.set_grid(pid, elements_along_longest=24)
    session.set_params(pid, max_iter=8)
    info = session.run(pid)
    assert info.status == "done"
    rec = session.store.get_run(info.id)
    regions, _ = ent.run_regions(session.store, rec)
    _, _, _, passive = session.store.run_result(rec)
    assert regions and (passive == 1).any()
    covered = np.concatenate([r.voxels for r in regions])
    assert not (passive.ravel()[covered] == 1).any()


def test_bracket_regions_reach_the_keep_ins_and_paint_none(tmp_path):
    """Bracket sample at 40 elements: the members running into the pin eye and the bolt bosses
    are members (not pruned as stubs next to the keep-ins), and the result surface over keep-in
    cells is no R# (not coloured, picked or tagged as the nearest region)."""
    from scipy import ndimage

    from topop.core.regions import keep_in_cells
    from topop.server.routes_examples import SAMPLES_DIR

    session = Session(tmp_path)
    pid = session.load_case(SAMPLES_DIR / "bracket.json").id
    session.set_grid(pid, elements_along_longest=40)
    session.set_params(pid, max_iter=12)
    info = session.run(pid)
    rec = session.store.get_run(info.id)
    _, grid, _, passive = session.store.run_result(rec)
    res = ent.viewer_state(session.store, pid, info.id)["result"]
    tri = _decode(res["indices"], "<u4").reshape(-1, 3)
    xyz = _decode(res["positions"], "<f4").reshape(-1, 3)
    lab = _decode(res["region_of_triangle"], "<u4")
    centre = xyz[tri].mean(axis=1)
    ijk = np.floor((centre - np.asarray(grid.origin)) / grid.h).astype(int)
    ijk = np.clip(ijk, 0, np.asarray(grid.shape) - 1)
    on_keep = passive[tuple(ijk.T)] == 1
    assert on_keep.sum() > 100
    assert not (lab[on_keep] > 0).any()
    assert (lab[~on_keep] > 0).mean() > 0.8  # the free solid is still painted by its regions

    regions, _ = ent.run_regions(session.store, rec)
    rho, _, active, _ = session.store.run_result(rec)
    bodies, n = ndimage.label(keep_in_cells(rho, active, passive), np.ones((3, 3, 3)))
    assert n == 3  # pin eye + two bolt bosses
    members = [r for r in regions if r.kind == "member"]
    assert len(members) >= 4
    assert max(len(r.voxels) for r in regions) < 0.5 * sum(len(r.voxels) for r in regions)
    for body in range(1, n + 1):
        near = ndimage.binary_dilation(bodies == body, np.ones((3, 3, 3), dtype=bool)).ravel()
        assert sum(near[r.voxels].any() for r in members) >= 2, body  # two arms each


def test_lookup_errors_name_what_exists(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    model = session.entities(pid)
    with pytest.raises(ent.LabelError, match=r"unknown label S9: surfaces are S1-S6"):
        model.lookup("S9")
    with pytest.raises(ent.LabelError, match="run the optimization first"):
        model.lookup("R1")
    with pytest.raises(ent.LabelError, match="no loads"):
        model.lookup("L1")
    with pytest.raises(ent.LabelError, match=r"not allowed here: expected surfaces \(S#\)"):
        ent.surface_selection(model, "B1")
    sel = ent.surface_selection(model, "S3,S1")
    assert isinstance(sel, FacetSelection) and sel.facet_ids == [2, 0]
    assert sel.mesh_id == "design" and sel.angle_deg == ent.FACET_ANGLE


# ---- regions, thicken -----------------------------------------------------------------------------


def test_regions_of_a_finished_run(solved):
    session, pid, rid = solved
    model = session.entities(pid)
    assert model.run_id == rid  # latest finished run by default
    assert model.regions and model.regions[0]["label"] == "R1"
    members = [r for r in model.regions if r["kind"] == "member"]
    assert members and all(r["length"] > 0 and r["thickness_mean"] > 0 for r in members)
    lengths = [r["length"] for r in model.regions]
    assert lengths == sorted(lengths, reverse=True)
    assert all(len(r["polyline"]) <= ent.POLYLINE_POINTS for r in model.regions)
    assert all(n.startswith("R") for r in model.regions for n in r["neighbors"])
    assert all(r["thickness_p10"] >= r["thickness_min"] for r in model.regions)
    assert session.entities(pid, rid).regions == model.regions  # cached, deterministic
    with pytest.raises(LookupError):
        session.entities(pid, "nonexistent00")


def test_thicken_region_adds_a_keep_in_body(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    rid = session.run(pid).id
    before = session.voxel_stats(pid).n_passive_solid
    out = session.thicken_region(pid, "R1", extra=4.0)  # h = 3.75: one layer
    assert out["body"] == "B2" and out["mode"] == "keep_in" and out["run_id"] == rid
    assert out["notes"] == []
    plain = session.entities(pid).regions[0]["n_voxels"]
    assert out["n_voxels"] > plain  # grown
    stats = session.voxel_stats(pid)
    assert stats.n_passive_solid > before
    assert session.entities(pid, regions=False).bodies[1]["role"] == "keep_in"
    thin = session.thicken_region(pid, "R1", extra=1.0, mode="keep_out", run_id=rid)
    assert thin["notes"] and "less than one voxel" in thin["notes"][0]
    assert thin["body"] == "B3"
    removed = session.remove_labels(pid, "B3")
    assert removed["removed"] == [{"label": "B3", "id": "ref2", "kind": "B"}]
    with pytest.raises(ValueError, match="design part"):
        session.remove_labels(pid, "B1")
    with pytest.raises(ent.LabelError, match=r"expected regions \(R#\)"):
        session.thicken_region(pid, "S1")
    with pytest.raises(ValueError, match="extra must be >= 0"):
        session.thicken_region(pid, "R1", extra=-1)


def test_item_ids_and_remove_by_label(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    assert session.item_id(pid, "loads", "L1") == "load1"
    assert session.item_id(pid, "loads", "load1") == "load1"
    assert session.item_id(pid, "supports", "f1") == "support1"
    with pytest.raises(ent.LabelError, match="unknown label L2"):
        session.item_id(pid, "loads", "L2")
    out = session.remove_labels(pid, "L1,F1")
    assert {r["label"] for r in out["removed"]} == {"L1", "F1"}
    assert not out["project"].loads and not out["project"].supports


def test_removed_load_ids_are_never_handed_out_again(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)  # load1
    spec = session.get_project(pid).loads[0].model_copy(update={"id": ""})
    assert session.add_load(pid, spec).id == "load2"
    session.remove_labels(pid, "L1")  # load1
    third = session.add_load(pid, spec)
    assert third.id == "load3"  # not load1 again: L1 is load2 now, L2 load3
    assert [ld.id for ld in session.get_project(pid).loads] == ["load2", "load3"]
    session.remove_load(pid, "load3")
    assert Session(tmp_path).add_load(pid, spec).id == "load4"  # kept across sessions


# ---- selection ----------------------------------------------------------------------------------


def test_selection_round_trip_and_stale_labels(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    assert session.selection(pid)["labels"] == []
    ent.write_selection(session.store, pid, "S6, S5, L1", source="viewer")
    out = session.selection(pid)
    assert out["labels"] == ["S6", "S5", "L1"] and out["source"] == "viewer"
    assert [r["label"] for r in out["entities"]] == ["S6", "S5", "L1"]
    with pytest.raises(ent.LabelError, match="unknown label S42"):
        ent.write_selection(session.store, pid, "S42", source="viewer")
    assert session.selection(pid)["labels"] == ["S6", "S5", "L1"]  # a failed write keeps it
    session.remove_labels(pid, "L1")
    again = Session(tmp_path).selection(pid)  # another process reads the same file
    assert again["labels"] == ["S6", "S5"] and again["stale"] == ["L1"]
    ent.write_selection(session.store, pid, [], source="viewer")
    assert session.selection(pid)["labels"] == []


def test_a_selection_follows_its_entity_when_labels_shift(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    for name in ("A", "B"):  # L2, L3
        spec = session.get_project(pid).loads[0].model_copy(update={"id": "", "name": name})
        session.add_load(pid, spec)
    ent.write_selection(session.store, pid, "L2, S6", source="viewer")
    session.remove_labels(pid, "L1")  # "A" is L1 now, "B" L2
    out = session.selection(pid)
    assert out["labels"] == ["L1", "S6"] and out["renamed"] == {"L2": "L1"}
    assert out["entities"][0]["name"] == "A" and out["stale"] == []
    state = ent.viewer_state(session.store, pid)  # the viewer highlights the same entity
    assert state["selection"]["labels"] == ["L1", "S6"]
    session.remove_labels(pid, "L1")  # "A" gone: its pick is stale, not "B" (now L1)
    out = session.selection(pid)
    assert out["labels"] == ["S6"] and out["stale"] == ["L2"]
    assert ent.viewer_state(session.store, pid)["selection"]["labels"] == ["S6"]


def test_region_picks_of_an_older_run_go_stale_once_a_new_run_starts(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    first = session.run(pid).id
    ent.write_selection(session.store, pid, "R1,S5", first, source="viewer")
    assert session.selection(pid)["labels"] == ["R1", "S5"]
    assert ent.viewer_state(session.store, pid)["selection"]["labels"] == ["R1", "S5"]
    session.set_params(pid, volfrac=0.25)
    second = session.run(pid).id
    # the viewer follows the new run: R1 of the first run is not on screen, so it is stale for
    # the agent too (an R1 now names the second run's region)
    state = ent.viewer_state(session.store, pid)
    assert state["run_id"] == second and state["selection"]["stale"] == ["R1"]
    out = session.selection(pid)
    assert out["labels"] == ["S5"] and out["stale"] == ["R1"] and out["run_id"] == first
    shown = ent.selection_details(session.store, pid, session.entities(pid))
    assert shown["labels"] == ["S5"] and shown["stale"] == ["R1"]
    # picked on the first run after the second one finished (show_model(run_id=first)): the
    # viewer shows the first run, so R1 is that run's region
    ent.write_selection(session.store, pid, "R1", first, source="ai")
    out = session.selection(pid)
    assert out["labels"] == ["R1"] and out["stale"] == [] and out["run_id"] == first
    shown = ent.selection_details(session.store, pid, session.entities(pid, first))
    assert shown["labels"] == ["R1"]
    assert ent.selection_details(session.store, pid, session.entities(pid))["stale"] == ["R1"]


def test_a_selection_without_keys_still_resolves_by_label(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    path = session.store.root / "selections" / f"{pid}.json"
    ent.write_selection(session.store, pid, "S6", source="viewer")
    path.write_text(json.dumps({"labels": ["S6", "L1", "L9"], "source": "viewer"}))
    out = session.selection(pid)
    assert out["labels"] == ["S6", "L1"] and out["stale"] == ["L9"]


def test_a_pick_stays_on_its_load_when_load_ids_are_shared(tmp_path, examples_dir):
    # ids are not enforced unique: a hand-written case or a REST PUT can repeat (or blank) them
    session = Session(tmp_path)
    info = session.load_mesh(examples_dir / "cantilever.stl")
    sel = {"kind": "plane", "point": [60, 0, 0], "normal": [1, 0, 0]}
    loads = [
        LoadSpec.model_validate({"id": "", "name": n, "selection": sel, "force": f})
        for n, f in (("A", [0, 0, -1]), ("B", [0, -1, 0]))
    ]
    body = ProjectIn(
        name="dup",
        design_mesh=MeshRef(mesh_id=info.id),
        grid={"elements_along_longest": 16},
        loads=loads,
    )
    pid = session.create_project(body).id
    assert [ld.id for ld in session.get_project(pid).loads] == ["", ""]
    for label, name in (("L1", "A"), ("L2", "B")):
        ent.write_selection(session.store, pid, label, source="viewer")
        out = session.selection(pid)
        assert out["labels"] == [label] and out["renamed"] == {} and out["stale"] == []
        assert [e["name"] for e in out["entities"]] == [name]
        assert ent.viewer_state(session.store, pid)["selection"]["labels"] == [label]


# ---- viewer payloads ------------------------------------------------------------------------------


def test_viewer_state_arrays_decode(solved):
    session, pid, rid = solved
    state = ent.viewer_state(session.store, pid)
    assert state["version"] == ent.VIEWER_STATE_VERSION and state["run_id"] == rid
    (design,) = state["meshes"]
    assert design["id"] == "B1" and design["role"] == "design" and not design["decimated"]
    pos = _decode(design["positions"], "<f4")
    idx = _decode(design["indices"], "<u4")
    surf = _decode(design["surface_of_triangle"], "<u4")
    assert pos.size == 3 * design["n_vertices"] and idx.size == 3 * design["n_triangles"]
    assert idx.max() < design["n_vertices"] and surf.size == design["n_triangles"]
    assert set(surf.tolist()) == set(range(1, 7))  # S1..S6
    res = state["result"]
    regions = _decode(res["region_of_triangle"], "<u4")
    assert regions.size == res["n_triangles"] > 0
    n_regions = len(state["entities"]["regions"])
    assert regions.min() >= 1 and regions.max() <= n_regions
    assert state["budget"]["bytes"] <= state["budget"]["max_bytes"]
    assert state["bbox"][0][0] <= 0 and state["bbox"][1][0] >= 60


def test_viewer_state_respects_the_size_cap(solved):
    session, pid, _ = solved
    full = ent.viewer_state(session.store, pid)
    small = ent.viewer_state(session.store, pid, max_bytes=15_000)
    assert small["budget"]["bytes"] <= 15_000 < full["budget"]["bytes"]
    assert small["budget"]["notes"]  # says what was decimated / dropped
    if small["result"] is not None:
        assert small["result"]["n_triangles"] < full["result"]["n_triangles"]
    assert len(json.dumps(small)) == small["budget"]["bytes"]


def test_viewer_state_drops_region_centre_lines_when_over_budget(solved):
    session, pid, _ = solved
    full = ent.viewer_state(session.store, pid)
    assert all("polyline" in r for r in full["entities"]["regions"])
    tiny = ent.viewer_state(session.store, pid, max_bytes=ent.MIN_MAX_BYTES)
    assert "region centre lines left out (over budget)" in tiny["budget"]["notes"]
    regions = tiny["entities"]["regions"]
    assert [r["label"] for r in regions] == [r["label"] for r in full["entities"]["regions"]]
    assert not any("polyline" in r for r in regions)  # still pickable, just not drawn as lines
    assert tiny["budget"]["bytes"] <= ent.MIN_MAX_BYTES


def test_decimate_keeps_face_attributes_aligned():
    import trimesh

    mesh = trimesh.creation.icosphere(subdivisions=4)
    attr = np.arange(len(mesh.faces))
    v, f, idx = ent.decimate(mesh.vertices, mesh.faces, 0.2)
    assert 0 < len(f) < len(mesh.faces) and f.max() < len(v)
    assert np.all(np.diff(idx) > 0) and attr[idx].size == len(f)


def test_run_progress_preview(solved):
    session, _, rid = solved
    out = ent.run_progress(session.store, rid, max_cells=1_000)
    assert out["status"] == "done" and out["iteration"] == out["last"]["it"] == 20
    d = out["density"]
    data = _decode(d["data"], "<u1")
    assert data.size == int(np.prod(d["shape"])) <= 1_000 and d["factor"] >= 2
    assert data.max() > 200  # solid material survives the block maximum
    assert len(out["compliance"]) == 20


def test_live_frames_are_kept_during_a_session_run(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    seen: list[dict] = []

    def progress(record) -> None:
        if record.it == 3:
            rid = session.list_runs()[-1].id
            seen.append(ent.run_progress(session.store, rid))

    session.run(pid, progress=progress, max_iter=4)
    assert seen and seen[0]["status"] == "running" and seen[0]["density"]["it"] == 3


# ---- REST API -------------------------------------------------------------------------------------


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        yield client


def test_rest_entities_selection_viewer_state(api, tmp_path, examples_dir):
    session = Session(tmp_path)  # "topop mcp" on the same data dir as "topop serve"
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    rid = session.run(pid, max_iter=6).id

    res = api.get(f"/api/projects/{pid}/entities")
    assert res.status_code == 200
    body = res.json()
    assert body["counts"] == {**body["counts"], "surfaces": 6, "loads": 1, "supports": 1}
    assert body["run_id"] == rid and body["regions"]
    only = api.get(f"/api/projects/{pid}/entities", params={"kind": "loads"}).json()
    assert set(only) >= {"loads", "counts"} and "surfaces" not in only

    assert api.get(f"/api/projects/{pid}/selection").json()["labels"] == []
    put = api.put(f"/api/projects/{pid}/selection", json={"labels": ["S5", "R1"]})
    assert put.status_code == 200, put.text
    assert put.json()["labels"] == ["S5", "R1"] and put.json()["run_id"] == rid
    assert session.selection(pid)["labels"] == ["S5", "R1"]  # the AI sees the viewer's clicks
    ent.write_selection(session.store, pid, "S6", source="ai")
    assert api.get(f"/api/projects/{pid}/selection").json()["labels"] == ["S6"]
    bad = api.put(f"/api/projects/{pid}/selection", json={"labels": "S77"})
    assert bad.status_code == 422 and "unknown label S77" in bad.json()["detail"]
    assert (
        api.put(f"/api/projects/{pid}/selection", json={"labels": "S1", "x": 1}).status_code == 422
    )

    state = api.get(f"/api/projects/{pid}/viewer-state", params={"max_bytes": 80_000})
    assert state.status_code == 200
    assert state.json()["budget"]["bytes"] <= 80_000 and state.json()["meshes"][0]["id"] == "B1"
    assert api.get(f"/api/projects/{pid}/viewer-state", params={"max_bytes": 5}).status_code == 422

    prog = api.get(f"/api/runs/{rid}/progress").json()
    assert prog["status"] == "done" and prog["density"]["shape"]

    assert api.get("/api/projects/nope/entities").status_code == 404
    assert api.get("/api/projects/nope/selection").status_code == 404
    assert api.get("/api/runs/nope/progress").status_code == 404
    assert api.get(f"/api/projects/{pid}/entities", params={"run_id": "nope"}).status_code == 404


def test_rest_viewer_page(api, monkeypatch, tmp_path):
    from topop.server import ui_resource

    monkeypatch.setattr(ui_resource, "VIEWER_PATH", tmp_path / "missing.html")
    page = api.get("/viewer")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "viewer is not built" in page.text and page.text.startswith(PLACEHOLDER[:15])
    built = tmp_path / "index.html"
    built.write_text("<!doctype html><title>v</title>built")
    monkeypatch.setattr(ui_resource, "VIEWER_PATH", built)
    assert api.get("/viewer").text.endswith("built")  # read per request
    spec = api.get("/openapi.json").json()["paths"]
    assert "/api/projects/{id}/selection" in spec and {"get", "put"} <= set(
        spec["/api/projects/{id}/selection"]
    )


# ---- review fixes: live runs, label caps, zones, facet labels -----------------------------------


def test_parse_labels_dedupes_fast_and_caps_the_total():
    import time

    t0 = time.perf_counter()
    assert len(ent.parse_labels("S1-5000 S1-5000 L1-4000")) == 9000
    assert time.perf_counter() - t0 < 1.0
    with pytest.raises(ent.LabelError, match="too many labels"):
        ent.parse_labels("S1-6000 L1-6000")


def test_a_live_run_id_falls_back_to_the_latest_finished_run(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    _setup_cantilever(session, pid)
    first = session.run(pid, max_iter=3).id
    seen: list = []

    def progress(record) -> None:
        if record.it == 2 and not seen:
            rid = session.list_runs()[-1].id
            model = session.entities(pid, rid, anchors=False)
            state = ent.viewer_state(session.store, pid, rid)
            seen.append((rid, model, state))

    session.run(pid, progress=progress, max_iter=3)
    rid, model, state = seen[0]
    assert rid != first
    assert model.live_run_id == rid and model.run_id == first and model.regions
    assert any("is running" in w for w in model.warnings)
    assert state["live_run_id"] == rid and state["run_id"] == first


def test_add_zone_box_sphere_cylinder(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    before = session.voxel_stats(pid)
    bodies = session.entities(pid, regions=False).bodies
    lo, hi = (np.asarray(b) for b in bodies[0]["bbox"])
    mid = (lo + hi) / 2
    box = session.add_zone(pid, "box", mid.tolist(), [10, 8, 6], "keep_out")
    assert box["body"] == "B2" and box["ref_model"].mode == "keep_out"
    assert session.voxel_stats(pid).n_active < before.n_active  # keep_out removes elements
    sph = session.add_zone(pid, "sphere", lo.tolist(), [5], "keep_in", name="boss")
    assert sph["body"] == "B3"
    cyl = session.add_zone(pid, "cylinder", mid.tolist(), [3, 20], "keep_out", axis=[1, 0, 0])
    rows = {b["label"]: b for b in session.entities(pid, regions=False).bodies}
    np.testing.assert_allclose(rows["B2"]["bbox"], [mid - [5, 4, 3], mid + [5, 4, 3]], atol=1e-6)
    assert rows["B3"]["name"] == "boss" and rows["B3"]["role"] == "keep_in"
    np.testing.assert_allclose(rows["B3"]["bbox"], [lo - 5, lo + 5], atol=1e-6)
    b4 = np.asarray(rows["B4"]["bbox"])  # cylinder along x: length 20, radius 3
    np.testing.assert_allclose(b4[1] - b4[0], [20, 6, 6], atol=0.05)
    assert cyl["body"] == "B4"
    assert session.voxel_stats(pid).n_passive_solid > 0  # keep_in sphere
    with pytest.raises(ValueError, match="size must be 3"):
        session.add_zone(pid, "box", mid.tolist(), [1, 2])
    with pytest.raises(ValueError, match="axis applies to cylinders"):
        session.add_zone(pid, "sphere", mid.tolist(), [1], axis=[0, 0, 1])
    with pytest.raises(ValueError, match="kind must be"):
        session.add_zone(pid, "cone", mid.tolist(), [1])


def test_describe_mesh_facets_carry_the_surface_labels(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "bracket.stl")
    info = session.get_project(pid).design_mesh
    facets = session.describe_mesh(info.mesh_id, top=0)["facets"]
    surfaces = session.entities(pid, regions=False).surfaces
    assert [f["label"] for f in facets] == [s["label"] for s in surfaces]
    assert all(f["label"] == f"S{f['id'] + 1}" for f in facets)
    assert "label" not in session.describe_mesh(info.mesh_id, angle_deg=10)["facets"][0]


def test_a_noisy_mesh_fits_the_viewer_budget(tmp_path):
    import trimesh

    rng = np.random.default_rng(0)
    mesh = trimesh.creation.icosphere(subdivisions=5, radius=15.0)  # 20480 triangles
    mesh.vertices += rng.normal(scale=0.15, size=mesh.vertices.shape)  # a "scan"
    path = tmp_path / "scan.stl"
    mesh.export(path)
    session = Session(tmp_path / "data")
    pid = _project(session, path)
    model = session.entities(pid)
    assert len(model.surfaces) > ent.VIEW_SURFACES_NOISY
    assert model.noisy and any("noisy" in w for w in model.warnings)  # select by box/plane
    state = ent.viewer_state(session.store, pid, max_bytes=400_000)
    assert state["budget"]["bytes"] <= 400_000
    assert len(state["entities"]["surfaces"]) == ent.VIEW_SURFACES_NOISY
    assert state["entities"]["counts"]["surfaces"] == len(model.surfaces)
    (design,) = state["meshes"]
    assert design["n_triangles"] > 1_000  # simplified, not collapsed
    surf = _decode(design["surface_of_triangle"], "<u4")
    assert surf.max() <= ent.VIEW_SURFACES_NOISY
    notes = " ".join(state["budget"]["notes"])
    assert "small surfaces not drawn" in notes and "noisy" in notes and "drawn simplified" in notes
    assert ent.write_selection(session.store, pid, f"S{ent.VIEW_SURFACES_NOISY + 5}")["labels"]


def test_a_clean_part_with_many_holes_keeps_every_surface_pickable(tmp_path):
    import trimesh

    # a CAD-like plate with 18 x 18 bolt holes: 330 surfaces, the 324 smallest are hole walls
    plate = trimesh.creation.box([200, 200, 10])
    xs = np.linspace(-92, 92, 18)
    holes = [
        trimesh.creation.cylinder(radius=2.0, height=30, sections=24).apply_translation([x, y, 0])
        for x in xs
        for y in xs
    ]
    mesh = trimesh.boolean.difference([plate, trimesh.util.concatenate(holes)], engine="manifold")
    path = tmp_path / "plate.stl"
    mesh.export(path)
    session = Session(tmp_path / "data")
    pid = _project(session, path)
    model = session.entities(pid, regions=False)
    n = len(model.surfaces)
    assert n > ent.VIEW_SURFACES_NOISY and not model.noisy and not model.warnings
    state = ent.viewer_state(session.store, pid)
    assert len(state["entities"]["surfaces"]) == n
    assert not any("small surfaces not drawn" in x for x in state["budget"]["notes"])
    (design,) = state["meshes"]
    surf = _decode(design["surface_of_triangle"], "<u4")
    assert set(surf.tolist()) == set(range(1, n + 1))  # every hole wall picks as its S#
    # a small budget still keeps the payload in bounds: the smallest S# go first, and say why
    small = ent.viewer_state(session.store, pid, max_bytes=60_000)
    shown = len(small["entities"]["surfaces"])
    assert shown < n and small["budget"]["bytes"] <= 60_000
    assert any("payload budget" in x for x in small["budget"]["notes"])


def test_rest_revision_changes_with_the_project(api, tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")
    first = api.get(f"/api/projects/{pid}/revision").json()
    state = api.get(f"/api/projects/{pid}/viewer-state").json()
    assert state["revision"] == first["revision"] and first["selection_updated_at"] is None
    _setup_cantilever(session, pid)  # what add_support / add_load do from `topop mcp`
    after = api.get(f"/api/projects/{pid}/revision").json()
    assert after["revision"] != first["revision"]
    assert api.get("/api/projects/nope/revision").status_code == 404


def test_a_plane_support_is_drawn_on_its_face_not_on_plus_z(tmp_path, examples_dir):
    session = Session(tmp_path)
    pid = _project(session, examples_dir / "cantilever.stl")  # x in [0, 60]
    for x, n in ((0.0, [1.0, 0.0, 0.0]), (60.0, [1.0, 0.0, 0.0])):  # the plane's sign is arbitrary
        sel = PlaneSelection(point=[x, 10.0, 10.0], normal=n)
        session.add_support(pid, SupportSpec(id="", selection=sel))
    f1, f2 = session.entities(pid).supports
    assert f1["normal"] == [-1.0, 0.0, 0.0] and f2["normal"] == [1.0, 0.0, 0.0]
